"""纯 Python 容器的接入契约：导入识别 + 三端地址/字段对齐 + 运行边界。

这个仓库不含网关实现，用户导入的外部项目只有一种能跑：

  * Python 型（niyouqianma/workbuddy2api-hub）：wb_proxy.py + dashboard.html，
    由 App 内嵌 CPython 本地托管，ZIP 可以热更新。

Go 型源码包没有 Python 入口，由 `install()` 拒绝（报「找不到 wb_proxy.py」）。

分三层钉住：
  1. 行为：真的造 ZIP 喂给 wb_hub_env.install()，看版本/端口。
  2. 契约：三端（Python 薄运行时 / Android Kotlin / iOS Swift）的路径、字段、
     端口、主题事件逐项对齐，不许哪一端偷偷退回硬编码。
  3. 边界：容器不携带网关源码；下载的可执行代码绝不进运行时。

联网用例默认关闭：WB_LIVE_GATEWAY_CONTAINER=1 时会下载真实仓库 ZIP 再跑一遍。

Run:
    python tests/_test_gateway_container.py
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.request
import zipfile

# 薄运行时所在目录会被 Chaquopy 整个打进 APK；import 时别在旁边留 .pyc。
sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JAVA = os.path.join(ROOT, "mobile", "android", "app", "src", "main", "java",
                    "com", "apythoncontainer", "host")
SWIFT = os.path.join(ROOT, "mobile", "ios", "APythonContainer", "Sources")
SHIM = os.path.join(ROOT, "mobile", "android", "app", "src", "main", "python",
                    "wb_hub_env.py")
STRINGS = os.path.join(ROOT, "mobile", "android", "app", "src", "main", "res",
                       "values", "strings.xml")

PYTHON_REPO = "niyouqianma/workbuddy2api-hub"

#: 唯一一份预期契约；三端源码与安装行为都要跟它对得上。
CONTRACT = {
    "marker": "wb_proxy.py",
    "panel": "/",
    "health": "/health",
    "accounts": "accounts",
    "usable": "accounts_ready",
    "port": 8788,
    "repo": PYTHON_REPO,
}


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def load_shim():
    spec = importlib.util.spec_from_file_location("wb_hub_env_container", SHIM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_archive(path, outer, entries):
    """造一份和 GitHub `archive/refs/heads/<branch>.zip` 同构的包。"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in entries.items():
            zf.writestr("%s/%s" % (outer, name), body)
    return path


PYTHON_ENTRIES = {
    "wb_proxy.py": '# a very small stand-in\nserver_version = "wb-proxy/2.0.0"\n',
    "dashboard.html": "<html data-ui='next'><body>panel</body></html>",
    "wb_usage_io.py": "# companion module\n",
}

class InstallDetectionTests(unittest.TestCase):
    """install() 只收 Python 网关。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="gw-container-")
        self.addCleanup(self.tmp.cleanup)
        self.shim = load_shim()
        self.projects = os.path.join(self.tmp.name, "projects")

    def install(self, outer, entries):
        archive = make_archive(os.path.join(self.tmp.name, "source.zip"),
                               outer, entries)
        return self.shim.install(archive, self.projects)

    def test_python_zip_is_local_and_versioned(self):
        result = self.install("workbuddy2api-hub-main", PYTHON_ENTRIES)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual("python", result["kind"])
        self.assertEqual("2.0.0", result["version"])
        self.assertEqual(CONTRACT["port"], result["default_port"])
        self.assertTrue(result["has_panel"])
        self.assertEqual(3, result["files_extracted"])
        self.assertEqual("python", self.shim.project_info(result["root"])["kind"])

    def test_unknown_zip_names_the_python_marker_in_the_error(self):
        result = self.install("random-repo-main", {"README.md": "hello"})
        self.assertFalse(result.get("ok"))
        self.assertIn("wb_proxy.py", result["error"])


class ContractParityTests(unittest.TestCase):
    """三端契约不许各自漂移：路径、字段、端口、主题事件、源地址。"""

    @classmethod
    def setUpClass(cls):
        cls.profile_kt = read(os.path.join(JAVA, "GatewayProfile.kt"))
        cls.bridge = read(os.path.join(JAVA, "GatewayBridge.kt"))
        cls.main = read(os.path.join(JAVA, "MainActivity.kt"))
        cls.service = read(os.path.join(JAVA, "GatewayService.kt"))
        cls.prefs = read(os.path.join(JAVA, "Prefs.kt"))
        cls.profile_swift = read(os.path.join(SWIFT, "GatewayProfile.swift"))
        cls.root_vc = read(os.path.join(SWIFT, "RootViewController.swift"))
        cls.paths_swift = read(os.path.join(SWIFT, "CorePaths.swift"))
        cls.shim = read(SHIM)
        cls.strings = read(STRINGS)
        cls.workflow_android = read(os.path.join(ROOT, ".github", "workflows",
                                                 "mobile-android.yml"))
        cls.workflow_ios = read(os.path.join(ROOT, ".github", "workflows",
                                             "mobile-ios.yml"))

    def test_python_marker_is_shared_by_shim_and_bridge(self):
        self.assertIn('MARKER = "wb_proxy.py"', self.shim)
        self.assertIn('private const val MARKER = "wb_proxy.py"', self.bridge)

    def test_panel_and_health_paths_match_on_all_platforms(self):
        # Android：panelBase/healthUrl 由 GatewayProfile 统一给出。
        for token in ('panelBase(context: Context, port: Int): String = '
                      'baseUrl(context, port) + "/"',
                      'healthUrl(context: Context, port: Int): String = '
                      'baseUrl(context, port) + "/health"'):
            self.assertIn(token, self.profile_kt, "形态路径缺失：%s" % token)
        # iOS：同一契约。
        self.assertIn('static var panelBase: String { base + "/" }',
                      self.profile_swift)
        self.assertIn('static var healthURL: String { base + "/health" }',
                      self.profile_swift)

    def test_health_fields_are_normalised_on_both_platforms(self):
        for token in ('json.optInt("accounts", 0)', 'json.optInt("accounts_ready", 0)'):
            self.assertIn(token, self.profile_kt)
        for token in ('json["accounts"] as? Int ?? 0',
                      'json["accounts_ready"] as? Int ?? 0'):
            self.assertIn(token, self.profile_swift)
        self.assertIn('normaliseHealth(json)', self.main)
        self.assertIn("GatewayProfile.normaliseHealth(json)", self.root_vc)

    def test_single_theme_channel_is_wired(self):
        # 深浅色只有一条通道：外壳把系统值用 wb:system-theme 事件派给面板。
        for source in (self.main, self.root_vc):
            self.assertIn("wb:system-theme", source)
            self.assertNotIn("themeScript", source)
            self.assertNotIn("wb2api.theme", source)

    def test_remote_mode_exists_on_both_platforms(self):
        self.assertIn('KEY_REMOTE = "remote"', self.prefs)
        self.assertIn("settings_remote", self.strings)
        self.assertIn("static var remoteEnabled: Bool {", self.paths_swift)
        self.assertIn("远程网关接入…", self.root_vc)

    def test_two_import_entries_stay(self):
        # 两个导入入口（手动选 ZIP / 自动下载）不变；下载地址镜像优先、直连兜底。
        self.assertIn("MENU_PROJECT -> launchProjectImport()", self.main)
        self.assertIn("MENU_PROJECT_UPDATE -> startUpdate()", self.main)
        for mirror in ("v4.gh-proxy.org", "gh-proxy.com", "github.com/$REPO"):
            self.assertIn(mirror, self.bridge)
        self.assertIn(CONTRACT["repo"], self.bridge)

    def test_default_port_is_8788_everywhere(self):
        self.assertIn("DEFAULT_PORT = 8788", self.prefs)
        self.assertIn("static let pythonDefaultPort = 8788", self.profile_swift)
        self.assertIn("DEFAULT_PORT_PYTHON = 8788", self.shim)

    def test_address_normalisation_supports_lan_and_https(self):
        # Android：无 kind 参数（只有一种形态）；IPv6 方括号后判定端口。
        self.assertIn("fun normaliseBase(raw: String): String", self.profile_kt)
        self.assertIn("substringAfterLast(']')", self.profile_kt)
        # iOS：同一契约。
        self.assertIn("static func normaliseBase(_ raw: String) -> String",
                      self.profile_swift)

    def test_empty_shell_overlay_only_when_nothing_is_available(self):
        # 真机实测过覆盖层误判：空壳 = 没开远程 且 没导入项目；两者任一成立就
        # 直接显示面板。自动启动与渲染走同一个判定。
        self.assertIn("GatewayProfile.isRemote(this) || "
                      "GatewayBridge.projectRoot(this) != null", self.main)
        self.assertIn("if (GatewayBridge.projectRoot(context) == null) {", self.service)


class AndroidPortHopTests(unittest.TestCase):
    """「端口被占用时自动顺延」：默认关；开启后 +1 递增探测并写回。"""

    @classmethod
    def setUpClass(cls):
        cls.prefs = read(os.path.join(JAVA, "Prefs.kt"))
        cls.main = read(os.path.join(JAVA, "MainActivity.kt"))
        cls.service = read(os.path.join(JAVA, "GatewayService.kt"))
        cls.strings = read(STRINGS)

    def test_port_hop_is_opt_in_and_writes_the_effective_port_back(self):
        # 真机场景：8788 被 Termux 里的另一份网关占着。默认关（行为不变，
        # 报「端口被占用」让人手动处理）；开启后从预设端口 +1 递增探测，
        # 最多 10 个，实际生效端口写回 Prefs，状态栏/面板/复制地址跟着走。
        self.assertIn('KEY_PORT_HOP = "port-hop"', self.prefs)
        self.assertIn("PORT_HOP_LIMIT = 10", self.prefs)
        self.assertIn("fun portHop(context: Context): Boolean =", self.prefs)
        self.assertIn("getBoolean(KEY_PORT_HOP, false)", self.prefs)
        self.assertIn("Prefs.setPortHop(this, portHopSwitch.isChecked)", self.main)
        self.assertIn('getString(R.string.settings_port_hop)', self.main)
        self.assertIn("端口被占用时自动顺延（+1 递增，最多 10 个）", self.strings)
        # 顺延在 Service 的启动路径上统一做：探 TCP（连得上=被占），写回端口。
        self.assertIn("private fun resolvePort(context: Context): Int", self.service)
        self.assertIn("val port = resolvePort(context)", self.service)
        self.assertIn("while (tcpBusy(port) && hops < Prefs.PORT_HOP_LIMIT)", self.service)
        self.assertIn("if (port != preferred) Prefs.setPort(context, port)", self.service)
        self.assertIn('socket.connect(java.net.InetSocketAddress("127.0.0.1", port), 400)',
                      self.service)


class IosSyncCoreTests(unittest.TestCase):
    """iOS 构建脚本：不再注入网关核心，包内只留桥接层（与 Android 同为纯容器）。"""

    @classmethod
    def setUpClass(cls):
        cls.script = read(os.path.join(ROOT, "mobile", "ios", "scripts",
                                       "sync-core.sh"))

    def test_no_gateway_core_is_injected(self):
        # iOS 曾经在构建期把网关核心下载进 Resources/app；现在改成运行期导入，
        # 脚本里不该再有下载/抽取网关 ZIP 的逻辑，否则包体会重新带上网关源码。
        for forbidden in ("CORE_ZIP", "GATEWAY_CORE_ZIP", "wb_proxy.py dashboard.html"):
            self.assertNotIn(forbidden, self.script,
                             "sync-core.sh 又把网关核心打回包里了：%s" % forbidden)

    def test_bridge_files_are_still_copied(self):
        # 桥接层不属于网关，必须随包携带。
        self.assertIn("wb_mobile_runtime.py", self.script)
        self.assertIn("wb_hub_ios.py", self.script)

    def test_ios_bridge_exposes_install(self):
        # iOS 的导入能力落在 Python 桥接层：Swift 通过 wb_hub_ios.install 解 ZIP。
        bridge = read(os.path.join(ROOT, "mobile", "ios", "APythonContainer",
                                   "PythonBridge", "wb_hub_ios.py"))
        for fn in ("def install(", "def describe(", "def project_info("):
            self.assertIn(fn, bridge, "iOS 桥接层缺少 %s" % fn)


class IosContainerTests(unittest.TestCase):
    """iOS 侧容器契约：桥接头只剩 CPython，端口顺延与 Android 同语义。"""

    @classmethod
    def setUpClass(cls):
        cls.core_paths = read(os.path.join(SWIFT, "CorePaths.swift"))
        cls.project = read(os.path.join(ROOT, "mobile", "ios", "project.yml"))
        cls.header = read(os.path.join(SWIFT, "APythonContainer-Bridging-Header.h"))
        cls.root_vc = read(os.path.join(SWIFT, "RootViewController.swift"))

    def test_bridging_header_only_exposes_cpython(self):
        self.assertIn('#include <Python/Python.h>', self.header)

    def test_no_local_kind_menu_is_left(self):
        self.assertNotIn("本机网关形态", self.root_vc)
        self.assertNotIn("showLocalKindSettings", self.root_vc)
        self.assertNotIn("switchToLocal(kind:", self.root_vc)

    def test_port_hop_is_opt_in_on_ios_too(self):
        # 与 Android 同一开关语义：默认关；开启后 effectivePort() 从请求端口
        # 开始 POSIX connect 探测，被占 +1 递增（上限 10），生效值写回
        # Settings.port。Python 启动与重启两个路径都要走它。
        self.assertIn('private static let portHopKey = "hub.portHop"', self.core_paths)
        self.assertIn("static let portHopLimit = 10", self.core_paths)
        self.assertIn("static var portHop: Bool {", self.core_paths)
        self.assertIn("static func effectivePort(from requested: Int? = nil) -> Int",
                      self.core_paths)
        self.assertIn("guard portHop else { return preferred }", self.core_paths)
        self.assertIn("if candidate != preferred { port = candidate }", self.core_paths)
        # 回环探测：连接 127.0.0.1，连得上 = 被占。
        self.assertIn("enum PortProbe", self.core_paths)
        self.assertIn("INADDR_LOOPBACK", self.core_paths)
        self.assertIn("connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))",
                      self.core_paths)
        for token in ("Settings.effectivePort(from: port)",      # restartGateway
                      "Settings.effectivePort()",                # Python 启动
                      "开启端口自动顺延（被占时 +1）"):
            self.assertIn(token, self.root_vc)


class LiveArchiveTests(unittest.TestCase):
    """可选：真下仓库 ZIP 再跑一次识别。默认离线，CI 不联网。"""

    def setUp(self):
        if os.environ.get("WB_LIVE_GATEWAY_CONTAINER") != "1":
            self.skipTest("设置 WB_LIVE_GATEWAY_CONTAINER=1 才会下载真实仓库 ZIP")

    def test_real_python_archive_is_recognised(self):
        shim = load_shim()
        sources = (("python", "workbuddy2api-hub-main", PYTHON_REPO),)
        with tempfile.TemporaryDirectory(prefix="container-live-") as tmp:
            for tag, outer, repo in sources:
                url = ("https://v4.gh-proxy.org/https://github.com/%s/"
                       "archive/refs/heads/main.zip" % repo)
                archive = os.path.join(tmp, tag + ".zip")
                request = urllib.request.Request(
                    url, headers={"User-Agent": "APythonContainer-container"})
                with urllib.request.urlopen(request, timeout=180) as response:
                    data = response.read()
                self.assertEqual(b"PK", data[:2], "%s 下载到的不是 ZIP" % repo)
                with open(archive, "wb") as fh:
                    fh.write(data)
                result = shim.install(archive, os.path.join(tmp, "projects"))
                self.assertTrue(result.get("ok"), "%s: %s" % (repo, result))
                self.assertEqual("python", result["kind"])
                self.assertEqual(CONTRACT["port"], result["default_port"])


class LaunchUpdateCheckTests(unittest.TestCase):
    """打开 App 时检测网关更新：开关、探测方式、基线维护。

    这条链路的价值全在「不打扰」上——没更新要静默、失败也要静默，否则每次
    启动都糊一个错误框。所以除了「有没有这个功能」，更要钉住默认关与静默。
    """

    @classmethod
    def setUpClass(cls):
        cls.prefs = read(os.path.join(JAVA, "Prefs.kt"))
        cls.bridge = read(os.path.join(JAVA, "GatewayBridge.kt"))
        cls.main = read(os.path.join(JAVA, "MainActivity.kt"))
        cls.strings = read(STRINGS)
        cls.core_paths = read(os.path.join(SWIFT, "CorePaths.swift"))
        cls.project_bridge = read(os.path.join(SWIFT, "ProjectBridge.swift"))
        cls.root_vc = read(os.path.join(SWIFT, "RootViewController.swift"))

    def test_switch_defaults_off_on_both_shells(self):
        # 联网行为默认关：与仓库「行为变更给开关、默认关」的口径一致。
        self.assertIn("getBoolean(KEY_UPDATE_CHECK, false)", self.prefs)
        self.assertIn("fun updateCheckOnLaunch(", self.prefs)
        self.assertIn("fun setUpdateCheckOnLaunch(", self.prefs)
        self.assertIn("bool(forKey: updateCheckKey)", self.core_paths)
        self.assertIn("var updateCheckOnLaunch: Bool", self.core_paths)

    def test_switch_is_wired_into_settings(self):
        self.assertIn('name="settings_update_check"', self.strings)
        self.assertIn("Prefs.setUpdateCheckOnLaunch(this, updateCheckSwitch.isChecked)", self.main)
        self.assertIn("Prefs.updateCheckOnLaunch(this)", self.main)
        # iOS 没有独立设置页，开关放在菜单里。
        self.assertIn('Settings.updateCheckOnLaunch.toggle()', self.root_vc)

    def test_probe_is_head_only_and_keyed_by_url(self):
        # 只发 HEAD：正文一个字节都不下，才算「轻量探测」。
        self.assertIn('openFollowing(rawUrl, method = "HEAD")', self.bridge)
        self.assertIn("getHeaderField(\"ETag\")", self.bridge)
        self.assertIn("fun probeLatest(", self.bridge)
        # ETag 按地址分开存：三个地址的 ETag 由不同服务端算，混比会一直误报。
        self.assertIn("fun gatewayEtag(", self.prefs)
        self.assertIn("ETAG_PREFIX", self.prefs)
        # 首次探测只记录基线、不提示。
        self.assertIn("Probe(false, url, etag", self.bridge)

    def test_baseline_is_reset_after_a_successful_install(self):
        # 刚装上的就是最新的；不清基线，下次启动会把「刚装的」当新版本再提醒。
        self.assertIn("Prefs.forgetGatewayEtags(context)", self.bridge)
        self.assertIn("Settings.forgetGatewayEtags()", self.project_bridge)
        body = self.bridge[self.bridge.index("fun installProject("):]
        body = body[: body.index("\n    }")]
        self.assertIn("forgetGatewayEtags", body)

    def test_missing_update_stays_silent(self):
        body = self.main[self.main.index("private fun maybeCheckGatewayUpdate()"):]
        body = body[: body.index("\n    private fun showUpdateAvailable(")]
        # 没有任何提示分支：不 changed 就直接返回。
        self.assertIn("if (!probe.changed) return@execute", body)
        self.assertNotIn("Toast", body)
        self.assertNotIn("AlertDialog", body)
        # iOS 同样：probe 没变就直接 return，不弹窗。
        ios_body = self.root_vc[self.root_vc.index("private func maybeCheckGatewayUpdate()"):]
        ios_body = ios_body[: ios_body.index("\n    private func showUpdateAvailable(")]
        self.assertIn("guard probe.changed else { return }", ios_body)

    def test_update_prompt_reuses_the_import_flow(self):
        body = self.main[self.main.index("private fun showUpdateAvailable("):]
        body = body[: body.index("\n    /**")]
        # 提示里点「立即更新」必须走既有那条，不许另写一套下载。
        self.assertIn("startUpdate()", body)
        self.assertIn("GatewayBridge.rememberProbe(this, probe)", body)
        for name in ("update_available_title", "update_available_body",
                     "update_available_now", "update_available_later"):
            self.assertIn('name="%s"' % name, self.strings)


class SourceLayoutTests(unittest.TestCase):
    """上游 v2.9.x 起把源码拆进 backend/ 与 frontend/ 的布局。

    容器必须同时认两种布局：旧版入口在仓库根，新版在 `backend/wb_proxy.py` +
    `frontend/dashboard.html`。认不出新版就等于「用户一更新网关就装不上」。
    """

    NEW_ENTRIES = {
        "backend/wb_proxy.py": '# new layout\nserver_version = "wb-proxy/2.9.5"\n',
        "backend/wb_usage_io.py": "# companion module\n",
        "frontend/dashboard.html": "<html data-ui='next'><body>panel</body></html>",
        "README.md": "# repo\n",
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="gw-layout-")
        self.addCleanup(self.tmp.cleanup)
        self.shim = load_shim()
        self.projects = os.path.join(self.tmp.name, "projects")

    def install(self, outer, entries):
        archive = make_archive(os.path.join(self.tmp.name, "source.zip"),
                               outer, entries)
        return self.shim.install(archive, self.projects)

    def test_new_layout_is_recognised_with_version_and_panel(self):
        result = self.install("workbuddy2api-hub-main", self.NEW_ENTRIES)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual("2.9.5", result["version"])
        self.assertTrue(result["has_panel"], "面板在 frontend/ 下也要认出来")
        self.assertEqual("python", result["kind"])
        # 项目根是仓库根（不是 backend），面板与模块都在它下面
        self.assertTrue(os.path.isfile(
            os.path.join(result["root"], "backend", "wb_proxy.py")))
        self.assertTrue(os.path.isfile(
            os.path.join(result["root"], "frontend", "dashboard.html")))

    def test_both_layouts_are_recognised(self):
        # 旧布局（入口在根）与新布局（入口在 backend/）各一份都能装
        old = self.install("legacy-main", PYTHON_ENTRIES)
        new = self.install("new-main", self.NEW_ENTRIES)
        self.assertTrue(old.get("ok"), old)
        self.assertTrue(new.get("ok"), new)
        self.assertEqual("2.0.0", old["version"])
        self.assertEqual("2.9.5", new["version"])

    def test_layout_helper_reports_backend_and_frontend(self):
        # 布局识别要能把「Python 模块目录」与「面板目录」分开给出来
        result = self.install("workbuddy2api-hub-main", self.NEW_ENTRIES)
        layout = self.shim._layout(result["root"])
        self.assertIsNotNone(layout)
        self.assertTrue(layout["backend"].endswith(os.path.join("", "backend")))
        self.assertTrue(layout["frontend"].endswith(os.path.join("", "frontend")))
        self.assertEqual(result["root"], layout["root"])

    def test_project_root_accepts_both_layouts_in_shells(self):
        # Android 的 projectRoot 与 iOS 的 currentRoot 都要认两种布局
        bridge = read(os.path.join(JAVA, "GatewayBridge.kt"))
        self.assertIn('File(dir, "backend/$MARKER")', bridge)
        swift = read(os.path.join(SWIFT, "ProjectBridge.swift"))
        self.assertIn("backend/wb_proxy.py", swift)

    def test_shared_runtime_syncs_both_layouts(self):
        # 共享运行时（iOS 走它）也要能从 backend/ 与 frontend/ 取文件
        shared = read(os.path.join(ROOT, "mobile", "shared", "wb_mobile_runtime.py"))
        self.assertIn("def layout_of(", shared)
        self.assertIn('BACKEND_DIR = "backend"', shared)
        self.assertIn("def _core_sources(", shared)


class IosRuntimeBootstrapTests(unittest.TestCase):
    """iOS 首次安装的死锁回归。

    历史故障：`startGateway()` 因为「还没有项目」提前返回、从不 bootstrap，
    而解压 ZIP 要进 Python（`wb_hub_ios.install`），于是点「自动更新」只会看到
    「Python 解释器尚未初始化」，永远装不上。安装入口必须自己保证解释器可用。
    """

    @classmethod
    def setUpClass(cls):
        cls.project_bridge = read(os.path.join(SWIFT, "ProjectBridge.swift"))
        cls.py_bridge = read(os.path.join(SWIFT, "PyBridge.swift"))
        cls.root_vc = read(os.path.join(SWIFT, "RootViewController.swift"))
        cls.hub = read(os.path.join(ROOT, "mobile", "ios", "APythonContainer",
                                    "PythonBridge", "wb_hub_ios.py"))

    def test_install_bootstraps_before_calling_python(self):
        # install 必须在 call("install") 之前确保解释器就绪。
        body = self.project_bridge[self.project_bridge.index("static func install("):]
        body = body[: body.index("\n    }")]
        self.assertIn("try ensureRuntime()", body,
                      "iOS 首次安装会死在「解释器尚未初始化」上")
        self.assertLess(body.index("ensureRuntime()"), body.index('call("install"'))

    def test_runtime_self_heals_without_a_project(self):
        # 没导入项目时 core 路径只有包内 app/，那也是 wb_hub_ios.py 所在处。
        self.assertIn("private static func ensureRuntime()", self.project_bridge)
        self.assertIn("searchPaths(bundleCore: paths.bundleCore)", self.project_bridge)
        # projectInfo 同样要自举（关于页可能在网关没起来时读版本号）。
        info = self.project_bridge[self.project_bridge.index("static func projectInfo()"):]
        info = info[: info.index("\n    }")]
        self.assertIn("ensureRuntime()", info)

    def test_core_paths_are_resynced_after_late_install(self):
        # 解释器只初始化一次，但项目目录是「之后才出现」的：必须能把新路径补进
        # sys.path，否则当前进程 import 不到 wb_proxy。
        self.assertIn("syncSysPath(paths)", self.py_bridge)
        self.assertIn('invoke("sync_path", argument)', self.py_bridge)
        self.assertIn("def sync_path(raw)", self.hub)
        # 且不能靠 exec 硬塞代码（invoke 只调模块里已有的函数）。
        self.assertNotIn('invoke("exec"', self.py_bridge)

    def test_unzip_is_off_the_main_thread(self):
        # bootstrap + 解压十几 MB 的 ZIP 都在主线程会把界面卡死。
        body = self.root_vc[self.root_vc.index("func applyImportedZip("):]
        body = body[: body.index("\n    private func presentError(")]
        self.assertIn("DispatchQueue.global", body)
        self.assertIn("DispatchQueue.main.async", body)


class PanelFileTests(unittest.TestCase):
    """面板的文件导入 / 导出：WebView 本身既不弹选择器也不落盘，必须由外壳补齐。"""

    @classmethod
    def setUpClass(cls):
        cls.main = read(os.path.join(JAVA, "MainActivity.kt"))
        cls.strings = read(STRINGS)
        cls.root_vc = read(os.path.join(SWIFT, "RootViewController.swift"))
        cls.panel_files = read(os.path.join(SWIFT, "PanelFiles.swift"))

    # ---- 导入：<input type="file">

    def test_android_file_chooser_is_forwarded_to_the_page(self):
        self.assertIn("override fun onShowFileChooser(", self.main)
        self.assertIn("WebChromeClient.FileChooserParams", self.main)
        self.assertIn("REQUEST_FILE", self.main)
        # 取消也必须把回调还回去，否则页面停在「等待选择文件」。
        self.assertIn("callback.onReceiveValue(null)", self.main)
        self.assertIn('name="file_chooser_title"', self.strings)

    def test_ios_file_chooser_is_forwarded_to_the_page(self):
        self.assertIn("runOpenPanelWith parameters: WKOpenPanelParameters", self.root_vc)
        self.assertIn("pendingOpenPanel", self.root_vc)
        # 取消分支同样要还 nil。
        self.assertIn("func documentPickerWasCancelled(", self.root_vc)

    # ---- 导出：下载

    def test_android_download_listener_saves_through_saf(self):
        self.assertIn("webView.setDownloadListener {", self.main)
        self.assertIn("Intent.ACTION_CREATE_DOCUMENT", self.main)
        self.assertIn("REQUEST_SAVE", self.main)
        # 面板的导出接口在登录态后面，不带 Cookie 会存下一个 401 页面。
        self.assertIn("CookieManager.getInstance().getCookie(url)", self.main)
        for name in ("download_ok", "download_failed", "save_failed"):
            self.assertIn('name="%s"' % name, self.strings)

    def test_android_blob_downloads_are_bridged(self):
        # blob: 不经过 DownloadListener，只能靠注入钩子 + JS 接口。
        self.assertIn("addJavascriptInterface(PanelFileBridge(), JS_BRIDGE)", self.main)
        self.assertIn("@JavascriptInterface", self.main)
        self.assertIn("URL.createObjectURL", self.main)
        self.assertIn("export.bin", self.main)
        # 只给本地托管的页面注入，远程页面拿不到这个接口。
        self.assertIn("if (!GatewayProfile.isRemote(this)) {", self.main)

    def test_ios_downloads_are_saved_to_files(self):
        self.assertIn("decidePolicyFor navigationAction", self.root_vc)
        self.assertIn("navigationAction.shouldPerformDownload", self.root_vc)
        self.assertIn("canShowMIMEType", self.root_vc)
        self.assertIn("extension RootViewController: WKDownloadDelegate", self.root_vc)
        self.assertIn("UIDocumentPickerViewController(forExporting:", self.root_vc)
        # Blob 导出走 message handler。
        self.assertIn("extension RootViewController: WKScriptMessageHandler", self.root_vc)
        self.assertIn("PanelFiles.writeTemp(name:", self.root_vc)
        self.assertIn("window.webkit.messageHandlers.apySave", self.panel_files)
        self.assertIn("static let handlerName = \"apySave\"", self.panel_files)


class BundledGoGatewayTests(unittest.TestCase):
    """随包 Go 数据面网关：引擎选择、jniLibs 打包、CI 交叉编译、上游自动构建。"""

    @classmethod
    def setUpClass(cls):
        cls.shim = read(SHIM)
        cls.gradle = read(os.path.join(ROOT, "mobile", "android", "app",
                                       "build.gradle.kts"))
        cls.workflow = read(os.path.join(ROOT, ".github", "workflows",
                                         "mobile-android.yml"))
        cls.watch = read(os.path.join(ROOT, ".github", "workflows",
                                      "upstream-go-watch.yml"))
        cls.patch = read(os.path.join(ROOT, "scripts", "patch_gateway_android.py"))

    def test_shim_finds_bundled_go_binary(self):
        for token in ('GO_LIBRARY = "libwb_gateway.so"',
                      'os.environ.get("java.library.path")',
                      'os.environ.get("WB_ANDROID_NATIVE_LIBRARY_DIR")',
                      "def _go_binary_candidates(",
                      "def _go_bin_path(",
                      "def _select_engine("):
            self.assertIn(token, self.shim, "运行时缺少随包 Go 定位逻辑：%s" % token)

    def test_shim_prefers_go_then_falls_back_to_python(self):
        shim = load_shim()
        saved = {k: os.environ.get(k) for k in
                 ("java.library.path", "WB_ANDROID_NATIVE_LIBRARY_DIR",
                  "WB_GATEWAY_BIN", "WB_GATEWAY_ENGINE")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None
                                 else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        with tempfile.TemporaryDirectory(prefix="gw-go-") as tmp:
            # 无二进制 → python
            for k in saved:
                os.environ.pop(k, None)
            self.assertEqual("python", shim._select_engine())
            # 有二进制 → go，并写入 WB_GATEWAY_BIN
            path = os.path.join(tmp, "libwb_gateway.so")
            open(path, "wb").close()
            os.environ["WB_ANDROID_NATIVE_LIBRARY_DIR"] = tmp
            self.assertEqual("go", shim._select_engine())
            self.assertEqual(path, os.environ.get("WB_GATEWAY_BIN"))
            # 显式 python 优先
            os.environ["WB_GATEWAY_ENGINE"] = "python"
            self.assertEqual("python", shim._select_engine())
            # 壳层经由 library_dir 参数传入时也会被定位到
            os.environ.pop("WB_ANDROID_NATIVE_LIBRARY_DIR", None)
            os.environ.pop("java.library.path", None)
            os.environ.pop("WB_GATEWAY_BIN", None)
            os.environ.pop("WB_GATEWAY_ENGINE", None)
            os.environ.pop("WB_GATEWAY_FALLBACK_PYTHON", None)
            # 备份 _configure 的模块全局（它会把 HOME/stdio 等一并改掉）
            saved_home, saved_core, saved_logs = shim._HOME, shim._CORE, shim._LOGS
            saved_stdio = shim._STDIO_ORIGINAL
            saved_streams = (sys.stdout, sys.stderr)
            try:
                shim._configure(os.path.join(tmp, "proj"),
                                os.path.join(tmp, "data"), tmp)
                self.assertEqual("go", os.environ.get("WB_GATEWAY_ENGINE"))
                self.assertIn("WB_GATEWAY_BIN", os.environ)
                self.assertTrue(os.path.isfile(os.environ["WB_GATEWAY_BIN"]))
            finally:
                shim._HOME, shim._CORE, shim._LOGS = saved_home, saved_core, saved_logs
                shim._STDIO_ORIGINAL = saved_stdio
                sys.stdout, sys.stderr = saved_streams
                fh = getattr(shim, "_LOG_FH", None)
                if fh is not None:
                    try:
                        fh.close()
                    except Exception:
                        pass
                    shim._LOG_FH = None
        # 恢复 env
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_bridge_passes_native_library_dir_to_start(self):
        bridge = read(os.path.join(JAVA, "GatewayBridge.kt"))
        self.assertIn("applicationInfo.nativeLibraryDir", bridge)
        self.assertIn('invoke("start", root.absolutePath', bridge)

    def test_shim_runs_upstream_serve_forever_in_thread(self):
        # start() 不能再用 GatewayServer 直连（那样永远走不到 Go）。
        marker = "def start(project, data, port, lan"
        body = self.shim[self.shim.index(marker):]
        body = body[: body.index("\ndef ")]
        self.assertNotIn("GatewayServer((args.host, args.port)", body)
        self.assertIn("_run_gateway", body)
        self.assertIn("_serve_forever", self.shim)
        self.assertIn("WB_GATEWAY_FALLBACK_PYTHON", self.shim)
        self.assertIn("nativeLibraryDir", read(os.path.join(JAVA, "GatewayBridge.kt")))

    def test_gradle_packages_legacy_jnilibs(self):
        self.assertIn("useLegacyPackaging = true", self.gradle)

    def test_ci_cross_builds_go_and_bundles_it(self):
        for token in ("Setup Go", 'go-version: "1.24.0"',
                      "GOOS=android",
                      "go build -buildmode=pie",
                      "-X main.goBuildRef=",
                      "jniLibs/$abi/libwb_gateway.so",
                      "arm64-v8a",
                      "libwb_gateway.so", "拆包没生效"):
            self.assertIn(token, self.workflow,
                          "mobile-android.yml 缺少随包 Go 构建步骤：%s" % token)
        self.assertIn('path: mobile/android/app/build/outputs/apk/**/*.apk',
                      self.workflow)
        # 纯 Go 只能编 android/arm64；x64 与 armv7 不随包 Go。
        self.assertNotIn('"amd64 x86_64"', self.workflow)
        self.assertNotIn('"arm armeabi-v7a"', self.workflow)

    def test_upstream_watch_only_builds_on_gateway_changes(self):
        for token in ("schedule:", "workflow_dispatch:", "niyouqianma/workbuddy2api-hub",
                      "gateway/", "go_changed",
                      "upstream-go-watch-state", "scripts/patch_gateway_android.py",
                      "gh workflow run mobile-android.yml"):
            self.assertIn(token, self.watch,
                          "upstream-go-watch.yml 缺少：%s" % token)
        # 只有 gateway/ 路径变化才应把 go_changed 置 true。
        self.assertIn("compare/$BASE...$HEAD", self.watch)
        # GITHUB_TOKEN 无 repository variable 写权限；基线走 artifact。
        self.assertNotIn("gh variable set", self.watch)

    def test_android_patch_script_is_idempotent(self):
        for token in ("disk_lock_unix.go", "linux || darwin || android",
                      "launcher_nonandroid.go", "launcher_android.go",
                      "(linux || darwin) && !android", "goBuildRef"):
            self.assertIn(token, self.patch)


if __name__ == "__main__":
    unittest.main(verbosity=1)
