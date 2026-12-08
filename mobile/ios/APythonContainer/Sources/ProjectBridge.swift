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
    static var currentRoot: String? {
        guard let path = Settings.projectPath, !path.isEmpty else { return nil }
        let marker = (path as NSString).appendingPathComponent("wb_proxy.py")
        return FileManager.default.fileExists(atPath: marker) ? path : nil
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
        return call("describe", ["core": root]) ?? ["ok": false, "error": "describe 调用失败"]
    }

    static let defaultPort = 8788

    // MARK: - 导入

    /// 把一份 ZIP 解到沙盒并切换指针。成功返回项目信息。
    static func install(zipURL: URL) throws -> [String: Any] {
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
        }
        return result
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
