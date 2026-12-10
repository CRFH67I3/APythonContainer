import UIKit
import WebKit

/// 主界面 = 与电脑版同一张面板（WKWebView 加载 127.0.0.1）。
///
/// 平台适配点：iOS 没有「常驻后台服务」这回事，后台进程会被挂起、套接字失效。
/// 所以这里的模型是「前台运行 + 优雅让位」：
///   * 进入后台后给 20 秒宽限期，让在途请求收尾，然后主动关闭监听；
///   * 回到前台立即恢复监听（Python 侧的账号池/调度线程只初始化一次，恢复很快）。
/// 这也是为什么面板里可能看到一次断连——这是 iOS 的硬约束，不是网关的问题。
final class RootViewController: UIViewController {

    private let paths = CorePaths.resolve()
    /// 面板的导出钩子要挂在 configuration 上，所以 webView 不能再用默认配置直接 init。
    private lazy var webView: WKWebView = {
        let controller = WKUserContentController()
        // 面板「导出」常是 JS 造 Blob 再 a.click()，不经过任何下载委托，
        // 只能靠这段钩子把内容接回原生（见 PanelFiles）。
        controller.addUserScript(WKUserScript(source: PanelFiles.hookJS,
                                              injectionTime: .atDocumentEnd,
                                              forMainFrameOnly: true))
        controller.add(WeakScriptMessageHandler(self), name: PanelFiles.handlerName)
        let config = WKWebViewConfiguration()
        config.userContentController = controller
        return WKWebView(frame: .zero, configuration: config)
    }()
    private let statusDot = UIView()
    private let statusLabel = UILabel()
    private let spinner = UIActivityIndicatorView(style: .medium)

    private var loadedURL: String?
    private var healthTimer: Timer?
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid
    private var pauseWorkItem: DispatchWorkItem?
    private var bootstrapped = false

    /// App 是否在前台。后台计时器/后台任务到期回调都会调 `pauseGateway`，
    /// 但用户可能刚好在这时切回来——没有这个标记就会出现「已经回前台了，
    /// 延迟的 stop 却把监听关掉」：面板转圈、网关地址打不开，看起来像崩了。
    private var isForeground = true
    /// 连续健康检查失败次数：网关真的躺了才重启，偶发一次超时不要动。
    private var healthFailures = 0

    /// 最近一次拿到的网关状态。实时活动与设置页的「状态」都读这几个值。
    private var lastAccounts = 0
    private var lastUsable = 0
    private var lastRunning = false
    private var lastNote = "正在启动"

    /// 打开 App 时的更新检测只做一次（冷启动一次），避免反复联网。
    private var launchUpdateChecked = false

    /// 面板 `<input type="file">` 弹选择器时挂起的回调；选完/取消都要还回去，
    /// 否则页面会一直停在「等待选择文件」。
    private var pendingOpenPanel: (([URL]?) -> Void)?

    /// 系统下载（面板走 http 导出）落盘的目标，下载完成后再交给「存储到文件」。
    private var lastDownloadTarget: URL?

    /// 面板与 API 地址统一由 GatewayProfile 给出：面板 `/`、探活 `/health`
    /// （本机与远程同路径）。
    private var baseURL: String { GatewayProfile.panelBase }
    private var apiBase: String { GatewayProfile.apiBase }
    private var systemDark: Bool { traitCollection.userInterfaceStyle == .dark }

    override func viewDidLoad() {
        super.viewDidLoad()
        buildUI()
        observeLifecycle()
        wireBackgroundKeepAlive()
        startGateway()
        startPolling()
        // 「打开 App 时检查网关更新」开关打开时，冷启动探一次上游。
        maybeCheckGatewayUpdate()
    }

    // MARK: - 打开 App 时检测网关更新

    /// 只探测、不下载：命中变化才弹确认框，用户点「立即更新」才走既有的
    /// 下载/解压/换指针流程。没有更新或探测失败都**静默**——镜像偶尔抽风
    /// 不该在每次启动时糊用户一脸错误。
    private func maybeCheckGatewayUpdate() {
        guard !launchUpdateChecked else { return }
        launchUpdateChecked = true
        guard Settings.updateCheckOnLaunch else { return }
        // 远程接入时网关在别的设备上，本机没有可比对的已装版本。
        guard !GatewayProfile.remote else { return }
        guard ProjectBridge.currentRoot != nil else { return }
        Task { [weak self] in
            let probe = await ProjectBridge.probeLatest()
            guard probe.changed else { return }
            await MainActor.run { self?.showUpdateAvailable(probe) }
        }
    }

    private func showUpdateAvailable(_ probe: ProjectBridge.Probe) {
        // 先记下「提示过这一版」：点稍后也不会在下次启动时再被问一遍，
        // 上游再变（ETag 变了）才会重新提示。
        ProjectBridge.remember(probe)
        let current = Settings.projectVersion.isEmpty ? "未知版本" : Settings.projectVersion
        let alert = UIAlertController(
            title: "发现网关新版本",
            message: "上游网关有新版本可用。\n\n当前已安装：\(current)\n\n是否现在更新？更新只会替换网关代码，账号与配置数据不受影响。",
            preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "立即更新", style: .default) { [weak self] _ in
            self?.autoImportProject(update: true)
        })
        alert.addAction(UIAlertAction(title: "稍后", style: .cancel))
        presentPanelDialog(alert)
    }

    /// 系统深浅变化：外壳由 UIKit 自动换色，页面里的面板也要补一次。
    /// WKWebView 的 prefers-color-scheme 不总跟系统走，所以把系统值用
    /// `wb:system-theme` 事件直接派给面板（dashboard.html 监听这个事件）。
    override func traitCollectionDidChange(_ previousTraitCollection: UITraitCollection?) {
        super.traitCollectionDidChange(previousTraitCollection)
        guard traitCollection.userInterfaceStyle != previousTraitCollection?.userInterfaceStyle else {
            return
        }
        webView.evaluateJavaScript(
            "window.dispatchEvent(new CustomEvent('wb:system-theme',{detail:{dark:\(systemDark)}}))",
            completionHandler: nil)
    }

    /// 持续后台任务的状态变化：任务起来了就取消「20 秒后自断监听」的保底逻辑，
    /// 任务到期则立刻停监听（避免内核已经回收套接字、面板还在等半死连接）。
    private func wireBackgroundKeepAlive() {
        BackgroundKeepAlive.shared.onChange = { [weak self] in
            guard let self else { return }
            if BackgroundKeepAlive.shared.isRunning {
                self.pauseWorkItem?.cancel()
                self.pauseWorkItem = nil
                self.endBackgroundTask()
                self.lastNote = "后台保持中"
                self.syncLiveActivity(force: true)
            }
        }
        BackgroundKeepAlive.shared.onExpire = { [weak self] in
            guard let self else { return }
            self.pauseGateway()
            self.endBackgroundTask()
        }
        // 上一次进程被杀后，锁屏上的实时活动可能还挂着，启动时先清掉再按需重建。
        LiveActivityController.shared.resetStale()
    }

    deinit {
        healthTimer?.invalidate()
        NotificationCenter.default.removeObserver(self)
    }

    // MARK: - UI

    private func buildUI() {
        view.backgroundColor = .systemBackground
        webView.translatesAutoresizingMaskIntoConstraints = false
        webView.allowsBackForwardNavigationGestures = true
        // 面板用 alert/confirm 做提示与二次确认（关闭网关、删账号、清日志），
        // 没有 uiDelegate 时 WKWebView 会静默丢弃，confirm 直接返回 false。
        webView.uiDelegate = self
        webView.navigationDelegate = self

        let header = UIView()
        header.translatesAutoresizingMaskIntoConstraints = false
        header.backgroundColor = .systemBackground

        statusDot.translatesAutoresizingMaskIntoConstraints = false
        statusDot.layer.cornerRadius = 5
        statusDot.backgroundColor = .systemGray3

        statusLabel.translatesAutoresizingMaskIntoConstraints = false
        statusLabel.font = .systemFont(ofSize: 12)
        statusLabel.textColor = .secondaryLabel
        statusLabel.text = "正在启动网关…"

        spinner.translatesAutoresizingMaskIntoConstraints = false
        spinner.hidesWhenStopped = true

        let menuButton = UIButton(type: .system)
        menuButton.translatesAutoresizingMaskIntoConstraints = false
        menuButton.setImage(UIImage(systemName: "ellipsis.circle"), for: .normal)
        menuButton.addTarget(self, action: #selector(showMenu), for: .touchUpInside)

        let reloadButton = UIButton(type: .system)
        reloadButton.translatesAutoresizingMaskIntoConstraints = false
        reloadButton.setImage(UIImage(systemName: "arrow.clockwise"), for: .normal)
        reloadButton.addTarget(self, action: #selector(reloadDashboard), for: .touchUpInside)

        [statusDot, statusLabel, spinner, menuButton, reloadButton].forEach(header.addSubview)
        [header, webView].forEach(view.addSubview)

        NSLayoutConstraint.activate([
            header.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            header.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            header.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            header.heightAnchor.constraint(equalToConstant: 44),

            statusDot.leadingAnchor.constraint(equalTo: header.leadingAnchor, constant: 16),
            statusDot.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            statusDot.widthAnchor.constraint(equalToConstant: 10),
            statusDot.heightAnchor.constraint(equalToConstant: 10),

            statusLabel.leadingAnchor.constraint(equalTo: statusDot.trailingAnchor, constant: 8),
            statusLabel.centerYAnchor.constraint(equalTo: header.centerYAnchor),

            spinner.leadingAnchor.constraint(equalTo: statusLabel.trailingAnchor, constant: 6),
            spinner.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            spinner.widthAnchor.constraint(equalToConstant: 16),
            spinner.heightAnchor.constraint(equalToConstant: 16),

            reloadButton.trailingAnchor.constraint(equalTo: menuButton.leadingAnchor, constant: -4),
            reloadButton.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            reloadButton.widthAnchor.constraint(equalToConstant: 40),
            reloadButton.heightAnchor.constraint(equalToConstant: 40),

            menuButton.trailingAnchor.constraint(equalTo: header.trailingAnchor, constant: -8),
            menuButton.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            menuButton.widthAnchor.constraint(equalToConstant: 40),
            menuButton.heightAnchor.constraint(equalToConstant: 40),

            webView.topAnchor.constraint(equalTo: header.bottomAnchor),
            webView.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            webView.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])

        statusLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    }

    // MARK: - 生命周期

    private func observeLifecycle() {
        NotificationCenter.default.addObserver(
            self, selector: #selector(willResignActive),
            name: UIApplication.willResignActiveNotification, object: nil)
        NotificationCenter.default.addObserver(
            self, selector: #selector(didEnterBackground),
            name: UIApplication.didEnterBackgroundNotification, object: nil)
        NotificationCenter.default.addObserver(
            self, selector: #selector(didBecomeActive),
            name: UIApplication.didBecomeActiveNotification, object: nil)
    }

    /// 持续后台任务的请求必须在 App 仍算「前台」时提交，`willResignActive` 是最后一个
    /// 这样的时机（用户刚按 Home / 锁屏，进程还没被挂起）；放到 `didEnterBackground`
    /// 提交会被系统直接拒绝。
    @objc private func willResignActive() {
        BackgroundKeepAlive.shared.submit()
    }

    @objc private func didEnterBackground() {
        isForeground = false
        healthFailures = 0
        Diagnostics.shared.note("didEnterBackground keepAlive=\(BackgroundKeepAlive.shared.isRunning)")
        spinner.stopAnimating()
        // 持续后台任务已经在跑：后台时间由它接管，不能再按 20 秒的老规矩断监听。
        if BackgroundKeepAlive.shared.isRunning { return }
        backgroundTask = UIApplication.shared.beginBackgroundTask { [weak self] in
            // 宽限期被系统提前切断：立刻停下监听，避免半死连接。
            self?.pauseGateway()
            self?.endBackgroundTask()
        }
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            // 任务可能在这 20 秒里才被系统拉起，起来了就交给它，别自断。
            if BackgroundKeepAlive.shared.isRunning {
                self.endBackgroundTask()
                return
            }
            self.pauseGateway()
            self.endBackgroundTask()
        }
        pauseWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 20, execute: work)
    }

    @objc private func didBecomeActive() {
        isForeground = true
        Diagnostics.shared.note("didBecomeActive running=\(lastRunning)")
        pauseWorkItem?.cancel()
        pauseWorkItem = nil
        endBackgroundTask()
        // 前台本来就有前台时间，把后台任务还给系统，锁屏上那张进度卡也随之撤掉。
        BackgroundKeepAlive.shared.stop()
        guard bootstrapped else { return }
        // 网关还活着就只探一次健康，不要整页重载面板。
        // 之前是无条件 `reloadDashboard()`：每次从授权页/别的 App 切回来都重排一次
        // 1.2MB 的面板，WebKit 侧内存瞬时抬高，iPad 上后台再挂着几个大 App 就容易被系统收走。
        if lastRunning {
            refreshHealth()
            return
        }
        resumeGateway()
    }

    /// 从后台回来、或网关确认躺了时恢复监听（`start` 本身是幂等的）。
    private func resumeGateway() {
        if GatewayProfile.remote {
            // 远程网关不会因为我们切到后台就停，回来探一次即可，别去调 PyBridge。
            refreshHealth()
            return
        }
        spinner.startAnimating()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            let state = PyBridge.shared.call("start", self.payload())
            DispatchQueue.main.async {
                // 之前那张页面已经连不上了，清掉缓存地址让 apply 重新加载一次面板。
                self.loadedURL = nil
                self.apply(state)
            }
        }
    }

    private func endBackgroundTask() {
        guard backgroundTask != .invalid else { return }
        UIApplication.shared.endBackgroundTask(backgroundTask)
        backgroundTask = .invalid
    }

    private func pauseGateway() {
        // 远程网关不在本机，没有监听可停；后台时保持现状，回来重新探活即可。
        guard !GatewayProfile.remote else { return }
        // 已经回到前台就别再停了：后台计时器/后台任务到期通知可能晚到一步。
        guard bootstrapped, !isForeground else { return }
        lastRunning = false
        lastNote = "已暂停，回到前台自动恢复"
        Diagnostics.shared.note("pauseGateway")
        syncLiveActivity(force: true)
        let payload = self.payload()
        DispatchQueue.global(qos: .utility).async {
            _ = PyBridge.shared.call("stop", payload)
        }
    }

    /// 把最新状态推给自己的实时活动（锁屏卡片 / 灵动岛）。开关关着时这里会撤下卡片。
    private func syncLiveActivity(force: Bool = false) {
        LiveActivityController.shared.sync(
            port: Settings.port,
            accounts: lastAccounts,
            usable: lastUsable,
            requests: 0,
            running: lastRunning,
            note: lastNote,
            force: force
        )
    }

    // MARK: - 网关

    private func payload(port: Int? = nil, lan: Bool? = nil) -> [String: Any] {
        // core 必须是**导入的项目目录**：wb_mobile_runtime 会把它当作网关核心，
        // 从里面找 wb_proxy.py / dashboard.html。没有导入过时退回包内桥接层目录，
        // 此时 start() 会明确报「没有导入网关项目」，界面上据此显示引导。
        ["core": ProjectBridge.currentRoot ?? paths.bundleCore,
         "data": paths.data,
         "port": port ?? Settings.port,
         "lan": lan ?? Settings.lan]
    }

    private func startGateway() {
        spinner.startAnimating()
        Diagnostics.shared.note("startGateway remote=\(GatewayProfile.remote)")
        // 远程接入没有本地进程，连 CPython bootstrap 都不必做：网关跑在别处，
        // 健康轮询会直接驱动面板加载。bootstrapped 置位是为了回前台时走探活。
        if GatewayProfile.remote {
            bootstrapped = true
            refreshHealth()
            return
        }
        // 与 Android 一致：没导入过项目就不启动，直接引导去导入而不是报 import 错误。
        if ProjectBridge.currentRoot == nil {
            spinner.stopAnimating()
            statusLabel.text = "尚未导入网关项目"
            statusDot.backgroundColor = .systemOrange
            promptImport()
            return
        }
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            do {
                // 导入过项目就用用户那份（项目目录排在 PYTHONPATH 最前），
                // 没导入过只挂包内桥接层——此时 start() 会因为找不到 wb_proxy
                // 明确报错，界面上引导用户去导入，而不是假装在跑。
                try PyBridge.shared.bootstrap(
                    corePaths: ProjectBridge.searchPaths(bundleCore: self.paths.bundleCore))
                self.bootstrapped = true
            } catch {
                Diagnostics.shared.note("bootstrap failed: \(error.localizedDescription)")
                DispatchQueue.main.async {
                    self.spinner.stopAnimating()
                    self.statusLabel.text = "初始化失败：\(error.localizedDescription)"
                    self.statusDot.backgroundColor = .systemRed
                }
                return
            }
            let state = PyBridge.shared.call("start", self.payload(port: Settings.effectivePort()))
            DispatchQueue.main.async { self.apply(state) }
        }
    }

    private func restartGateway(port: Int, lan: Bool) {
        if GatewayProfile.remote {
            // 远程模式下改端口只影响「本机托管」那一侧；这里只需按当前地址重探一次。
            loadedURL = nil
            refreshHealth()
            return
        }
        // 端口顺延在这里统一做：按解析后的端口起。
        let effective = Settings.effectivePort(from: port)
        spinner.startAnimating()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            _ = PyBridge.shared.call("stop", self.payload(port: effective, lan: lan))
            let state = PyBridge.shared.call("start", self.payload(port: effective, lan: lan))
            DispatchQueue.main.async {
                self.loadedURL = nil
                self.apply(state)
                self.reloadDashboard()
            }
        }
    }

    private func apply(_ state: [String: Any]) {
        spinner.stopAnimating()
        if let error = state["error"] as? String, !error.isEmpty,
           state["running"] as? Bool != true {
            statusDot.backgroundColor = .systemRed
            statusLabel.text = "启动失败：\(error)"
            lastRunning = false
            lastNote = "启动失败"
            syncLiveActivity(force: true)
            return
        }
        guard state["running"] as? Bool == true else {
            statusDot.backgroundColor = .systemGray3
            statusLabel.text = "网关已停止"
            lastRunning = false
            lastNote = "网关已停止"
            syncLiveActivity(force: true)
            return
        }
        statusDot.backgroundColor = .systemGreen
        let port = state["port"] as? Int ?? Settings.port
        let accounts = state["accounts"] as? Int ?? 0
        let usable = state["usable"] as? Int ?? 0
        statusLabel.text = "运行中 · 127.0.0.1:\(port) · 账号 \(usable)/\(accounts)"
        lastAccounts = accounts
        lastUsable = usable
        lastRunning = true
        lastNote = "网关运行中"
        syncLiveActivity(force: true)
        loadDashboardIfNeeded()
    }

    // MARK: - 健康检查

    private func startPolling() {
        healthTimer?.invalidate()
        healthTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
            self?.refreshHealth()
        }
        refreshHealth()
    }

    private func refreshHealth() {
        // 探活地址也可能是远程设备，路径固定是 /health。
        guard let url = URL(string: GatewayProfile.healthURL) else { return }
        var request = URLRequest(url: url)
        request.timeoutInterval = 2
        URLSession.shared.dataTask(with: request) { [weak self] data, response, _ in
            guard let self else { return }
            var parsed: [String: Any]?
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if let data, code == 200,
               let object = try? JSONSerialization.jsonObject(with: data) {
                parsed = object as? [String: Any]
            }
            DispatchQueue.main.async { self.applyHealth(parsed) }
        }.resume()
    }

    private func applyHealth(_ json: [String: Any]?) {
        guard let json else {
            healthFailures += 1
            if statusLabel.text?.hasPrefix("运行中") == true {
                statusDot.backgroundColor = .systemOrange
                statusLabel.text = "正在恢复网关…"
                lastNote = "正在恢复网关"
                syncLiveActivity()
            }
            // 连续三次都连不上，说明监听真的没了（不是偶发超时）：自己拉起来，
            // 别让用户对着「正在恢复网关…」干等到切后台。
            // 远程网关没有本地进程可拉起，重试只会白跑一次 PyBridge。
            if healthFailures == 3, isForeground, bootstrapped, lastRunning,
               !GatewayProfile.remote {
                Diagnostics.shared.note("health failed 3x, restarting gateway")
                lastRunning = false
                resumeGateway()
            }
            return
        }
        healthFailures = 0
        statusDot.backgroundColor = .systemGreen
        // /health 返回 accounts（账号总数）与 accounts_ready（可用数）。
        let (accounts, usable) = GatewayProfile.normaliseHealth(json)
        let endpoint = GatewayProfile.remote ? GatewayProfile.base : "127.0.0.1:\(Settings.port)"
        statusLabel.text = "运行中 · \(endpoint) · 账号 \(usable)/\(accounts)"
        lastAccounts = accounts
        lastUsable = usable
        lastRunning = true
        lastNote = BackgroundKeepAlive.shared.isRunning ? "后台保持中" : "网关运行中"
        syncLiveActivity()
        loadDashboardIfNeeded()
    }

    private func loadDashboardIfNeeded() {
        let target = baseURL
        guard loadedURL != target, let url = URL(string: target) else { return }
        loadedURL = target
        webView.load(URLRequest(url: url))
    }

    @objc private func reloadDashboard() {
        loadedURL = baseURL
        if let url = URL(string: baseURL) {
            webView.load(URLRequest(url: url))
        }
    }

    // MARK: - 菜单

    @objc private func showMenu() {
        let sheet = UIAlertController(title: nil, message: nil, preferredStyle: .actionSheet)
        // 导入/更新：与 Android 的两个入口同语义。iOS 从这一版起也不再随包带网关，
        // 必须先导入一份 ZIP 才能启动——所以这两项放在最前面。
        sheet.addAction(UIAlertAction(title: "手动更新（选择压缩包）", style: .default) { [weak self] _ in
            self?.pickProjectZip()
        })
        sheet.addAction(UIAlertAction(title: "自动更新", style: .default) { [weak self] _ in
            self?.autoImportProject(update: ProjectBridge.currentRoot != nil)
        })
        // 打开 App 时检测网关更新：默认关，这里做开关（iOS 没有独立的设置页）。
        let checkTitle = Settings.updateCheckOnLaunch
            ? "关闭「打开时检查更新」"
            : "开启「打开时检查更新」"
        sheet.addAction(UIAlertAction(title: checkTitle, style: .default) { [weak self] _ in
            guard let self else { return }
            Settings.updateCheckOnLaunch.toggle()
            self.toast(Settings.updateCheckOnLaunch
                       ? "已开启：下次打开 App 会检查网关有没有更新"
                       : "已关闭：不再自动检查网关更新")
        })
        sheet.addAction(UIAlertAction(title: "在浏览器中打开", style: .default) { [weak self] _ in
            guard self != nil else { return }
            // 与 Android 一致：本机是 127.0.0.1:<实际端口>，远程接入时指向那台设备。
            // 不带 ?sysdark=：浏览器自己有 prefers-color-scheme。
            if let url = URL(string: GatewayProfile.panelBase) {
                UIApplication.shared.open(url)
            }
        })
        sheet.addAction(UIAlertAction(title: "后台保持…", style: .default) { [weak self] _ in
            self?.showBackgroundSettings()
        })
        sheet.addAction(UIAlertAction(title: "复制 API 地址", style: .default) { [weak self] _ in
            guard let self else { return }
            let text: String
            if GatewayProfile.remote {
                // 远程网关的 /v1 在另一台设备上，复制本机回环没有意义。
                text = GatewayProfile.apiBase
            } else {
                let lan = Settings.lan ? (NetworkAddress.localIPv4() ?? "127.0.0.1") : "127.0.0.1"
                text = "http://\(lan):\(Settings.port)/v1"
            }
            UIPasteboard.general.string = text
            self.toast("已复制：\(text)")
        })
        sheet.addAction(UIAlertAction(title: "修改端口", style: .default) { [weak self] _ in
            self?.askPort()
        })
        sheet.addAction(UIAlertAction(title: "远程网关接入…", style: .default) { [weak self] _ in
            self?.showRemoteSettings()
        })
        let lanTitle = Settings.lan ? "关闭局域网访问" : "开启局域网访问"
        sheet.addAction(UIAlertAction(title: lanTitle, style: .default) { [weak self] _ in
            guard let self else { return }
            Settings.lan.toggle()
            self.restartGateway(port: Settings.port, lan: Settings.lan)
            self.toast(Settings.lan ? "已开启局域网访问（会自动生成 API Key）" : "已关闭局域网访问")
        })
        let hopTitle = Settings.portHop ? "关闭端口自动顺延" : "开启端口自动顺延（被占时 +1）"
        sheet.addAction(UIAlertAction(title: hopTitle, style: .default) { [weak self] _ in
            guard let self else { return }
            Settings.portHop.toggle()
            self.restartGateway(port: Settings.port, lan: Settings.lan)
            self.toast(Settings.portHop
                       ? "已开启端口顺延：预设端口被占时会自动 +1 找空闲"
                       : "已关闭端口顺延")
        })
        sheet.addAction(UIAlertAction(title: "查看启动日志", style: .default) { [weak self] _ in
            self?.showLog()
        })
        sheet.addAction(UIAlertAction(title: "诊断信息", style: .default) { [weak self] _ in
            self?.showDiagnostics()
        })
        sheet.addAction(UIAlertAction(title: "关于", style: .default) { [weak self] _ in
            self?.showAbout()
        })
        sheet.addAction(UIAlertAction(title: "取消", style: .cancel, handler: nil))
        if let popover = sheet.popoverPresentationController {
            popover.sourceView = view
            popover.sourceRect = CGRect(x: view.bounds.midX, y: 60, width: 1, height: 1)
        }
        present(sheet, animated: true)
    }

    // MARK: - 项目导入 / 更新

    /// 首次启动（或导入失败后）的引导：两个入口，与 Android 首装覆盖层一致。
    private func promptImport() {
        // 同一时刻只挂一个引导，避免轮询反复弹。
        if presentedViewController is UIAlertController { return }
        let alert = UIAlertController(
            title: "尚未导入网关项目",
            message: "这个 App 只是运行环境，本身不带网关。\n\n「自动更新」会联网下载仓库最新代码并装上；也可以先到 GitHub 仓库点 Code → Download ZIP，再用「手动更新」选中它。",
            preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "手动更新", style: .default) { [weak self] _ in
            self?.pickProjectZip()
        })
        alert.addAction(UIAlertAction(title: "自动更新", style: .default) { [weak self] _ in
            self?.autoImportProject(update: false)
        })
        alert.addAction(UIAlertAction(title: "稍后", style: .cancel))
        present(alert, animated: true)
    }

    /// 手动导入：用系统文件选择器挑一个 ZIP。
    ///
    /// 不用 UTType.zip 限定：不同来源报的 MIME 不统一，限定后一部分文件会直接变灰
    /// 选不中。选中后由 Python 侧校验，不是 ZIP 会明确报错，比「选不中」好排查。
    private func pickProjectZip() {
        let picker = UIDocumentPickerViewController(
            forOpeningContentTypes: [.item], asCopy: true)
        picker.delegate = self
        picker.allowsMultipleSelection = false
        present(picker, animated: true)
    }

    /// 自动更新：联网下载仓库 main 快照再导入。
    private func autoImportProject(update: Bool) {
        let title = update ? "自动更新" : "自动导入"
        let alert = UIAlertController(
            title: title,
            message: "将从仓库 main 分支下载最新网关项目，首选加速镜像，失败自动换下一个地址。",
            preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "取消", style: .cancel))
        alert.addAction(UIAlertAction(title: "开始", style: .default) { [weak self] _ in
            self?.startAutoImport()
        })
        present(alert, animated: true)
    }

    private func startAutoImport() {
        statusLabel.text = "正在下载网关项目…"
        spinner.startAnimating()
        Task {
            do {
                let zip = try await ProjectBridge.downloadLatest()
                await MainActor.run {
                    self.applyImportedZip(zip, update: ProjectBridge.currentRoot != nil)
                }
            } catch {
                await MainActor.run {
                    self.spinner.stopAnimating()
                    self.statusLabel.text = "下载失败"
                    self.presentError(error.localizedDescription)
                }
            }
        }
    }

    /// 导入完成后统一切指针、提示重开、重启网关。
    ///
    /// 解压在后台线程做：`ProjectBridge.install` 里要先 bootstrap 解释器（首次安装
    /// 时尤其耗时），再解一个十几 MB 的 ZIP。这两步都放在主线程会把界面卡住，
    /// 用户看到的是「点了一直不动」。
    func applyImportedZip(_ zip: URL, update: Bool) {
        spinner.startAnimating()
        statusLabel.text = "正在安装…"
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            do {
                let info = try ProjectBridge.install(zipURL: zip)
                let version = info["version"] as? String ?? "未知"
                DispatchQueue.main.async {
                    self.statusLabel.text = "已导入 \(version)"
                    self.spinner.stopAnimating()
                    let alert = UIAlertController(
                        title: update ? "更新完成" : "导入完成",
                        message: "已安装网关 \(version)。\n\n新代码需要重开 App 才会生效——关闭本 App 后重新打开即可。",
                        preferredStyle: .alert)
                    alert.addAction(UIAlertAction(title: "去重启", style: .default) { _ in
                        exit(0)
                    })
                    alert.addAction(UIAlertAction(title: "稍后", style: .cancel))
                    self.present(alert, animated: true)
                }
            } catch {
                DispatchQueue.main.async {
                    self.spinner.stopAnimating()
                    self.statusLabel.text = "导入失败"
                    self.presentError(error.localizedDescription)
                }
            }
        }
    }

    private func presentError(_ message: String) {
        let alert = UIAlertController(title: "出错了", message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "好", style: .default))
        present(alert, animated: true)
    }

    /// 用系统的「存储到文件」把导出内容交给用户挑位置。
    ///
    /// 不设 delegate：这里只是「导出」，设了会和「选择网关 ZIP」共用同一个
    /// 回调，把导出的文件当成项目包去解压。
    private func presentExport(_ urls: [URL]) {
        guard !urls.isEmpty else { return }
        let picker = UIDocumentPickerViewController(forExporting: urls, asCopy: true)
        present(picker, animated: true)
    }

    /// 后台保持设置页：持续后台处理 + 锁屏/灵动岛实时活动三个开关。
    private func showBackgroundSettings() {
        let controller = BackgroundSettingsViewController()
        controller.onChange = { [weak self] in
            self?.syncLiveActivity(force: true)
        }
        let nav = UINavigationController(rootViewController: controller)
        nav.modalPresentationStyle = .formSheet
        present(nav, animated: true)
    }

    private func askPort() {
        let alert = UIAlertController(title: "监听端口", message: "客户端里填这个端口。修改后会重启网关。",
                                      preferredStyle: .alert)
        alert.addTextField { field in
            field.keyboardType = .numberPad
            field.text = String(Settings.port)
        }
        alert.addAction(UIAlertAction(title: "取消", style: .cancel, handler: nil))
        alert.addAction(UIAlertAction(title: "保存", style: .default) { [weak self, weak alert] _ in
            guard let self else { return }
            let text = alert?.textFields?.first?.text ?? ""
            guard let port = Int(text), (1024...65535).contains(port) else {
                self.toast("端口需在 1024–65535 之间")
                return
            }
            Settings.port = port
            self.restartGateway(port: port, lan: Settings.lan)
        })
        present(alert, animated: true)
    }

    /// 远程接入设置：一个地址输入框 + 连接动作 + 切回本机。
    ///
    /// Python 网关在本机由内嵌 CPython 托管；远程接入是可选的连接方式，
    /// 用于连电脑/服务器上已运行的实例。
    private func showRemoteSettings() {
        let alert = UIAlertController(
            title: "远程网关接入",
            message: "网关默认在本机运行。需要连电脑、服务器或同一网络上已运行的实例时，在这里填它的地址。\n\n留空时按默认端口 8788 连接。",
            preferredStyle: .alert)
        alert.addTextField { field in
            field.placeholder = "127.0.0.1:8788"
            field.text = Settings.remoteBase
            field.keyboardType = .URL
            field.autocapitalizationType = .none
            field.autocorrectionType = .no
        }
        alert.addAction(UIAlertAction(title: "连接", style: .default) { [weak self, weak alert] _ in
            self?.connectRemote(raw: alert?.textFields?.first?.text ?? "")
        })
        alert.addAction(UIAlertAction(title: "切回本机网关", style: .default) { [weak self] _ in
            self?.switchToLocal()
        })
        alert.addAction(UIAlertAction(title: "取消", style: .cancel, handler: nil))
        present(alert, animated: true)
    }

    /// 切回本机：先把可能残留的 Python 监听停掉，再重新启动。
    /// 不这么做的话，旧的 8788 还占着端口，新进程起来会报「端口被占用」。
    private func switchToLocal() {
        Settings.remoteEnabled = false
        bootstrapped = false
        loadedURL = nil
        healthFailures = 0
        spinner.startAnimating()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            _ = PyBridge.shared.call("stop", self.payload())
            DispatchQueue.main.async { self.startGateway() }
        }
        toastLater("已切回本机 \(GatewayProfile.label())")
    }

    private func connectRemote(raw: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        let allowed = CharacterSet(charactersIn:
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-[]:/")
        if !trimmed.isEmpty, trimmed.rangeOfCharacter(from: allowed.inverted) != nil {
            toastLater("地址需形如 127.0.0.1:8788 或 https://host:port")
            return
        }
        Settings.remoteBase = GatewayProfile.normaliseBase(trimmed)
        Settings.remoteEnabled = true
        loadedURL = nil
        healthFailures = 0
        bootstrapped = true
        refreshHealth()
        toastLater("已接入 \(GatewayProfile.base)")
    }

    /// 设置弹窗自己正在退场，立刻再 present 一个 toast 会撞上转场动画。
    private func toastLater(_ text: String) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { [weak self] in
            self?.toast(text)
        }
    }

    private func showLog() {
        // 远程接入时网关进程不在本机，日志要看运行网关那一侧。
        if GatewayProfile.remote {
            let alert = UIAlertController(title: "启动日志",
                                          message: "远程接入模式下没有本地启动日志，请看运行网关那一侧的控制台。",
                                          preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "好", style: .default, handler: nil))
            present(alert, animated: true)
            return
        }
        let payload = self.payload()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var request = payload
            request["lines"] = 300
            let result = PyBridge.shared.call("log_tail", request)
            let text = (result["text"] as? String) ?? "暂无日志"
            DispatchQueue.main.async {
                let alert = UIAlertController(title: "启动日志", message: String(text.suffix(4000)),
                                              preferredStyle: .alert)
                alert.addAction(UIAlertAction(title: "好", style: .default, handler: nil))
                self?.present(alert, animated: true)
            }
        }
    }

    private func showDiagnostics() {
        let text = Diagnostics.shared.report()
        let alert = UIAlertController(title: "诊断信息",
                                      message: String(text.suffix(3500)),
                                      preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "复制全部", style: .default) { _ in
            UIPasteboard.general.string = text
        })
        alert.addAction(UIAlertAction(title: "好", style: .cancel, handler: nil))
        present(alert, animated: true)
    }

    private func showAbout() {
        let version = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "?"
        let mode = GatewayProfile.remote ? "远程接入" : "本地托管"
        var lines = [
            "App 版本：\(version)",
            "仓库地址：\(ProjectBridge.repoURLString)",
            "接入方式：\(GatewayProfile.label()) · \(mode)",
        ]
        if let root = ProjectBridge.currentRoot {
            let info = ProjectBridge.projectInfo()
            let gwVersion = info["version"] as? String ?? ""
            let imported = Settings.projectImportedAt
            let stamp = imported > 0
                ? DateFormatter.localizedString(
                    from: Date(timeIntervalSince1970: imported),
                    dateStyle: .short, timeStyle: .short)
                : "未知"
            lines.append("网关版本：\(gwVersion.isEmpty ? "未知" : gwVersion)")
            lines.append("导入时间：\(stamp)")
            lines.append("项目路径：\(root)")
        } else {
            lines.append("网关版本：尚未导入")
            lines.append("用菜单里的「自动更新」或「手动更新」导入一份网关 ZIP。")
        }
        lines.append("网关地址：\(GatewayProfile.base)")
        lines.append("")
        lines.append("""
        APythonContainer 是网关宿主容器：仓库本身不含网关源码，只提供内嵌 CPython、\
        常驻托管与面板外壳。导入的网关由 CPython 托管；也可以连到电脑 / 服务器上已运行的实例。
        """)

        let message = lines.joined(separator: "\n")
        let alert = UIAlertController(title: "关于与项目信息", message: message,
                                      preferredStyle: .alert)
        // 仓库地址可点：弹窗正文本身不可点，用独立按钮打开系统浏览器。
        alert.addAction(UIAlertAction(title: "打开仓库", style: .default) { _ in
            if let url = URL(string: ProjectBridge.repoURLString) {
                UIApplication.shared.open(url)
            }
        })
        alert.addAction(UIAlertAction(title: "好", style: .cancel))
        present(alert, animated: true)
    }

    private func toast(_ text: String) {
        let alert = UIAlertController(title: nil, message: text, preferredStyle: .alert)
        present(alert, animated: true)
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) {
            alert.dismiss(animated: true)
        }
    }
}

// MARK: - 面板 JS 弹窗

/// WKWebView 不自带 alert/confirm/prompt 的 UI：不设置 uiDelegate 时这三个调用会被静默丢弃，
/// `confirm()` 直接返回 false——面板里所有二次确认（关闭网关、删账号、清空日志）都会表现为
/// 「点了没反应」。这里补上原生对话框，并让 `target=_blank` 就地打开。
extension RootViewController: WKUIDelegate {

    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping () -> Void
    ) {
        let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "好", style: .default) { _ in completionHandler() })
        presentPanelDialog(alert)
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (Bool) -> Void
    ) {
        let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in completionHandler(false) })
        alert.addAction(UIAlertAction(title: "确定", style: .default) { _ in completionHandler(true) })
        presentPanelDialog(alert)
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptTextInputPanelWithPrompt prompt: String,
        defaultText: String?,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (String?) -> Void
    ) {
        let alert = UIAlertController(title: nil, message: prompt, preferredStyle: .alert)
        alert.addTextField { $0.text = defaultText }
        alert.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in completionHandler(nil) })
        alert.addAction(UIAlertAction(title: "确定", style: .default) { _ in
            completionHandler(alert.textFields?.first?.text)
        })
        presentPanelDialog(alert)
    }

    /// 面板的「在新窗口打开运行日志」是 target=_blank；默认不处理就是点了没反应，这里就地打开。
    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if navigationAction.targetFrame == nil {
            webView.load(navigationAction.request)
        }
        return nil
    }

    /// 面板里的 `<input type="file">`（导入备份、恢复数据）走这里。不接管就永远
    /// 弹不出选择器，用户看到的就是「点导入没反应」。
    ///
    /// 注意可用性：当前 SDK（Xcode 26 / iOS 26）把 `WKOpenPanelParameters` 标成了
    /// iOS 18.4+，而本工程的部署目标是 15.0，所以只能给整个方法加门禁。后果是
    /// **iOS 18.4 以下拿不到面板里的文件导入**——但那些系统在这次改动之前本来也
    /// 没有（WKWebView 默认不弹选择器），所以不是回退，只是老系统享受不到新能力。
    /// 导出（下载 / Blob）不受影响，走的是另一套委托。
    @available(iOS 18.4, *)
    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        // 上一次没还的回调先结掉，避免堆着。
        pendingOpenPanel?(nil)
        pendingOpenPanel = completionHandler
        // 不限定类型：面板的导入框可能只要 .zip 或 .json，但不同来源报的 MIME
        // 并不统一，限定后一部分文件会直接灰掉选不中；选中后由面板自己校验。
        let picker = UIDocumentPickerViewController(forOpeningContentTypes: [.item], asCopy: true)
        picker.allowsMultipleSelection = parameters.allowsMultipleSelection
        picker.delegate = self
        present(picker, animated: true)
    }

    /// 同一个时刻只允许一个弹窗，避免「already presenting」把 JS 回调卡死。
    fileprivate func presentPanelDialog(_ alert: UIAlertController) {
        DispatchQueue.main.async {
            if let presented = self.presentedViewController, !presented.isBeingDismissed {
                presented.dismiss(animated: false) { self.present(alert, animated: true) }
            } else {
                self.present(alert, animated: true)
            }
        }
    }
}

// MARK: - 面板加载状态

/// 面板加载成功/失败、WebKit 内容进程被回收，都记一笔：
/// 「授权成功后闪退」这类问题，如果只是 WebKit 的内容进程被系统收了，App 其实
/// 还活着，只是白屏——记录能把这三种情况区分开。
extension RootViewController: WKNavigationDelegate {

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        Diagnostics.shared.note("panel loaded")
        // 页面脚本已就绪：把系统深浅用 `wb:system-theme` 事件派给面板。
        webView.evaluateJavaScript(
            "window.dispatchEvent(new CustomEvent('wb:system-theme',{detail:{dark:\(systemDark)}}))",
            completionHandler: nil)
    }

    func webView(
        _ webView: WKWebView,
        didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        Diagnostics.shared.note("panel load failed: \(error.localizedDescription)")
        // 允许下一次健康检查成功后重试（否则会一直停在白屏）。
        loadedURL = nil
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        Diagnostics.shared.note("web content process terminated")
        reloadDashboard()
    }

    // MARK: - 下载（面板走 http 导出时把导航变成下载）

    /// 带 `download` 属性的链接、或后端用 `Content-Disposition: attachment`
    /// 返回的响应，WKWebView 默认当页面打开——先白屏、再什么都没存下来。
    /// 这两条策略把它转成下载，交给 WKDownloadDelegate 落盘。
    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        if #available(iOS 14.5, *), navigationAction.shouldPerformDownload {
            decisionHandler(.download)
            return
        }
        decisionHandler(.allow)
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationResponse: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        // 不能就地显示的类型（zip / json / octet-stream）一律当下载。
        if #available(iOS 14.5, *), !navigationResponse.canShowMIMEType {
            decisionHandler(.download)
            return
        }
        decisionHandler(.allow)
    }

    @available(iOS 14.5, *)
    func webView(
        _ webView: WKWebView,
        navigationAction: WKNavigationAction,
        didBecome download: WKDownload
    ) {
        download.delegate = self
    }

    @available(iOS 14.5, *)
    func webView(
        _ webView: WKWebView,
        navigationResponse: WKNavigationResponse,
        didBecome download: WKDownload
    ) {
        download.delegate = self
    }
}

extension RootViewController: UIDocumentPickerDelegate {
    func documentPicker(_ controller: UIDocumentPickerViewController,
                        didPickDocumentsAt urls: [URL]) {
        // 同一个 delegate 服务两种选择器：面板的文件输入，或「手动更新」选网关 ZIP。
        if let handler = pendingOpenPanel {
            pendingOpenPanel = nil
            // 面板要的是「选中了什么」，取消时必须回 nil，否则页面会一直等。
            handler(urls.isEmpty ? nil : urls)
            return
        }
        guard let url = urls.first else { return }
        // asCopy: true 时拿到的是临时副本，直接用即可。
        applyImportedZip(url, update: ProjectBridge.currentRoot != nil)
    }

    func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) {
        // 取消也要把回调还回去，不然 `<input type=file>` 之后再点就没反应。
        if let handler = pendingOpenPanel {
            pendingOpenPanel = nil
            handler(nil)
        }
    }
}

// MARK: - 面板的文件导入 / 导出

extension RootViewController: WKScriptMessageHandler {

    /// 面板导出 Blob 时从这里进来（见 PanelFiles.hookJS）。
    func userContentController(
        _ controller: WKUserContentController,
        didReceive message: WKScriptMessage
    ) {
        guard message.name == PanelFiles.handlerName,
              let body = message.body as? [String: Any],
              let data = body["data"] as? String else { return }
        let name = (body["name"] as? String) ?? "export.bin"
        guard let url = PanelFiles.writeTemp(name: name, base64: data) else {
            presentError("导出失败：内容无法解码，或文件超过 64 MB")
            return
        }
        presentExport([url])
    }
}

extension RootViewController: WKDownloadDelegate {

    /// 面板走 http 导出时，WKWebView 会把响应变成下载；落盘到临时目录，
    /// 下载完成后再弹「存储到文件」让用户挑位置。
    @available(iOS 14.5, *)
    func download(
        _ download: WKDownload,
        decideDestinationUsing response: URLResponse,
        suggestedFilename: String,
        completionHandler: @escaping (URL?) -> Void
    ) {
        let trimmed = suggestedFilename.trimmingCharacters(in: .whitespacesAndNewlines)
        let safe = (trimmed.isEmpty ? "download" : trimmed)
            .replacingOccurrences(of: "/", with: "_")
        let target = FileManager.default.temporaryDirectory.appendingPathComponent(safe)
        try? FileManager.default.removeItem(at: target)
        lastDownloadTarget = target
        completionHandler(target)
    }

    @available(iOS 14.5, *)
    func downloadDidFinish(_ download: WKDownload) {
        guard let target = lastDownloadTarget else { return }
        lastDownloadTarget = nil
        presentExport([target])
    }

    @available(iOS 14.5, *)
    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        lastDownloadTarget = nil
        presentError("下载失败：\(error.localizedDescription)")
    }
}
