import Foundation

/// iOS 侧的项目导入与更新（与 Android 的 GatewayBridge 对齐）。
///
/// 与 Android 的一处关键差异：Android 能在同一进程里把旧网关模块从
/// `sys.modules` 摘掉再 import 新版本；iOS 不这么做——解释器已经 bootstrap 过，
/// 换代码后一律以「下次启动生效」为准，切换完提示用户重开 App。这样不会在运行中
/// 的解释器里留下半新半旧的模块。
///
/// 包内 `app/` 只剩桥接层 `wb_hub_ios.py`；网关本体来自用户导入的 ZIP，
/// 解到沙盒 `data/projects/<时间戳>/`，通过 `PYTHONPATH` 让解释器找到它。
enum ProjectBridge {

    /// 当前生效的项目根（存在指针文件且目录里确实有入口文件时才算数）。
    ///
    /// 两种布局都认：旧版 `wb_proxy.py` 在项目根；新版（v2.9.x 起）在
    /// `backend/wb_proxy.py`。`wb_mobile_runtime.layout_of` 会按同一条规则
    /// 找 Python 模块与面板。
    static var currentRoot: String? {
        guard let path = Settings.projectPath, !path.isEmpty else { return nil }
        let fm = FileManager.default
        if fm.fileExists(atPath: (path as NSString).appendingPathComponent("wb_proxy.py")) {
            return path
        }
        if fm.fileExists(atPath: (path as NSString)
            .appendingPathComponent("backend/wb_proxy.py")) {
            return path
        }
        return nil
    }

    /// 交给解释器的 core 路径：导入过项目就用项目目录，否则退回包内桥接层目录。
    /// 桥接层本身在包内 `app/`，必须始终留在 `PYTHONPATH` 上，所以返回数组。
    static func searchPaths(bundleCore: String) -> [String] {
        if let root = currentRoot { return [root, bundleCore] }
        return [bundleCore]
    }

    static func projectInfo() -> [String: Any] {
        guard let root = currentRoot else {
            return ["ok": false, "error": "还没有导入网关项目"]
        }
        // 同一处自举：关于页可能在网关还没起来时就读版本号。
        // 自举失败就退回「读不到」，不要让整页打不开。
        try? ensureRuntime()
        return call("describe", ["core": root]) ?? ["ok": false, "error": "describe 调用失败"]
    }

    static let defaultPort = 8788

    // MARK: - 运行时自举

    /// 确保解释器已初始化，再调用 Python。
    ///
    /// 必须由每个「要进 Python」的入口自己调用，不能依赖 `RootViewController`
    /// 的启动顺序：首次安装时 `startGateway()` 会因为「还没有项目」提前返回、
    /// 从不 bootstrap，而解压 ZIP 恰恰要进 Python（`wb_hub_ios.install`）。
    /// 于是形成一个死锁——安装要 Python，Python 只在装好之后才初始化——用户
    /// 点「自动更新」只会看到「Python 解释器尚未初始化」，永远装不上。
    ///
    /// `bootstrap` 内部幂等（`initialized` 为真就直接返回），所以这里可以无脑调。
    /// 没导入过项目时 core 路径只有包内 `app/`，正好是 `wb_hub_ios.py` 所在处，
    /// 够用来解压；装好之后由下次启动按新路径重新 bootstrap。
    private static func ensureRuntime() throws {
        let paths = CorePaths.resolve()
        try PyBridge.shared.bootstrap(
            corePaths: searchPaths(bundleCore: paths.bundleCore))
    }

    // MARK: - 导入

    /// 把一份 ZIP 解到沙盒并切换指针。成功返回项目信息。
    static func install(zipURL: URL) throws -> [String: Any] {
        // 先确保解释器可用：首次安装时没有任何东西替我们 bootstrap 过。
        try ensureRuntime()
        let paths = CorePaths.resolve()
        let payload: [String: Any] = ["zip": zipURL.path, "data": paths.data]
        guard let result = call("install", payload) else {
            throw BridgeError.python("install 没有返回结果")
        }
        guard (result["ok"] as? Bool) == true else {
            throw BridgeError.python(result["error"] as? String ?? "导入失败")
        }
        if let root = result["root"] as? String {
            Settings.projectPath = root
            Settings.projectVersion = result["version"] as? String ?? ""
            Settings.projectImportedAt = Date().timeIntervalSince1970
            // 刚装上的就是最新的：清掉探测基线，否则下次启动会把「刚装的这个
            // 版本」当成新版本再提醒一次。
            Settings.forgetGatewayEtags()
        }
        return result
    }

    // MARK: - 打开 App 时探测更新（与 Android 的 probeLatest 同义）

    /// 一次探测的结果。
    struct Probe {
        /// 上游内容与上次记录不同（= 有新版本）；首次探测恒为 false。
        let changed: Bool
        /// 本次真正生效的地址（空串表示三个地址全失败）。
        let url: String
        /// 本次拿到的 ETag（空串表示没拿到）。
        let etag: String
    }

    /// 只发 HEAD 拿 ETag，不下载正文。
    ///
    /// 地址列表与 [zipURLs] 一致：能下载的地方才谈得上检测，镜像全挂时这里也会
    /// 一起失败，不会出现「提示有更新但下不动」。ETag 按地址分开记，因为同一份
    /// 代码在镜像与直连上算出的值并不相同。
    static func probeLatest() async -> Probe {
        for raw in zipURLs {
            guard let url = URL(string: raw) else { continue }
            var request = URLRequest(url: url)
            request.httpMethod = "HEAD"
            request.timeoutInterval = 20
            request.setValue("APythonContainer-iOS", forHTTPHeaderField: "User-Agent")
            guard let (_, response) = try? await URLSession.shared.data(for: request),
                  let http = response as? HTTPURLResponse else {
                continue
            }
            guard http.statusCode == 200 else { continue }
            let etag = http.value(forHTTPHeaderField: "ETag") ?? ""
            if etag.isEmpty { continue }
            let known = Settings.gatewayEtag(raw)
            // 第一次见这个地址：只记录基线，不提示——没有基线时「变了」无从谈起。
            if known == nil {
                Settings.setGatewayEtag(raw, etag)
                return Probe(changed: false, url: raw, etag: etag)
            }
            return Probe(changed: known != etag, url: raw, etag: etag)
        }
        return Probe(changed: false, url: "", etag: "")
    }

    /// 记下「已经提示过这个版本」，避免每次打开都弹同一个窗口。
    static func remember(_ probe: Probe) {
        if !probe.url.isEmpty && !probe.etag.isEmpty {
            Settings.setGatewayEtag(probe.url, probe.etag)
        }
    }

    // MARK: - 自动更新

    /// 与 Android 相同的下载源：首选 gh-proxy 镜像，失败退第二个镜像，最后直连。
    static let repo = "niyouqianma/workbuddy2api-hub"
    static let branch = "main"

    /// 本容器自己的仓库地址（关于页展示 + 「打开仓库」按钮）。
    static let repoURLString = "https://github.com/CRFH67I3/APythonContainer"

    static var zipURLs: [String] {
        [
            "https://v4.gh-proxy.org/https://github.com/\(repo)/archive/refs/heads/\(branch).zip",
            "https://gh-proxy.com/https://github.com/\(repo)/archive/refs/heads/\(branch).zip",
            "https://github.com/\(repo)/archive/refs/heads/\(branch).zip",
        ]
    }

    /// 依次尝试各个地址，谁先下完算谁的。全部失败时抛出带每条地址原因的错。
    static func downloadLatest() async throws -> URL {
        var failures: [String] = []
        for (index, raw) in zipURLs.enumerated() {
            guard let url = URL(string: raw) else { continue }
            do {
                let (data, response) = try await URLSession.shared.data(from: url)
                if let http = response as? HTTPURLResponse, http.statusCode != 200 {
                    failures.append("#\(index + 1) HTTP \(http.statusCode)")
                    continue
                }
                // 镜像的「限流页 / 警告页」也是 200，只认前两字节 PK。
                guard data.count > 1024, data.starts(with: [0x50, 0x4B]) else {
                    failures.append("#\(index + 1) 下载到的不是 ZIP")
                    continue
                }
                let tmp = FileManager.default.temporaryDirectory
                    .appendingPathComponent("imported-project.zip")
                try? FileManager.default.removeItem(at: tmp)
                try data.write(to: tmp)
                return tmp
            } catch {
                failures.append("#\(index + 1) \(error.localizedDescription)")
            }
        }
        throw BridgeError.network(failures.joined(separator: "；"))
    }

    // MARK: - 底层

    private static func call(_ function: String, _ payload: [String: Any]) -> [String: Any]? {
        let result = PyBridge.shared.call(function, payload)
        return result.isEmpty ? nil : result
    }
}

enum BridgeError: LocalizedError {
    case python(String)
    case network(String)

    var errorDescription: String? {
        switch self {
        case .python(let m): return m
        case .network(let m): return "无法下载网关项目：\(m)"
        }
    }
}
