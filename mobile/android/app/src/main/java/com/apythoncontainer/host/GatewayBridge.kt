package com.apythoncontainer.host

import android.content.Context
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/**
 * Kotlin ⇄ Python 的唯一通道。
 *
 * 这个外壳不携带网关源码：APK 里只有 Python 解释器 + 一个薄运行时
 * （`wb_hub_env`）。Python 型网关由用户导入仓库 ZIP 后解压到沙盒里跑，
 * 由 CPython 托管、可热更新。
 *
 * 两个导入入口（手动选 ZIP / 自动下载）共用同一套 install，交互不变。
 */
object GatewayBridge {
    private const val MODULE = "wb_hub_env"
    private const val MARKER = "wb_proxy.py"
    private const val CACHE_ZIP = "imported-project.zip"

    /**
     * 自动导入默认拉取的「外部网关项目」仓库（Python 型）。
     *
     * 本仓库只有容器外壳，不含任何网关源码；`main` 分支的 ZIP 才是要装进沙盒
     * 的那份网关。换网关源只改这一行；不想联网就用首装界面的「手动更新」
     * 选一份本地 ZIP，两份入口走的是同一个 install 流程。
     */
    private const val REPO = "niyouqianma/workbuddy2api-hub"
    private const val BRANCH = "main"

    /**
     * 自动导入按顺序尝试的下载地址。
     *
     * 手机直连 github.com 下载 archive 在国内经常超时，所以首选 gh-proxy 镜像；
     * 镜像也会挂（限流、Cloudflare 502），于是再退到第二个镜像、最后直连。
     * 谁先下完算谁的——镜像与直连拿的是同一份 `main` 快照。
     */
    val PROJECT_ZIP_URLS: List<String> = listOf(
        "https://v4.gh-proxy.org/https://github.com/$REPO/archive/refs/heads/$BRANCH.zip",
        "https://gh-proxy.com/https://github.com/$REPO/archive/refs/heads/$BRANCH.zip",
        "https://github.com/$REPO/archive/refs/heads/$BRANCH.zip",
    )

    /**
     * 一次自动导入的下载结果：成功给文件，失败给「每个地址各自为什么失败」。
     */
    data class Download(val file: File?, val error: String)

    fun ensurePython(context: Context) {
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(context.applicationContext))
        }
    }

    /** 可写数据目录：accounts/ usage/ catalog/ logs/ 与 projects/ 都在这里。 */
    fun dataDir(context: Context): File = File(context.filesDir, "data").also { it.mkdirs() }

    fun projectsDir(context: Context): File = File(dataDir(context), "projects").also { it.mkdirs() }

    /** 当前生效的项目根；指针存在但目录被删（清过数据）时返回 null。
     *
     * 两种布局都认：旧版 `wb_proxy.py` 在项目根；新版（v2.9.x 起）在
     * `backend/wb_proxy.py`（面板在 `frontend/`）。
     */
    fun projectRoot(context: Context): File? {
        val path = Prefs.projectPath(context) ?: return null
        val dir = File(path)
        if (File(dir, MARKER).isFile) return dir
        if (File(dir, "backend/$MARKER").isFile) return dir
        return null
    }

    /**
     * 导入（或升级）网关项目：把选中的 ZIP 解压到 projects/<时间戳>/。
     *
     * 解压成功才切指针——中途失败时旧项目仍然可用，不会把用户卡在「两个都用不了」。
     * 返回体里带 version/root/files，界面直接展示。
     */
    fun installProject(context: Context, zip: File): JSONObject {
        val result = invoke("install", zip.absolutePath, projectsDir(context).absolutePath)
        if (result.optBoolean("ok")) {
            Prefs.setProjectPath(context, result.optString("root"))
            Prefs.setProjectVersion(context, result.optString("version"))
            Prefs.setProjectImportedAt(context, System.currentTimeMillis())
            // 刚装上的就是最新的：把探测基线清空，否则下次打开会把「刚装的这个
            // 版本」当成新版本再提醒一次。清空后下一次探测只重新记录、不弹窗。
            Prefs.forgetGatewayEtags(context)
        }
        return result
    }

    fun describeProject(context: Context): JSONObject {
        val root = projectRoot(context)
            ?: return JSONObject().put("ok", false).put("error", "还没有导入网关项目")
        return invoke("describe", root.absolutePath)
    }

    /**
     * 启动 / 停止已导入的 Python 网关，交给沙盒里的 CPython。上层
     * [GatewayService] 与界面完全不用知道差别。
     */
    fun start(context: Context, port: Int, lan: Boolean): JSONObject {
        val root = projectRoot(context) ?: return notInstalled()
        // 随包 Go 数据面网关（jniLibs/libwb_gateway.so）装在 nativeLibraryDir：
        // 只读、允许 exec 的位置。传给 Python 运行时定位二进制，缺了会退回 Python。
        val libraryDir = context.applicationInfo.nativeLibraryDir
        return invoke("start", root.absolutePath, dataDir(context).absolutePath, port, lan, libraryDir)
    }

    fun stop(context: Context): JSONObject {
        val root = projectRoot(context) ?: return notInstalled()
        return invoke("stop", root.absolutePath, dataDir(context).absolutePath)
    }

    fun status(context: Context): JSONObject {
        val root = projectRoot(context) ?: return notInstalled()
        return invoke("status", root.absolutePath, dataDir(context).absolutePath)
    }

    fun logTail(context: Context, lines: Int): String {
        val root = projectRoot(context) ?: return "还没有导入网关项目"
        return try {
            Python.getInstance().getModule(MODULE)
                .callAttr("log_tail", root.absolutePath, dataDir(context).absolutePath, lines)
                .toString()
        } catch (t: Throwable) {
            "日志不可用: ${t.message}"
        }
    }

    /**
     * 自动导入：直接从仓库下载最新 ZIP 到缓存，后续走和手动导入完全相同的
     * [installProject]。下载与解压都不在主线程。
     *
     * 每个地址单独计时：连接 15s、读 30s。手机在弱网下「连上了但一个字节都
     * 不来」很常见，没有超时就会一直卡在「正在下载 0%」，用户只能杀进程。
     *
     * @param onAttempt 开始尝试第 index 个地址（1 基）时回调，用于把「换镜像了」显示出来。
     * @param onProgress (百分比，-1 表示拿不到总长度；已下载字节；总字节或 -1)。
     */
    fun downloadProjectZip(
        context: Context,
        urls: List<String> = PROJECT_ZIP_URLS,
        onAttempt: (Int, Int) -> Unit = { _, _ -> },
        onProgress: (Int, Long, Long) -> Unit = { _, _, _ -> },
    ): Download {
        val target = File(context.cacheDir, CACHE_ZIP)
        val failures = ArrayList<String>()
        urls.forEachIndexed { index, url ->
            onAttempt(index + 1, urls.size)
            try {
                fetch(url, target, onProgress)
                if (isZip(target)) {
                    return Download(target, "")
                }
                failures.add("#${index + 1} 下载到的不是 ZIP")
            } catch (t: Throwable) {
                val reason = t.message?.takeIf { it.isNotBlank() } ?: t.javaClass.simpleName
                failures.add("#${index + 1} $reason")
            }
            // 失败留下的半截文件必须清掉：下一次尝试的进度会从 0 开始重算。
            target.delete()
        }
        return Download(null, failures.joinToString("；").ifBlank { "无法连接下载地址" })
    }

    private fun fetch(url: String, target: File, onProgress: (Int, Long, Long) -> Unit) {
        val connection = openFollowing(url)
        try {
            val total = connection.contentLengthLong
            var done = 0L
            var lastPct = Int.MIN_VALUE
            connection.inputStream.use { input ->
                target.outputStream().use { output ->
                    val buffer = ByteArray(1 shl 16)
                    while (true) {
                        val read = input.read(buffer)
                        if (read < 0) break
                        output.write(buffer, 0, read)
                        done += read
                        val pct = if (total > 0) ((done * 100) / total).toInt() else -1
                        // 每 1% 才回调一次：2.6MB 的包逐块回调会把主线程刷爆。
                        if (pct != lastPct) {
                            lastPct = pct
                            onProgress(pct, done, total)
                        }
                    }
                }
            }
            if (done <= 0L) throw IOException("下载内容为空")
            onProgress(100, done, if (total > 0) total else done)
        } finally {
            connection.disconnect()
        }
    }

    /**
     * 手动跟随重定向。
     *
     * 不用 `instanceFollowRedirects`：它只在同协议间跟随，而 gh-proxy 会把
     * 请求最终 302 到预签名的对象存储地址，个别节点还会 http/https 混跳。
     *
     * @param method 请求方法。探测更新时用 HEAD（只要响应头，不下载正文）。
     */
    private fun openFollowing(rawUrl: String, method: String = "GET"): HttpURLConnection {
        var current = rawUrl
        var hops = 0
        while (true) {
            val connection = URL(current).openConnection() as HttpURLConnection
            connection.requestMethod = method
            connection.connectTimeout = 15_000
            connection.readTimeout = 30_000
            connection.instanceFollowRedirects = false
            connection.setRequestProperty("User-Agent", "APythonContainer-Android")
            connection.setRequestProperty("Accept", "application/zip,application/octet-stream,*/*")
            val code = connection.responseCode
            if (code in 300..399) {
                val location = connection.getHeaderField("Location")
                connection.disconnect()
                if (location.isNullOrBlank()) throw IOException("重定向缺少 Location（HTTP $code）")
                if (hops++ >= 5) throw IOException("重定向次数过多（HTTP $code）")
                current = if (location.startsWith("http")) {
                    location
                } else {
                    URL(URL(current), location).toString()
                }
                continue
            }
            if (code != HttpURLConnection.HTTP_OK) {
                connection.disconnect()
                throw IOException("HTTP $code")
            }
            return connection
        }
    }

    /**
     * 一次「上游有没有更新」的探测结果。
     *
     * @param changed 上游内容与上次记录不同（= 有新版本）；首次探测恒为 false
     * @param url 本次真正生效的地址（空串表示三个地址全失败）
     * @param etag 本次拿到的 ETag（空串表示没拿到）
     * @param error 全部失败时各地址的原因，仅用于诊断
     */
    data class Probe(
        val changed: Boolean,
        val url: String,
        val etag: String,
        val error: String,
    )

    /**
     * 探测上游有没有新版本：对下载地址发 HEAD，比对 ETag。
     *
     * 只发 HEAD、不下载正文，一次探测的流量在几百字节量级。地址列表与
     * [PROJECT_ZIP_URLS] 完全一致——能下载的地方才谈得上检测，镜像全挂时这里
     * 也会一起失败，不会出现「提示有更新但下不动」。
     *
     * ETag 按地址分开记（见 [Prefs.gatewayEtag]）：同一份代码在镜像与直连上算出
     * 的值并不相同，混着比会一直误报。
     */
    fun probeLatest(context: Context, urls: List<String> = PROJECT_ZIP_URLS): Probe {
        val failures = ArrayList<String>()
        for ((index, url) in urls.withIndex()) {
            val etag = try {
                fetchEtag(url)
            } catch (t: Throwable) {
                failures.add("#${index + 1} ${t.message ?: t.javaClass.simpleName}")
                null
            }
            if (etag.isNullOrBlank()) {
                if (failures.size <= index) failures.add("#${index + 1} 响应里没有 ETag")
                continue
            }
            val known = Prefs.gatewayEtag(context, url)
            // 第一次见这个地址：只记录基线，不提示——没有基线时「变了」无从谈起。
            if (known == null) {
                Prefs.setGatewayEtag(context, url, etag)
                return Probe(false, url, etag, "")
            }
            return Probe(known != etag, url, etag, "")
        }
        return Probe(false, "", "", failures.joinToString("；"))
    }

    /** 记下「已经提示过这个版本」，避免每次打开都弹同一个窗口。 */
    fun rememberProbe(context: Context, probe: Probe) {
        if (probe.url.isNotBlank() && probe.etag.isNotBlank()) {
            Prefs.setGatewayEtag(context, probe.url, probe.etag)
        }
    }

    private fun fetchEtag(rawUrl: String): String? {
        val connection = openFollowing(rawUrl, method = "HEAD")
        return try {
            connection.getHeaderField("ETag")
        } finally {
            connection.disconnect()
        }
    }

    /** 只看文件头两字节：镜像的「错误页」也可能返回 200。 */
    private fun isZip(file: File): Boolean {
        if (file.length() < 1024) return false
        return try {
            file.inputStream().use { input ->
                val head = ByteArray(2)
                input.read(head) == 2 && head[0] == 'P'.code.toByte() && head[1] == 'K'.code.toByte()
            }
        } catch (t: Throwable) {
            false
        }
    }

    /** 导入前先把 SAF 的输入流落到缓存：Python 侧只认文件路径。 */
    fun stageZip(context: Context, open: () -> java.io.InputStream?): File? = try {
        val target = File(context.cacheDir, CACHE_ZIP)
        open()?.use { input -> target.outputStream().use { output -> input.copyTo(output, 1 shl 16) } }
        if (target.length() > 0) target else null
    } catch (t: Throwable) {
        null
    }

    private fun notInstalled(): JSONObject = JSONObject()
        .put("ok", false)
        .put("running", false)
        .put("error", "还没有导入网关项目")

    private fun invoke(name: String, vararg args: Any): JSONObject = try {
        val raw = Python.getInstance().getModule(MODULE).callAttr(name, *args).toString()
        JSONObject(if (raw.isBlank()) "{}" else raw)
    } catch (t: Throwable) {
        JSONObject()
            .put("ok", false)
            .put("running", false)
            .put("error", t.message ?: t.javaClass.simpleName)
    }
}
