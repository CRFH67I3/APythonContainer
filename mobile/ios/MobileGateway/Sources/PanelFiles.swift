import Foundation
import WebKit

/// 面板的「文件导出」在 iOS 上的落点。
///
/// 面板的导出按钮通常是 JS 现造一个 Blob，再给 `<a download>` 打上
/// `blob:` 地址并 `.click()`。这种下载**不产生任何网络请求**，WKWebView 的
/// 下载委托（`WKDownload`）与 `decidePolicyFor` 都看不到它，用户看到的就是
/// 「点导出没反应」。所以这里注入一段钩子：
///   1. 记住 `createObjectURL` 生成的每个 Blob，才能按 URL 反查内容；
///   2. 在捕获阶段拦下带 `download` 的 `<a>`，把 Blob 读成 base64，
///      通过 `webkit.messageHandlers.apySave` 交给原生保存。
///
/// 与 Android 的 `BLOB_HOOK_JS` 是同一份逻辑，只是出口换成了 message handler。
enum PanelFiles {

    /// 与下面 JS 里的 `window.webkit.messageHandlers.apySave` 必须一致。
    static let handlerName = "apySave"

    /// 单个文件上限：base64 要在 JS 字符串里走一遍，太大容易把页面撑爆。
    static let maxBytes = 64 * 1024 * 1024

    static let hookJS = """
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
      function send(name, data) {
        try {
          var h = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.apySave;
          if (h) { h.postMessage({ name: name, data: data }); }
        } catch (e) {}
      }
      function sendBlob(blob, name) {
        try {
          var reader = new FileReader();
          reader.onload = function () {
            var s = String(reader.result || '');
            var comma = s.indexOf(',');
            if (comma < 0) { return; }
            send(name, s.slice(comma + 1));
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
            send(name, href.slice(comma + 1));
          }
        }
      }, true);
    })();
    """

    /// 把 base64 落到临时目录，返回可交给「存储到文件」的 URL。
    ///
    /// 文件名里的 `/` 换成 `_`：面板给的下载名不受我们控制，带路径分隔符会让
    /// 写入直接失败。
    static func writeTemp(name: String, base64: String) -> URL? {
        guard let data = Data(base64Encoded: base64), !data.isEmpty else { return nil }
        guard data.count <= maxBytes else { return nil }
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let safe = (trimmed.isEmpty ? "export.bin" : trimmed)
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: ":", with: "_")
        let target = FileManager.default.temporaryDirectory.appendingPathComponent(safe)
        do {
            try? FileManager.default.removeItem(at: target)
            try data.write(to: target, options: .atomic)
            return target
        } catch {
            return nil
        }
    }
}

/// `WKUserContentController` 会强引用注册过的 handler，直接注册 self 会和
/// webView 形成环（页面永不释放）。用一层弱引用代理把环断开。
final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {

    private weak var target: WKScriptMessageHandler?

    init(_ target: WKScriptMessageHandler) {
        self.target = target
    }

    func userContentController(
        _ controller: WKUserContentController,
        didReceive message: WKScriptMessage
    ) {
        target?.userContentController(controller, didReceive: message)
    }
}
