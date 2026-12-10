package com.apythoncontainer.host

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Bitmap
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.Message
import android.view.MenuItem
import android.view.View
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.JsPromptResult
import android.webkit.JsResult
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.ImageButton
import android.widget.LinearLayout
import android.widget.PopupMenu
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/**
 * 主界面 = 原封不动的 PC 面板。
 *
 * 移植策略：导入项目自带的看板（dashboard.html）是同源静态页 + 一堆 JSON 接口，
 * 用 WebView 直接加载 `http://127.0.0.1:<port>/` 就等于「移植了全部界面和交互」，
 * 面板以后加功能，App 不用改。原生只负责三件面板做不到的事：常驻托管、
 * 系统通知、以及文件导入等平台能力。
 */
class MainActivity : Activity() {

    private lateinit var rootView: View
    private lateinit var headerView: View
    private lateinit var webView: WebView
    private lateinit var swipe: SwipeRefreshLayout
    private lateinit var statusText: TextView
    private lateinit var statusDot: View
    private lateinit var overlay: LinearLayout
    private lateinit var overlayText: TextView
    private lateinit var overlayAction: Button
    private lateinit var overlayAuto: Button

    private val io = Executors.newSingleThreadExecutor()
    private val ui = Handler(Looper.getMainLooper())
    private var loadedUrl: String? = null

    /** 通知权限的请求码，只要不和别的请求码重号即可。 */
    private val notificationRequest = 7101

    /**
     * 面板里 `<input type="file">` 触发的回调。
     *
     * WebView 自己弹不出选择器，必须由外壳代劳；这个回调不还给页面，页面就一直
     * 停在「等待选择文件」上，之后再点也没反应。所以每个出口（选中 / 取消 /
     * 选择器起不来 / Activity 销毁）都必须把它消费掉。
     */
    private var filePathCallback: ValueCallback<Array<Uri>>? = null

    /** 待保存的下载：先落缓存，等用户选好目标位置再拷过去。 */
    private var pendingSave: PendingSave? = null

    private data class PendingSave(val temp: File, val name: String)

    /** 启动时的更新检测只做一次（冷启动一次），避免 onResume 反复联网。 */
    private var launchUpdateChecked = false

    /** 上一次看到的通知授权状态；由 false 翻成 true 时要补发常驻通知。 */
    private var notificationAllowed = true

    /** 上一次刷外壳颜色时的系统深浅；null 表示还没刷过。 */
    private var appliedDark: Boolean? = null

    /**
     * 自动导入是否正在进行。
     *
     * 它挡两件事：一是重复点击（下载 2.6MB 期间用户很容易连点），二是状态轮询
     * 把覆盖层文案改回「尚未导入」——轮询每 2.5s 跑一次，不挡住就会把进度条
     * 刷成静态提示，用户以为卡死了。
     */
    private var autoImporting = false

    /**
     * 这一轮走的是「更新」还是「首次导入」。
     *
     * 两条路径的下载、解压、重启完全一致，只有文案不同：首装说「导入」，
     * 装过之后说「更新」。用字段而不是参数传到最后，是因为进度回调分散在
     * 好几处，只有这样才能让每一处文案都跟着同一轮的口径走。
     */
    private var autoImportIsUpdate = false

    private data class Health(
        val reachable: Boolean,
        val accounts: Int,
        val usable: Int,
        val error: String = "",
    )

    private val poller = object : Runnable {
        override fun run() {
            io.execute {
                val health = fetchHealth()
                ui.post { render(health) }
            }
            ui.postDelayed(this, 2500)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        rootView = findViewById(R.id.root)
        headerView = findViewById(R.id.header)
        webView = findViewById(R.id.webView)
        swipe = findViewById(R.id.swipe)
        statusText = findViewById(R.id.statusText)
        statusDot = findViewById(R.id.statusDot)
        overlay = findViewById(R.id.overlay)
        overlayText = findViewById(R.id.overlayText)
        overlayAction = findViewById(R.id.overlayAction)
        overlayAuto = findViewById(R.id.overlayAutoImport)

        configureWebView()
        // 顶部状态栏那行就是「运行中 · 127.0.0.1:8788 · 账号 x/y」，点它同样
        // 在浏览器里打开——和菜单里那项一致，用户看得到地址就想点，不该再去翻菜单。
        // 能不能点由 render() 按「网关是否真的在跑」决定（statusText.isEnabled）。
        statusText.setOnClickListener {
            if (statusText.isEnabled) openInBrowser()
        }
        swipe.setOnRefreshListener { webView.reload() }
        overlayAction.setOnClickListener {
            if (GatewayProfile.isRemote(this)) {
                // 远程接入下这个按钮是「重试连接」：不启动本地进程，只让轮询
                // 立刻再探一次外部网关。
                loadedUrl = null
                ui.postDelayed(poller, 200)
            } else if (!hasLocalRuntime()) {
                // 还没导入项目时，这个按钮的语义是「手动更新」而不是「启动」。
                launchProjectImport()
            } else {
                overlayText.text = getString(R.string.overlay_starting)
                overlayAction.text = getString(R.string.overlay_action)
                GatewayService.send(this, GatewayService.ACTION_START)
                ui.postDelayed(poller, 600)
            }
        }
        overlayAuto.setOnClickListener { startAutoImport() }
        findViewById<ImageButton>(R.id.menuButton).setOnClickListener { showMenu(it) }

        // 界面搭完之后统一刷一次外壳配色，深浅两档都由它决定。
        applyShellColors()

        // 权限弹窗要在界面就绪之后再要，否则用户在白屏上看到系统对话框会懵。
        requestNotificationPermissionIfNeeded()

        // 只对「已经导入过项目」的机器自动启动：首次安装仍要先看到导入引导；
        // 远程接入不需要本地进程，交给状态轮询即可。
        if (Prefs.autoStart(this) && !GatewayProfile.isRemote(this) &&
            GatewayBridge.projectRoot(this) != null) {
            GatewayService.send(this, GatewayService.ACTION_START)
        }

        // 「打开 App 时检查网关更新」开关打开时，冷启动探一次上游。
        // 放在最后：探测是后台线程，不能挡住界面首帧与网关启动。
        maybeCheckGatewayUpdate()
    }

    /**
     * 打开 App 时探一次上游有没有新版本（开关默认关）。
     *
     * 只探测、不下载：命中变化才弹一个确认框，用户点「立即更新」才走
     * [startUpdate] 那条既有的下载/解压/切指针流程。没有更新或探测失败都**静默**
     * ——失败不打扰是刻意的：镜像偶尔抽风不该在每次启动时糊用户一脸错误。
     */
    private fun maybeCheckGatewayUpdate() {
        if (launchUpdateChecked) return
        launchUpdateChecked = true
        if (!Prefs.updateCheckOnLaunch(this)) return
        // 远程接入时网关在别的设备上，本机没有可比对的已装版本。
        if (GatewayProfile.isRemote(this)) return
        if (GatewayBridge.projectRoot(this) == null) return
        io.execute {
            val probe = try {
                GatewayBridge.probeLatest(this)
            } catch (t: Throwable) {
                return@execute
            }
            if (!probe.changed) return@execute
            ui.post {
                if (isFinishing || isDestroyed) return@post
                showUpdateAvailable(probe)
            }
        }
    }

    private fun showUpdateAvailable(probe: GatewayBridge.Probe) {
        // 先记下「提示过这一版」，用户点稍后也不会在下次启动时再被问一遍；
        // 上游再变（ETag 变了）才会重新提示。
        GatewayBridge.rememberProbe(this, probe)
        val current = Prefs.projectVersion(this).ifBlank { "未知版本" }
        AlertDialog.Builder(this)
            .setTitle(R.string.update_available_title)
            .setMessage(getString(R.string.update_available_body, current))
            .setPositiveButton(R.string.update_available_now) { _, _ -> startUpdate() }
            .setNegativeButton(R.string.update_available_later, null)
            .show()
    }

    /**
     * Android 13 起通知是运行时权限，清单里写了也默认是拒的。
     *
     * 不主动要的后果在真机上很具体：`startForeground()` 那张常驻通知会被静默丢弃，
     * 服务名义上还是前台，MIUI 这类 ROM 却按普通后台应用处理，息屏几分钟后进程被
     * 冻结——端口仍在监听、`/health` 却不再应答，用户看到的是「显示运行中但不工作」。
     * 已授权、或系统版本还没引入该权限时什么都不做；用户拒过一次后系统自己就不再弹，
     * 这里不需要再记状态。
     */
    private fun requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        val granted = checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
        if (granted) return
        requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), notificationRequest)
    }

    /**
     * 授权回调：补发那张被丢掉的常驻通知。
     *
     * `startForeground()` 只在服务启动时发一次通知；如果那一刻还没授权，系统直接
     * 丢弃且不会复投，用户之后在设置里把「允许通知」打开也看不到任何变化。授权成功
     * 就让服务就地重挂一次（不重启 Python 进程）。
     */
    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != notificationRequest) return
        val granted = grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED
        notificationAllowed = granted
        if (granted && GatewayService.alive) {
            GatewayService.send(this, GatewayService.ACTION_REFRESH)
        }
    }

    /**
     * 用户可能是绕去系统设置里开的通知开关（菜单里就有「后台保活设置」），
     * 回到界面时补一次比对，把漏掉的那张常驻通知挂回去。
     */
    private fun syncNotificationPermission() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        val granted = checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
        if (granted == notificationAllowed) return
        notificationAllowed = granted
        if (granted && GatewayService.alive) {
            GatewayService.send(this, GatewayService.ACTION_REFRESH)
        }
    }

    /**
     * 本机是否已经有一个「能直接显示面板」的运行时。
     *
     * 远程接入连的是别的设备；已导入的 Python 项目由本地 CPython 托管。两者都
     * 不需要首装引导覆盖层。只有「没开远程且没导入 ZIP」才是真正的空壳。
     */
    private fun hasLocalRuntime(): Boolean =
        GatewayProfile.isRemote(this) || GatewayBridge.projectRoot(this) != null

    /**
     * 把外壳（状态栏、顶栏、覆盖层、按钮、WebView 首帧底色）刷成当前系统的深浅。
     *
     * 为什么需要手动刷：清单放行了 `uiMode`，切深浅时 Activity 不再重建，XML 里那些
     * `@color/page_bg`、`@color/header_bg` 早已 inflate 成旧颜色，不会自己变；主题里的
     * `windowLightStatusBar` 同理。所以颜色只有这一处出口，`onCreate` 与
     * `onConfigurationChanged` 都走它，两档不可能走岔。
     */
    private fun applyShellColors() {
        val dark = systemDark()
        appliedDark = dark
        val page = ContextCompat.getColor(this, R.color.page_bg)
        val header = ContextCompat.getColor(this, R.color.header_bg)

        rootView.setBackgroundColor(page)
        headerView.setBackgroundColor(header)
        overlay.setBackgroundColor(page)
        statusText.setTextColor(ContextCompat.getColor(this, R.color.text_primary))
        overlayText.setTextColor(ContextCompat.getColor(this, R.color.text_secondary))

        // 底色跟顶栏，图标要跟底色反着来：深色顶栏配深色图标等于没有图标。
        window.statusBarColor = header
        window.navigationBarColor = header
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = !dark
            isAppearanceLightNavigationBars = !dark
        }

        // 按钮的外观是 drawable + color selector，同样不会随配置自动重刷。
        overlayAction.setBackgroundResource(R.drawable.bg_btn_primary)
        overlayAction.setTextColor(
            ContextCompat.getColorStateList(this, R.color.btn_label_on_primary)
        )
        overlayAuto.setBackgroundResource(R.drawable.bg_btn_secondary)
        overlayAuto.setTextColor(
            ContextCompat.getColorStateList(this, R.color.btn_label_secondary)
        )

        // 面板第一帧到达前露的就是它，与面板首屏同色才不会闪一下。
        webView.setBackgroundColor(if (dark) COLOR_WEB_BG_DARK else COLOR_WEB_BG_LIGHT)
    }

    /**
     * 切系统深浅只换色，不重建界面。
     *
     * 重建的代价是 WebView 一起销毁：面板的登录态活在页面内存里（不是 cookie），
     * 用户只是把系统调成深色，回来就得重新输密码——真机实测会掉两次登录。
     * 所以这里原地换肤，再把新值派给页面：`dashboard.html` 监听 `wb:system-theme`，
     * 收到后切 `data-theme`，页面不重载、会话不丢。
     */
    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        applyShellColors()
        val dark = systemDark()
        webView.evaluateJavascript(
            "window.dispatchEvent(new CustomEvent('wb:system-theme',{detail:{dark:$dark}}))",
            null,
        )
        // 页面没有重新加载，URL 里的 sysdark 还是旧值。这里同步标记，
        // 否则状态轮询（render）会发现 loadedUrl != panelUrl 而立刻 loadUrl，
        // 等于白换肤——刚保住的登录态照样没了。
        if (loadedUrl != null) loadedUrl = panelUrl(Prefs.port(this))
    }

    private fun configureWebView() {
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            useWideViewPort = true
            loadWithOverviewMode = false
            mediaPlaybackRequiresUserGesture = false
            cacheMode = WebSettings.LOAD_DEFAULT
            // 面板会把接口地址渲染成可复制的文本，混合内容放宽避免 http 资源被拦。
            mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
            // 双指捏合缩放。默认关着，手机上表格/长日志里的小字没法放大看清。
            // 内置缩放控件（那个 +/- 浮层）关掉：它会盖住面板右下角，触摸手势本身
            // 就够用；displayZoomControls=false 时才不会同时出现「放大镜」浮层。
            setSupportZoom(true)
            builtInZoomControls = true
            displayZoomControls = false
        }
        // 底色（页面第一帧到达之前露的那一层）统一由 applyShellColors() 设置，
        // 深浅两档只有一处出口。
        webView.webViewClient = object : WebViewClient() {
            override fun onPageStarted(view: WebView?, url: String?, favicon: Bitmap?) {
                super.onPageStarted(view, url, favicon)
                // 面板「导出」经常是 JS 现造一个 Blob 再 a.click() 下载，这种下载
                // 不经过 DownloadListener。装上钩子把它转成本地保存。
                // 只在本地托管的页面上注入：脚本会调用原生保存接口，不该给远端页面。
                if (!GatewayProfile.isRemote(this@MainActivity)) {
                    view?.evaluateJavascript(BLOB_HOOK_JS, null)
                }
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                swipe.isRefreshing = false
                if (!GatewayProfile.isRemote(this@MainActivity)) {
                    // onPageStarted 时文档可能还没建好，这里补一次（脚本自身幂等）。
                    view?.evaluateJavascript(BLOB_HOOK_JS, null)
                }
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?,
            ) {
                // 只有主文档失败才提示：面板里的子资源（图标、字体）失败不该挡屏。
                if (request?.isForMainFrame == true) {
                    // 顺手把「已加载」标记清掉。换代码时要先停网关，WebView 这一瞬间必然
                    // 撞上 ERR_CONNECTION_REFUSED 并渲染系统错误页；而 render() 只在
                    // loadedUrl != target 时才 loadUrl，标记不清就会一直停在错误页，
                    // 直到用户重启 App（真机复现过）。清掉后网关一起来 poller 就自动重载。
                    loadedUrl = null
                    overlay.visibility = View.VISIBLE
                    overlayText.text = getString(R.string.overlay_failed, error?.description ?: "")
                }
            }
        }
        // 普通链接下载（面板调后端接口导出文件时走这条）。
        webView.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            startDownload(url, userAgent, contentDisposition, mimeType)
        }
        // 让 JS 能把内存里的 Blob 交给原生保存（见 BLOB_HOOK_JS）。
        if (!GatewayProfile.isRemote(this)) {
            webView.addJavascriptInterface(PanelFileBridge(), JS_BRIDGE)
        }
        installJsDialogBridge()
    }

    /**
     * 面板里大量用 `alert()` / `confirm()` 做提示与二次确认（关闭网关、删除账号、清空日志、
     * 清空 Key…）。WebView 在没有 WebChromeClient 时会把 JS 对话框直接丢掉：`confirm()`
     * 立刻返回 false，用户看到的就是「点了没反应」。这里把三个方法接到原生对话框上。
     */
    private fun installJsDialogBridge() {
        webView.webChromeClient = object : WebChromeClient() {
            override fun onJsAlert(view: WebView?, url: String?, message: String?, result: JsResult?): Boolean {
                if (result == null) return false
                showJsDialog(message.orEmpty(), null, okOnly = true) { result.confirm() }
                return true
            }

            override fun onJsConfirm(view: WebView?, url: String?, message: String?, result: JsResult?): Boolean {
                if (result == null) return false
                showJsDialog(message.orEmpty(), null, okOnly = false) { ok ->
                    if (ok) result.confirm() else result.cancel()
                }
                return true
            }

            override fun onJsPrompt(
                view: WebView?,
                url: String?,
                message: String?,
                defaultValue: String?,
                result: JsPromptResult?,
            ): Boolean {
                if (result == null) return false
                val input = EditText(this@MainActivity).apply {
                    setText(defaultValue.orEmpty())
                    setSelection(text.length)
                    setSingleLine()
                }
                showJsDialog(message.orEmpty(), input, okOnly = false) { ok ->
                    if (ok) result.confirm(input.text.toString()) else result.cancel()
                }
                return true
            }

            override fun onCreateWindow(
                view: WebView?,
                isDialog: Boolean,
                isUserGesture: Boolean,
                resultMsg: Message?,
            ): Boolean {
                // 面板的「在新窗口打开运行日志」是 target=_blank，WebView 默认不处理 = 点了没反应。
                // 手机上就用同一个 WebView 打开，不为一个链接再开一屏。
                val transport = resultMsg?.obj as? WebView.WebViewTransport ?: return false
                val capture = WebView(this@MainActivity)
                capture.webViewClient = object : WebViewClient() {
                    override fun shouldOverrideUrlLoading(v: WebView?, request: WebResourceRequest?): Boolean {
                        request?.url?.let { webView.loadUrl(it.toString()) }
                        capture.post { capture.destroy() }
                        return true
                    }
                }
                transport.webView = capture
                resultMsg?.sendToTarget()
                return true
            }

            /**
             * 面板里的 `<input type="file">`（导入备份、恢复数据）走这里。
             *
             * WebView 没有自己的文件选择器，不接管就永远弹不出来——用户看到的是
             * 「点导入没反应」。这里把系统的选择器拉起来，选完把 URI 回给页面，
             * 页面那边拿到的就是一个正常的 File 对象。
             */
            override fun onShowFileChooser(
                view: WebView?,
                callback: ValueCallback<Array<Uri>>?,
                params: WebChromeClient.FileChooserParams?,
            ): Boolean {
                if (callback == null) return false
                // 上一次没还的回调先结掉，否则页面会一直挂着一个等待状态。
                filePathCallback?.onReceiveValue(null)
                filePathCallback = callback
                // createIntent() 会带上 accept 类型与 multiple 设置；拿不到就退回通配，
                // 宁可让用户看到全部文件，也好过把要选的文件灰掉选不中。
                val intent = try {
                    params?.createIntent()
                } catch (t: Throwable) {
                    null
                } ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "*/*"
                }
                return try {
                    startActivityForResult(
                        Intent.createChooser(intent, getString(R.string.file_chooser_title)),
                        REQUEST_FILE,
                    )
                    true
                } catch (t: Throwable) {
                    // 没有文件管理器时也要把回调结掉，页面才不会僵在那里。
                    filePathCallback = null
                    callback.onReceiveValue(null)
                    false
                }
            }
        }
    }

    private fun showJsDialog(message: String, input: EditText?, okOnly: Boolean, onResult: (Boolean) -> Unit) {
        val builder = AlertDialog.Builder(this)
            .setMessage(message)
            .setPositiveButton(android.R.string.ok) { _, _ -> onResult(true) }
            .setOnCancelListener { onResult(false) }
        if (!okOnly) {
            builder.setNegativeButton(android.R.string.cancel) { _, _ -> onResult(false) }
        }
        if (input != null) builder.setView(input)
        builder.show()
    }

    override fun onResume() {
        super.onResume()
        // 在后台被切了深浅再回来时，系统不一定会补一次 onConfigurationChanged
        // （Activity 已 stop 的情况下）。这里比一下标记，变了就补刷，避免顶栏
        // 停在旧配色上。
        if (appliedDark != systemDark()) applyShellColors()
        syncNotificationPermission()
        ui.post(poller)
    }

    override fun onPause() {
        ui.removeCallbacks(poller)
        super.onPause()
    }

    override fun onDestroy() {
        // 回调不还回去，页面会一直挂着「等待选择文件」；Activity 都销毁了也没有
        // 谁能再来消费它，只能在这里结掉。
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
        pendingSave?.temp?.delete()
        pendingSave = null
        ui.removeCallbacks(poller)
        io.shutdown()
        super.onDestroy()
    }

    @Deprecated("android.app.Activity 的旧式结果回调，避免为一个文件选择引入 androidx.activity")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)

        // 面板的 <input type="file">：不管选没选中都要把回调还回去，
        // 否则页面一直停在「等待选择文件」，之后点导入也没反应。
        if (requestCode == REQUEST_FILE) {
            val callback = filePathCallback
            filePathCallback = null
            if (callback == null) return
            if (resultCode != RESULT_OK) {
                callback.onReceiveValue(null)
                return
            }
            val uris = collectPickedUris(data)
            callback.onReceiveValue(if (uris.isEmpty()) null else uris.toTypedArray())
            return
        }

        // 选好了保存位置：把缓存里的下载拷过去。
        if (requestCode == REQUEST_SAVE) {
            val pending = pendingSave
            pendingSave = null
            if (pending == null) return
            commitDownload(pending, if (resultCode == RESULT_OK) data?.data else null)
            return
        }

        if (resultCode != RESULT_OK) return
        val uri = data?.data ?: return
        // 现在只剩文件选择：手动更新的 ZIP。账号导入已经回到面板里做（OAuth）。
        if (requestCode == REQUEST_PROJECT) importProject(uri)
    }

    /** 单选取 `data`，多选取 `clipData`：两种都要收。 */
    private fun collectPickedUris(data: Intent?): List<Uri> {
        if (data == null) return emptyList()
        val out = ArrayList<Uri>()
        data.clipData?.let { clip ->
            for (i in 0 until clip.itemCount) clip.getItemAt(i)?.uri?.let(out::add)
        }
        if (out.isEmpty()) data.data?.let(out::add)
        return out
    }

    // ---------------------------------------------------------------- 面板的文件导出

    /**
     * 面板触发下载（导出备份、导出账号 JSON…）。
     *
     * WebView 默认什么都不做，用户看到的就是「点导出没反应」。这里分两段：
     * 先把内容取到缓存（http(s) 走带 Cookie 的请求，`data:` 直接解码），
     * 再让用户用系统选择器挑保存位置——不占存储权限，也不用猜下载目录。
     */
    private fun startDownload(url: String, userAgent: String?, disposition: String?, mimeType: String?) {
        val name = guessFileName(url, disposition)
        if (url.startsWith("data:", ignoreCase = true)) {
            val payload = url.substringAfter(',', "")
            val bytes = try {
                android.util.Base64.decode(payload, android.util.Base64.DEFAULT)
            } catch (t: Throwable) {
                null
            }
            if (bytes == null || bytes.isEmpty()) {
                Toast.makeText(this, R.string.download_unsupported, Toast.LENGTH_LONG).show()
                return
            }
            stageBytes(bytes, name, mimeType)
            return
        }
        if (!url.startsWith("http", ignoreCase = true)) {
            Toast.makeText(this, R.string.download_unsupported, Toast.LENGTH_LONG).show()
            return
        }
        Toast.makeText(this, R.string.download_preparing, Toast.LENGTH_SHORT).show()
        io.execute {
            val temp = File(cacheDir, CACHE_DOWNLOAD)
            try {
                fetchToFile(url, userAgent, temp)
            } catch (t: Throwable) {
                temp.delete()
                ui.post {
                    Toast.makeText(
                        this,
                        getString(R.string.download_failed, t.message ?: t.javaClass.simpleName),
                        Toast.LENGTH_LONG,
                    ).show()
                }
                return@execute
            }
            ui.post {
                pendingSave = PendingSave(temp, name)
                launchCreateDocument(name, mimeOf(name, mimeType))
            }
        }
    }

    /** 把内存里的字节落到缓存，再让用户挑保存位置（JS 的 Blob 导出走这条）。 */
    private fun stageBytes(bytes: ByteArray, name: String, mimeHint: String?) {
        io.execute {
            val temp = File(cacheDir, CACHE_DOWNLOAD)
            try {
                temp.outputStream().use { it.write(bytes) }
            } catch (t: Throwable) {
                temp.delete()
                ui.post {
                    Toast.makeText(
                        this,
                        getString(R.string.save_failed, t.message ?: "写入缓存失败"),
                        Toast.LENGTH_LONG,
                    ).show()
                }
                return@execute
            }
            ui.post {
                pendingSave = PendingSave(temp, name)
                launchCreateDocument(name, mimeOf(name, mimeHint))
            }
        }
    }

    /**
     * 取回下载内容。
     *
     * 手动带 Cookie：面板的导出接口在登录态后面，不带 Cookie 会拿到 401 页面
     * （然后被当成「文件」存下来，用户打开才发现是错的）。
     */
    private fun fetchToFile(url: String, userAgent: String?, target: File) {
        val connection = URL(url).openConnection() as HttpURLConnection
        connection.connectTimeout = 15_000
        connection.readTimeout = 60_000
        connection.instanceFollowRedirects = true
        CookieManager.getInstance().getCookie(url)?.takeIf { it.isNotBlank() }?.let {
            connection.setRequestProperty("Cookie", it)
        }
        if (!userAgent.isNullOrBlank()) connection.setRequestProperty("User-Agent", userAgent)
        try {
            val code = connection.responseCode
            if (code != HttpURLConnection.HTTP_OK) throw java.io.IOException("HTTP $code")
            connection.inputStream.use { input ->
                target.outputStream().use { out -> input.copyTo(out, 1 shl 16) }
            }
        } finally {
            connection.disconnect()
        }
    }

    private fun launchCreateDocument(name: String, mime: String) {
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = mime
            putExtra(Intent.EXTRA_TITLE, name)
        }
        try {
            startActivityForResult(intent, REQUEST_SAVE)
        } catch (t: Throwable) {
            pendingSave?.temp?.delete()
            pendingSave = null
            Toast.makeText(
                this,
                getString(R.string.save_failed, t.message ?: "没有可用的文件管理器"),
                Toast.LENGTH_LONG,
            ).show()
        }
    }

    private fun commitDownload(pending: PendingSave, target: Uri?) {
        if (target == null) {
            pending.temp.delete()
            return
        }
        io.execute {
            try {
                contentResolver.openOutputStream(target)?.use { out ->
                    pending.temp.inputStream().use { input -> input.copyTo(out, 1 shl 16) }
                } ?: throw java.io.IOException("目标位置不可写")
                pending.temp.delete()
                ui.post {
                    Toast.makeText(
                        this,
                        getString(R.string.download_ok, pending.name),
                        Toast.LENGTH_LONG,
                    ).show()
                }
            } catch (t: Throwable) {
                pending.temp.delete()
                ui.post {
                    Toast.makeText(
                        this,
                        getString(R.string.save_failed, t.message ?: t.javaClass.simpleName),
                        Toast.LENGTH_LONG,
                    ).show()
                }
            }
        }
    }

    /** 文件名：优先 Content-Disposition（含 RFC 5987 的 `filename*=`），否则取 URL 末段。 */
    private fun guessFileName(url: String, disposition: String?): String {
        disposition?.let { raw ->
            Regex("""filename\*\s*=\s*[^']*'[^']*'([^;]+)""", RegexOption.IGNORE_CASE)
                .find(raw)?.groupValues?.getOrNull(1)?.takeIf { it.isNotBlank() }
                ?.let { return Uri.decode(it.trim()) }
            Regex("""filename\s*=\s*"?([^";]+)"?""", RegexOption.IGNORE_CASE)
                .find(raw)?.groupValues?.getOrNull(1)?.takeIf { it.isNotBlank() }
                ?.let { return it.trim() }
        }
        val last = try { Uri.parse(url).lastPathSegment } catch (t: Throwable) { null }
        return last?.takeIf { it.isNotBlank() } ?: "download"
    }

    private fun mimeOf(name: String, hint: String?): String {
        hint?.takeIf { it.isNotBlank() && it != "application/octet-stream" }?.let { return it }
        return when (name.substringAfterLast('.', "").lowercase()) {
            "zip" -> "application/zip"
            "json" -> "application/json"
            "txt", "log" -> "text/plain"
            "html" -> "text/html"
            "csv" -> "text/csv"
            "png" -> "image/png"
            "jpg", "jpeg" -> "image/jpeg"
            "pdf" -> "application/pdf"
            else -> "application/octet-stream"
        }
    }

    /**
     * 面板导出 Blob 时的落点。
     *
     * 只暴露一个 `saveBlob`：JS 把 Blob 读成 base64 传进来，这里落缓存再让用户
     * 挑位置。接口只在本地托管时注入（见 [configureWebView]），能调到的只有
     * 面板自己。
     */
    private inner class PanelFileBridge {
        @JavascriptInterface
        fun saveBlob(name: String, base64: String) {
            if (base64.isBlank()) return
            val safeName = name.ifBlank { "export.bin" }.replace('/', '_')
            val bytes = try {
                android.util.Base64.decode(base64, android.util.Base64.DEFAULT)
            } catch (t: Throwable) {
                null
            }
            if (bytes == null || bytes.isEmpty()) {
                ui.post {
                    Toast.makeText(
                        this@MainActivity,
                        getString(R.string.save_failed, "内容解码失败"),
                        Toast.LENGTH_LONG,
                    ).show()
                }
                return
            }
            if (bytes.size > MAX_BLOB_BYTES) {
                ui.post {
                    Toast.makeText(
                        this@MainActivity,
                        getString(R.string.save_failed, "单个文件超过 ${MAX_BLOB_BYTES / (1 shl 20)} MB"),
                        Toast.LENGTH_LONG,
                    ).show()
                }
                return
            }
            stageBytes(bytes, safeName, null)
        }
    }

    /**
     * 手动更新：装上用户选中的那份网关 ZIP（仓库 Download ZIP 的原包）。
     *
     * 解压交给 Python 侧做：路径校验、找项目根、读版本号都在那边，Kotlin 只负责
     * 把 SAF 的输入流落到缓存文件。文件只要是个能认出项目根的 ZIP 就行——不看
     * 来源、不要凭证，换代码这件事本身没有身份概念。
     */
    private fun importProject(uri: Uri) {
        Toast.makeText(this, R.string.project_installing, Toast.LENGTH_SHORT).show()
        io.execute {
            // 先停掉前台服务，避免解压与运行中的网关抢同一份数据目录。
            GatewayService.send(this, GatewayService.ACTION_STOP)
            Thread.sleep(300)
            val zip = GatewayBridge.stageZip(this) { contentResolver.openInputStream(uri) }
            if (zip == null) {
                ui.post {
                    Toast.makeText(
                        this,
                        getString(R.string.project_import_failed, "读取压缩包失败"),
                        Toast.LENGTH_LONG,
                    ).show()
                }
                return@execute
            }
            // 装过项目就是「更新」口径（失败也别报成安装失败）。
            applyProject(zip, update = GatewayBridge.projectRoot(this) != null)
        }
    }

    /**
     * 菜单里的「自动更新」：走与首装「自动更新」完全相同的下载/解压流程。
     *
     * 没装过项目时也算一次更新（区别只在文案），用户点它就是要最新的一份，
     * 不该被一句「还没有项目」挡回来。
     */
    private fun startUpdate() {
        if (autoImporting) return
        startAutoImport(update = GatewayBridge.projectRoot(this) != null)
    }

    /**
     * 「自动导入」：直接下载仓库 main 的最新 ZIP 再装上。
     *
     * 和手动导入相比只多了「下载」这一步——解压、切指针、重启进程全部复用
     * [applyProject]，两条路径的产物完全一致，不需要在手机上再验证一遍逻辑。
     * 下载在同一个单线程 executor 上排队，跟解压天然互斥。
     *
     * @param update 已经装过项目时用「更新」的口径（文案与状态栏都换成更新）。
     */
    private fun startAutoImport(update: Boolean = false) {
        if (autoImporting) return
        autoImporting = true
        autoImportIsUpdate = update
        // 更新时面板还开着，也必须把覆盖层拉出来：下载 2.6MB 有好几秒，
        // 只靠 Toast 看不到百分比，用户会以为点了没反应。
        overlay.visibility = View.VISIBLE
        overlayAction.isEnabled = false
        overlayAuto.isEnabled = false
        overlayAuto.visibility = if (update) View.GONE else View.VISIBLE
        overlayAuto.text = getString(if (update) R.string.update_running else R.string.auto_import_running)
        overlayText.text = getString(R.string.auto_import_connecting, 1, GatewayBridge.PROJECT_ZIP_URLS.size)
        statusText.text = getString(if (update) R.string.status_updating else R.string.status_importing)
        io.execute {
            GatewayService.send(this, GatewayService.ACTION_STOP)
            Thread.sleep(300)
            val download =             GatewayBridge.downloadProjectZip(
                this,
                urls = GatewayBridge.PROJECT_ZIP_URLS,
                onAttempt = { index, count ->
                    ui.post {
                        if (autoImporting) {
                            overlayText.text = getString(R.string.auto_import_connecting, index, count)
                        }
                    }
                },
                onProgress = { pct, done, total ->
                    ui.post {
                        if (!autoImporting) return@post
                        overlayText.text = when {
                            pct < 0 || total <= 0 ->
                                getString(R.string.auto_import_progress_unknown, formatBytes(done))
                            autoImportIsUpdate ->
                                getString(R.string.update_downloading, pct, formatBytes(done))
                            else ->
                                getString(R.string.auto_import_progress, pct, formatBytes(done))
                        }
                    }
                },
            )
            val zip = download.file
            if (zip == null) {
                val message = getString(
                    if (update) R.string.update_failed else R.string.auto_import_failed,
                    download.error,
                )
                ui.post { finishAutoImport(message) }
                return@execute
            }
            ui.post {
                overlayText.text = getString(
                    if (update) R.string.update_installing else R.string.auto_import_installing
                )
            }
            applyProject(zip, update)
        }
    }

    /** 自动导入/更新失败后的收尾：恢复按钮与引导文案，让用户能直接再试一次。 */
    private fun finishAutoImport(message: String?) {
        autoImporting = false
        // 远程接入本来就不导入项目，失败时同样该把覆盖层
        // 收起、回到面板重试。
        val hasProject = hasLocalRuntime()
        overlayAction.isEnabled = true
        overlayAuto.isEnabled = true
        // 自动导入按钮只服务首装：已经装过项目时它不该再占位置（更新走菜单）。
        overlayAuto.visibility = if (hasProject) View.GONE else View.VISIBLE
        overlayAuto.text = getString(R.string.overlay_auto_import)
        autoImportIsUpdate = false
        if (message != null) {
            if (hasProject) {
                // 更新失败：旧项目还在、面板还能用，把覆盖层收起来只弹一句原因，
                // 别让一个失败的提示挡住用户继续干活。
                overlay.visibility = View.GONE
                loadedUrl = null
            } else {
                overlayText.text = getString(R.string.overlay_no_project)
            }
            Toast.makeText(this, message, Toast.LENGTH_LONG).show()
        }
    }

    /**
     * 把已经落到缓存的 ZIP 装上：解压 → 提示 → 重新起服务。
     *
     * 手动导入、自动导入、菜单更新三条路径共用，避免它们在「失败文案」这类
     * 细节上跑偏。调用方必须在后台线程（内部会做解压重活）。
     *
     * 全程不重启进程：Python 侧 install() 已经会把旧项目 import 进来的模块
     * 从 sys.modules 里摘掉，所以这里直接重新 start() 加载的就是新代码。
     * （重启进程在 Android 10+ 上等于把用户丢在桌面——进程死后系统会拒绝
     * 后台启动 Activity，闹钟怎么排都没用，真机验证过。）
     *
     * @param update 已经装过项目时的覆盖升级，决定成功/失败用「更新」口径的文案。
     */
    private fun applyProject(zip: File, update: Boolean = false) {
        val result = GatewayBridge.installProject(this, zip)
        ui.post {
            if (!result.optBoolean("ok")) {
                val message = getString(
                    if (update) R.string.update_failed else R.string.project_import_failed,
                    result.optString("error"),
                )
                finishAutoImport(message)
                return@post
            }
            val version = result.optString("version").ifBlank { "未知版本" }
            val files = result.optInt("files_extracted", 0)
            Toast.makeText(
                this,
                getString(
                    if (update) R.string.update_ok else R.string.project_import_ok,
                    version,
                    files,
                ),
                Toast.LENGTH_LONG,
            ).show()
            finishAutoImport(null)
            // 置空 loadedUrl：面板要按新版本重新载一次，否则 WebView 里还是
            // 旧项目 render 出来的那一页。
            loadedUrl = null
            if (!GatewayProfile.isRemote(this)) {
                GatewayService.send(this, GatewayService.ACTION_START)
            }
            ui.postDelayed(poller, 600)
        }
    }

    private fun formatBytes(bytes: Long): String = when {
        bytes >= 1 shl 20 -> String.format(java.util.Locale.US, "%.1f MB", bytes / 1048576.0)
        bytes >= 1 shl 10 -> String.format(java.util.Locale.US, "%d KB", bytes / 1024)
        else -> "$bytes B"
    }

    /**
     * 手机现在是深色模式吗。
     *
     * 只看 `uiMode` 而不看 `resources.configuration.isNightModeActive`（API 29+），
     * 是因为 minSdk 是 26，位运算在所有支持版本上都可用。
     */
    private fun systemDark(): Boolean =
        (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES

    /**
     * 面板地址。`sysdark=1|0` 是外壳交给页面的「系统深色」权威值：
     *
     * WebView 报的 `prefers-color-scheme` 取决于 **App 主题**而不是系统设置，我们
     * 的外壳是 `Theme.Material.Light`，手机切到深色时它仍然报 light，面板里选
     * 「跟随系统」就会一直停在浅色。把系统值直接放进 URL，页面脚本在首帧之前就能
     * 读到，不依赖任何原生注入的时序。
     *
     * 面板路径固定是 `/`；远程接入时前缀不是 127.0.0.1，而是用户填的那台设备。
     */
    private fun panelUrl(port: Int): String =
        GatewayProfile.panelBase(this, port) + "?sysdark=" + (if (systemDark()) "1" else "0")

    override fun onBackPressed() {
        if (webView.canGoBack()) webView.goBack() else super.onBackPressed()
    }

    // ---------------------------------------------------------------- 菜单
    private fun showMenu(anchor: View) {
        val menu = PopupMenu(this, anchor)
        menu.menu.add(0, MENU_RESTART, 0, getString(R.string.menu_restart))
        menu.menu.add(0, MENU_SETTINGS, 1, getString(R.string.menu_settings))
        // 「手动更新」与「自动更新」做的是同一件事——换一份网关代码，区别只在
        // 源码从哪来：前者选你手上的 ZIP（离线、可装任意版本），后者联网下仓库
        // main。两条都不需要凭证，所以菜单里不再有「导入项目」这类前置动作。
        menu.menu.add(0, MENU_PROJECT, 2, getString(R.string.menu_project_import))
        menu.menu.add(0, MENU_PROJECT_UPDATE, 3, getString(R.string.menu_project_update))
        menu.menu.add(0, MENU_COPY, 4, getString(R.string.menu_copy))
        // 「在浏览器中打开」紧挨「复制 API 地址」：两者都是「把地址拿去别处用」，
        // 一个给客户端填，一个给浏览器看，放在一起才好找。
        menu.menu.add(0, MENU_OPEN_BROWSER, 5, getString(R.string.menu_open_browser))
        menu.menu.add(0, MENU_LOG, 6, getString(R.string.menu_log))
        menu.menu.add(0, MENU_KEEPALIVE, 7, getString(R.string.menu_keepalive))
        menu.menu.add(0, MENU_ABOUT, 8, getString(R.string.menu_about))
        menu.menu.add(0, MENU_EXIT, 9, getString(R.string.menu_exit))
        menu.setOnMenuItemClickListener { item: MenuItem ->
            when (item.itemId) {
                MENU_RESTART -> {
                    GatewayService.send(this, GatewayService.ACTION_RESTART)
                    Toast.makeText(this, R.string.toast_restarting, Toast.LENGTH_SHORT).show()
                }
                MENU_SETTINGS -> showSettings()
                MENU_PROJECT -> launchProjectImport()
                MENU_PROJECT_UPDATE -> startUpdate()
                MENU_COPY -> copyApiBase()
                MENU_OPEN_BROWSER -> openInBrowser()
                MENU_LOG -> showLog()
                MENU_KEEPALIVE -> openAppDetails()
                MENU_ABOUT -> showAbout()
                MENU_EXIT -> exitApp()
            }
            true
        }
        menu.show()
    }

    /**
     * 跳到系统的应用详情页，让用户自己开「自启动 / 省电策略 / 通知」。
     *
     * 这三项各家 ROM 的文案和入口都不一样（MIUI 叫自启动与省电策略、ColorOS 叫
     * 允许后台活动），App 没法代劳也没法可靠检测，只能把用户送到能点的地方。
     * 真机上最常见的失联原因是省电策略把进程冻了：网关端口还在监听，请求却没人处理。
     */
    private fun openAppDetails() {
        val intent = Intent(
            android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
            Uri.fromParts("package", packageName, null),
        )
        startActivity(intent)
    }

    /**
     * 退出：停掉网关与前台服务，然后关掉 App。
     *
     * 菜单里不再单列「启动/停止」：停止网关仍可从通知栏的「停止」按钮做（那才是
     * 「想让它别跑」的入口），启动则由覆盖层的「启动网关」按钮或「打开 App 时自动
     * 启动」负责。菜单里的「退出」语义是「我要走了」——所以要连网关一起停掉，
     * 否则前台服务会把 App 进程留在后台，通知栏也一直挂着，用户以为退出了其实没退。
     */
    private fun exitApp() {
        GatewayService.send(this, GatewayService.ACTION_STOP)
        loadedUrl = null
        Toast.makeText(this, R.string.toast_exited, Toast.LENGTH_SHORT).show()
        finishAffinity()
    }

    /**
     * 选一个网关项目压缩包。
     *
     * type 故意留成通配：不同文件管理器给 .zip 报的 MIME 并不统一
     * （application/zip、application/x-zip-compressed、octet-stream 都见过），
     * 限定成 zip 会让一部分机型里文件直接变灰选不中。选中后由 Python 侧校验，
     * 不是 ZIP 会明确报错，比「选不中」好排查。
     */
    private fun launchProjectImport() {
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
        }
        startActivityForResult(intent, REQUEST_PROJECT)
    }

    private fun copyApiBase() {
        // 远程接入时复制的是那台设备的 /v1，不是本机回环——否则客户端填了也连不上。
        val text = GatewayProfile.apiBase(this, Prefs.port(this))
        val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        clipboard.setPrimaryClip(ClipData.newPlainText("api-base", text))
        Toast.makeText(this, getString(R.string.toast_copied, text), Toast.LENGTH_LONG).show()
    }

    /**
     * 用系统浏览器打开网关面板。
     *
     * 和 WebView 里的面板是**同一个地址**，所以本地跑时是 `127.0.0.1:<实际端口>`，
     * 远程接入时是用户填的那台设备——两种情况都由 `GatewayProfile.panelBase`
     * 算好（含端口顺延后的真实端口），不在这里另拼一遍。
     *
     * 不带 `?sysdark=`：那个参数是给 App 内 WebView 跟随系统深浅用的，浏览器
     * 自己有 `prefers-color-scheme`，硬塞一个值反而会把它锁死。
     *
     * 用 ACTION_VIEW + 显式 BROWSABLE 过滤：没装浏览器时会抛
     * ActivityNotFoundException，捕获后提示用户，而不是让 App 直接崩掉。
     */
    private fun openInBrowser() {
        openUrl(GatewayProfile.panelBase(this, Prefs.port(this)))
    }

    /**
     * 用系统浏览器打开任意 http(s) 地址。
     *
     * 菜单「在浏览器中打开」、顶部状态栏那一行、关于页里的仓库地址都走这里，
     * 异常兜底只有一份。没装浏览器时会抛 `ActivityNotFoundException`，捕获后
     * 提示用户，而不是让 App 直接崩掉。
     */
    private fun openUrl(url: String) {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url)).apply {
            addCategory(Intent.CATEGORY_BROWSABLE)
            // 排除「用本 App 自己打开」，否则会转回 WebView，看起来像点了没反应。
            `package` = null
        }
        try {
            startActivity(intent)
        } catch (e: ActivityNotFoundException) {
            Toast.makeText(this, getString(R.string.toast_no_browser, url), Toast.LENGTH_LONG).show()
        } catch (e: SecurityException) {
            // 个别 ROM 的「默认浏览器被禁用」也会走到这里，同样不该崩。
            Toast.makeText(this, getString(R.string.toast_no_browser, url), Toast.LENGTH_LONG).show()
        }
    }

    private fun showSettings() {
        val padding = (16 * resources.displayMetrics.density).toInt()
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(padding, padding, padding, 0)
        }

        val portLabel = TextView(this).apply { text = getString(R.string.settings_port) }
        val portInput = EditText(this).apply {
            inputType = android.text.InputType.TYPE_CLASS_NUMBER
            setText(Prefs.port(this@MainActivity).toString())
        }
        val lanSwitch = Switch(this).apply {
            text = getString(R.string.settings_lan)
            isChecked = Prefs.lan(this@MainActivity)
        }
        val portHopSwitch = Switch(this).apply {
            text = getString(R.string.settings_port_hop)
            isChecked = Prefs.portHop(this@MainActivity)
        }
        val autoSwitch = Switch(this).apply {
            text = getString(R.string.settings_autostart)
            isChecked = Prefs.autoStart(this@MainActivity)
        }
        val updateCheckSwitch = Switch(this).apply {
            text = getString(R.string.settings_update_check)
            isChecked = Prefs.updateCheckOnLaunch(this@MainActivity)
        }
        val remoteSwitch = Switch(this).apply {
            text = getString(R.string.settings_remote)
            isChecked = Prefs.remote(this@MainActivity)
        }
        val remoteInput = EditText(this).apply {
            hint = getString(R.string.settings_remote_address)
            setText(Prefs.remoteBase(this@MainActivity))
        }
        val remoteHint = TextView(this).apply {
            text = getString(R.string.settings_hint_remote)
            textSize = 11f
            setPadding(0, padding / 2, 0, 0)
        }
        val hint = TextView(this).apply {
            text = getString(R.string.settings_hint)
            textSize = 12f
            setPadding(0, padding / 2, 0, 0)
        }
        container.addView(portLabel)
        container.addView(portInput)
        container.addView(lanSwitch)
        container.addView(portHopSwitch)
        container.addView(autoSwitch)
        container.addView(updateCheckSwitch)
        container.addView(remoteSwitch)
        container.addView(remoteInput)
        container.addView(remoteHint)
        container.addView(hint)

        AlertDialog.Builder(this)
            .setTitle(R.string.menu_settings)
            .setView(ScrollView(this).apply { addView(container) })
            .setPositiveButton(android.R.string.ok) { _, _ ->
                val port = portInput.text.toString().toIntOrNull()
                if (port == null || port !in 1024..65535) {
                    Toast.makeText(this, R.string.settings_bad_port, Toast.LENGTH_LONG).show()
                    return@setPositiveButton
                }
                val rawBase = remoteInput.text.toString().trim()
                val hostPart = rawBase.removePrefix("https://").removePrefix("http://").trimEnd('/')
                if (remoteSwitch.isChecked && hostPart.isNotBlank() && !HOST_RE.matches(hostPart)) {
                    Toast.makeText(this, R.string.settings_bad_address, Toast.LENGTH_LONG).show()
                    return@setPositiveButton
                }
                val normalised = GatewayProfile.normaliseBase(rawBase)
                val remoteChanged =
                    remoteSwitch.isChecked != Prefs.remote(this) ||
                        normalised != GatewayProfile.normaliseBase(Prefs.remoteBase(this))
                val changed = port != Prefs.port(this) || lanSwitch.isChecked != Prefs.lan(this) ||
                    portHopSwitch.isChecked != Prefs.portHop(this)
                Prefs.setPort(this, port)
                Prefs.setLan(this, lanSwitch.isChecked)
                Prefs.setPortHop(this, portHopSwitch.isChecked)
                Prefs.setAutoStart(this, autoSwitch.isChecked)
                Prefs.setUpdateCheckOnLaunch(this, updateCheckSwitch.isChecked)
                Prefs.setRemote(this, remoteSwitch.isChecked)
                Prefs.setRemoteBase(this, normalised)
                if (changed || remoteChanged) {
                    // 面板地址变了就要重新载一次；远程模式没有本地进程可重启，
                    // 只要让轮询立刻按新地址探一次即可。
                    loadedUrl = null
                    if (Prefs.remote(this)) {
                        ui.postDelayed(poller, 200)
                    } else {
                        GatewayService.send(this, GatewayService.ACTION_RESTART)
                    }
                }
            }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
    }

    private fun showLog() {
        // 远程接入时网关进程不在本机，日志要看运行网关那一侧。
        val text = if (GatewayProfile.isRemote(this)) {
            getString(R.string.log_remote)
        } else {
            GatewayBridge.logTail(this, 400).ifBlank { getString(R.string.log_empty) }
        }
        val view = TextView(this).apply {
            this.text = text
            textSize = 11f
            setPadding(24, 16, 24, 16)
            setTextIsSelectable(true)
        }
        AlertDialog.Builder(this)
            .setTitle(R.string.menu_log)
            .setView(ScrollView(this).apply { addView(view) })
            .setPositiveButton(android.R.string.ok, null)
            .show()
    }

    /**
     * 「关于与项目信息」：App 版本和网关落在哪一份代码上，放在同一个对话框里。
     *
     * 这两件事原来是两页，但用户打开任何一页想知道的都是「现在跑的到底是什么」，
     * 分成两处只会让人来回切。合并后正好把两个更新入口摆在按钮位上：看着版本号
     * 发现旧了，直接就地更新，不用退出去再翻菜单。
     */
    private fun showAbout() {
        val root = GatewayBridge.projectRoot(this)
        val body = buildString {
            append(getString(R.string.about_app_version, BuildConfig.VERSION_NAME))
            append('\n')
            append(getString(R.string.about_repo, REPO_URL))
            append("\n\n")
            val mode = if (GatewayProfile.isRemote(this@MainActivity)) "远程接入" else "本地托管"
            append(getString(R.string.about_mode, GatewayProfile.label(), mode))
            append('\n')
            append(getString(R.string.about_endpoint,
                GatewayProfile.baseUrl(this@MainActivity, Prefs.port(this@MainActivity))))
            append("\n\n")
            if (root == null && GatewayProfile.isRemote(this@MainActivity)) {
                append(getString(R.string.about_remote_hint))
            } else if (root == null) {
                append(getString(R.string.project_none_hint))
            } else {
                val info = GatewayBridge.describeProject(this@MainActivity)
                val imported = Prefs.projectImportedAt(this@MainActivity)
                val stamp = if (imported > 0) {
                    java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", java.util.Locale.getDefault())
                        .format(java.util.Date(imported))
                } else {
                    "未知"
                }
                append(getString(R.string.project_version, info.optString("version").ifBlank { "未知" }))
                append('\n')
                append(getString(R.string.project_imported, stamp))
                append('\n')
                append(getString(R.string.project_path, root.absolutePath))
                append('\n')
                append(getString(R.string.project_panel, if (info.optBoolean("has_panel")) "正常" else "缺失 dashboard.html"))
                append('\n')
                append(getString(R.string.project_data, GatewayBridge.dataDir(this@MainActivity).absolutePath))
                append("\n\n")
            }
            append(getString(R.string.about_body))
        }
        // setMessage 只画纯文本，链接点不动。改成带 LinkMovementMethod 的自定义
        // 正文：仓库地址可点，且点开走系统浏览器——和「在浏览器中打开」同一条路径。
        val messageView = TextView(this).apply {
            text = withRepoLink(body)
            setTextIsSelectable(true)
            val pad = (20 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad / 2, pad, 0)
            movementMethod = android.text.method.LinkMovementMethod.getInstance()
        }
        AlertDialog.Builder(this)
            .setTitle(R.string.menu_about)
            .setView(messageView)
            // 两个按钮就是两个更新入口，措辞与菜单一致；「关闭」放 cancel 位。
            .setPositiveButton(R.string.menu_project_import) { _, _ -> launchProjectImport() }
            .setNeutralButton(R.string.menu_project_update) { _, _ -> startUpdate() }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
    }

    /**
     * 把正文里的仓库地址包成可点击的链接。
     *
     * 只认 `REPO_URL` 这一个字面量：正文其余部分是版本号、路径、绝对路径，
     * 不做通用 URL 识别，免得把文件路径也当链接。
     */
    private fun withRepoLink(body: String): android.text.SpannableString {
        val spannable = android.text.SpannableString(body)
        val start = body.indexOf(REPO_URL)
        if (start < 0) return spannable
        // 用自定义 ClickableSpan 而不是 URLSpan：URLSpan 自己发 ACTION_VIEW，
        // 这里统一走 openUrl()，和菜单「在浏览器中打开」共用同一套异常兜底，
        // 也不会因为本 App 声明了 BROWSABLE 而被转回自己的 WebView。
        val link = object : android.text.style.ClickableSpan() {
            override fun onClick(widget: View) = openUrl(REPO_URL)
            override fun updateDrawState(ds: android.text.TextPaint) {
                super.updateDrawState(ds)
                ds.isUnderlineText = true
                ds.color = ContextCompat.getColor(this@MainActivity, R.color.colorPrimary)
            }
        }
        spannable.setSpan(link, start, start + REPO_URL.length,
                          android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        return spannable
    }

    // ---------------------------------------------------------------- 状态
    /**
     * 探活。**先问自己的运行环境，再看端口通不通。**
     *
     * 只看 `127.0.0.1:<port>/health` 是不够的：端口被别的进程占着时（典型场景是
     * 用户在同一台手机的 Termux 里也跑着一份网关），HTTP 探活会探到**别人**，
     * 界面显示「运行中」、WebView 载入别人的面板，而本 App 的网关其实根本没起来。
     * 运行环境（`GatewayService.lastStatus`）才是「我们这份有没有在跑」的唯一真源。
     */
    private fun fetchHealth(): Health {
        val state = GatewayService.lastStatus
        // 远程接入没有「自己的运行环境」可问，能不能用只看目标地址通不通。
        if (GatewayProfile.isRemote(this)) {
            return probeHealth(GatewayProfile.healthUrl(this, Prefs.port(this)))
        }
        if (state == null || !state.optBoolean("running")) {
            return Health(false, 0, 0, state?.optString("error").orEmpty())
        }
        return probeHealth(GatewayProfile.healthUrl(this, Prefs.port(this)))
    }

    /** 探活：`GET /health`（accounts / accounts_ready），只有 200 算可达。 */
    private fun probeHealth(urlText: String): Health {
        val connection = URL(urlText).openConnection() as HttpURLConnection
        return try {
            connection.connectTimeout = 1500
            connection.readTimeout = 1500
            connection.requestMethod = "GET"
            val code = connection.responseCode
            if (code != 200) return Health(false, 0, 0)
            val body = connection.inputStream.bufferedReader().use { it.readText() }
            val json = if (body.isBlank()) JSONObject() else JSONObject(body)
            val (accounts, usable) = GatewayProfile.normaliseHealth(json)
            Health(true, accounts, usable)
        } catch (t: Throwable) {
            Health(false, 0, 0)
        } finally {
            connection.disconnect()
        }
    }

    private fun render(health: Health) {
        val port = Prefs.port(this)

        // 自动导入/更新期间，覆盖层与状态栏都归进度文案管：轮询每 2.5s 跑一次，
        // 若在这里改写，会分别造成「进度被打断」「覆盖层被藏起来」「网关还没停干净
        // 的瞬间把面板载进来」三种错觉。等收尾（finishAutoImport）之后再交给轮询。
        if (autoImporting) return

        // 状态栏那行只在「网关真的在跑」时可点（点开浏览器）。这里每轮先复位，
        // 下面真正在跑的分支再打开——否则停掉网关后那一行仍显示旧地址，点下去
        // 打开的是一个连不上的页面。
        statusText.isEnabled = false

        // 真正空壳（没开远程且没导入 ZIP）才提示「导入压缩包」。远程接入的
        // 网关在别处跑，不需要导入 ZIP，不该被这段引导挡住面板。
        if (!hasLocalRuntime()) {
            statusDot.setBackgroundResource(R.drawable.dot_idle)
            statusText.text = getString(R.string.status_no_project)
            overlay.visibility = View.VISIBLE
            overlayAuto.visibility = View.VISIBLE
            overlayText.text = getString(R.string.overlay_no_project)
            overlayAction.text = getString(R.string.overlay_import_project)
            overlayAction.isEnabled = true
            return
        }
        overlayAction.text = getString(
            if (GatewayProfile.isRemote(this)) R.string.overlay_retry else R.string.overlay_action)
        // 项目已导入（或远程接入）：自动导入只服务首次安装，装好之后就不再占位置。
        overlayAuto.visibility = View.GONE

        if (health.reachable) {
            statusDot.setBackgroundResource(R.drawable.dot_running)
            statusText.text = if (GatewayProfile.isRemote(this)) {
                getString(R.string.status_remote_running,
                    GatewayProfile.baseUrl(this, port), health.usable, health.accounts)
            } else {
                getString(R.string.status_running, port, health.usable, health.accounts)
            }
            // 在跑才有可点的地址：点它用浏览器打开同一个面板。
            statusText.isEnabled = true
            overlay.visibility = View.GONE
            // ?sysdark= 把系统深浅色带给面板：WebView 的 prefers-color-scheme 跟的是
            // App 主题（外壳是 Light），手机切深色它照样报浅色，「跟随系统」就失效了。
            // 切深浅时 Activity 不重建（清单放行了 uiMode），页面也不重载，
            // 新值由 onConfigurationChanged 派事件过去；这里只在首次加载时起作用。
            val target = panelUrl(port)
            if (loadedUrl != target) {
                loadedUrl = target
                webView.loadUrl(target)
            }
        } else {
            statusDot.setBackgroundResource(R.drawable.dot_idle)
            if (health.error.isNotBlank()) {
                // 起不来时把原因摆出来。只说「已停止」用户不知道下一步做什么，
                // 而端口被占用（同一台手机上还跑着另一份网关）是最常见的一种。
                statusText.text = getString(R.string.status_failed, health.error)
                overlay.visibility = View.VISIBLE
                overlayText.text = getString(R.string.overlay_start_failed, health.error)
            } else {
                statusText.text = if (GatewayProfile.isRemote(this)) {
                    getString(R.string.status_remote_stopped)
                } else if (GatewayService.active) {
                    getString(R.string.status_starting)
                } else {
                    getString(R.string.status_stopped)
                }
                if (loadedUrl == null) {
                    overlay.visibility = View.VISIBLE
                    overlayText.text = if (GatewayProfile.isRemote(this)) {
                        getString(R.string.overlay_remote_failed,
                            GatewayProfile.baseUrl(this, port))
                    } else {
                        getString(R.string.overlay_idle)
                    }
                }
            }
        }
    }

    companion object {
        private const val REQUEST_PROJECT = 1002
        /** 远程地址只允许 主机/端口 字符：不给路径、查询串和空白混进 origin。 */
        private val HOST_RE = Regex("""[A-Za-z0-9._\-\[\]:]+""")
        // WebView 首帧底色 = 面板的 bg（浅色 #f4f6f9 / 深色 #0f1115），
        // 与 @color/page_bg 同值。面板第一帧到达前露出的就是它，两边同色才不闪。
        private const val COLOR_WEB_BG_LIGHT = 0xFFF4F6F9.toInt()
        private const val COLOR_WEB_BG_DARK = 0xFF0F1115.toInt()
        private const val MENU_RESTART = 2
        private const val MENU_SETTINGS = 3
        private const val MENU_PROJECT = 4
        private const val MENU_PROJECT_UPDATE = 11
        private const val MENU_COPY = 7
        private const val MENU_LOG = 8
        private const val MENU_ABOUT = 9
        private const val MENU_EXIT = 10
        private const val MENU_KEEPALIVE = 12
        private const val MENU_OPEN_BROWSER = 13

        /** 本容器的仓库地址（关于页展示；点它用浏览器打开）。 */
        private const val REPO_URL = "https://github.com/CRFH67I3/APythonContainer"

        /** 面板 `<input type="file">` 的选择器请求码。 */
        private const val REQUEST_FILE = 1003
        /** 导出时选保存位置的请求码。 */
        private const val REQUEST_SAVE = 1004
        /** 导出内容先落这个缓存文件，选好位置再拷走。 */
        private const val CACHE_DOWNLOAD = "panel-download.tmp"
        /** JS 侧的入口名，与 [BLOB_HOOK_JS] 里的调用必须一致。 */
        private const val JS_BRIDGE = "APyFiles"
        /** 单个 Blob 导出的上限：base64 走一遍字符串，太大容易把页面撑爆。 */
        private const val MAX_BLOB_BYTES = 64 * 1024 * 1024

        /**
         * 把面板里「JS 现造 Blob 再 a.click()」的下载接回原生。
         *
         * 这类下载不经过 DownloadListener（URL 是 `blob:`，WebView 没有对应的
         * 网络请求），面板的导出按钮因此完全没反应。钩子做两件事：
         *   1. 记住 createObjectURL 生成的每个 Blob，才能按 URL 反查内容；
         *   2. 在捕获阶段拦下带 download 属性的 `<a>`，把 Blob 读成 base64 交给原生。
         * 幂等（`__apyFileHook` 标记），重复注入无副作用。
         */
        private val BLOB_HOOK_JS = """
            (function () {
              if (window.__apyFileHook) { return; }
              window.__apyFileHook = true;
              var blobs = {};
              var origCreate = URL.createObjectURL;
              if (origCreate) {
                URL.createObjectURL = function (b) {
                  var u = origCreate.call(URL, b);
                  try { blobs[u] = b; } catch (e) {}
                  return u;
                };
              }
              function bridge(name, data) {
                try {
                  if (window.APyFiles && window.APyFiles.saveBlob) {
                    window.APyFiles.saveBlob(name, data);
                  }
                } catch (e) {}
              }
              function sendBlob(blob, name) {
                try {
                  var reader = new FileReader();
                  reader.onload = function () {
                    var s = String(reader.result || '');
                    var comma = s.indexOf(',');
                    if (comma < 0) { return; }
                    bridge(name, s.slice(comma + 1));
                  };
                  reader.readAsDataURL(blob);
                } catch (e) {}
              }
              document.addEventListener('click', function (ev) {
                var el = ev.target;
                while (el && el.tagName !== 'A') { el = el.parentNode; }
                if (!el || !el.getAttribute) { return; }
                if (!el.hasAttribute('download')) { return; }
                var href = el.getAttribute('href') || '';
                var name = el.getAttribute('download') || 'export.bin';
                if (href.indexOf('blob:') === 0 && blobs[href]) {
                  ev.preventDefault();
                  ev.stopPropagation();
                  sendBlob(blobs[href], name);
                } else if (href.indexOf('data:') === 0) {
                  var comma = href.indexOf(',');
                  if (comma > 0) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    bridge(name, href.slice(comma + 1));
                  }
                }
              }, true);
            })();
        """.trimIndent()
    }
}
