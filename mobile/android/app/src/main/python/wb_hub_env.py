"""Android 容器运行时：App 只提供 Python 环境，网关源码由用户导入的 ZIP 提供。

和旧版的区别只有「core 从哪来」这一处：

    旧：APK assets/core（构建时把网关源码打进去）
    新：用户从 GitHub 下载仓库 ZIP → 在 App 里导入 → 解压到沙盒 → 以解压出的
        项目根目录作为 core

因此升级网关不再需要重装 APK：重新导入一份新 ZIP 即可。启动流程（CLI 参数、
bootstrap、serve_forever）仍与导入项目的 `wb_proxy.main()` 逐步对齐，业务逻辑一行
都不在这里——这里只做「解压、找项目根、把导入的网关跑起来」。

导入层只认 Python 型外部网关（wb_proxy.py + dashboard.html）：能在 App 内本地
托管，走原来的 import/start 流程。

这里的职责到「认出来是哪一种」为止；面板路径、探活字段、主题脚本、地址规范化
都由外壳的 GatewayProfile 决定，免得一个契约散在 Python/Kotlin/Swift 三处各自漂移。

数据目录（accounts/ usage/ catalog/ logs/）始终落在 App 沙盒里，与项目目录
分开：换一份 ZIP 覆盖导入，已登录的账号不会丢。
"""

import json
import importlib
import os
import re
import shutil
import sys
import threading
import time
import traceback
import zipfile

#: 项目根的判定标志：外部网关项目根目录一定有的入口文件。
MARKER = "wb_proxy.py"
PANEL = "dashboard.html"
LOG_NAME = "gateway.log"

#: 新版源码布局（v2.9.x 起）：Python 在 `backend/`，面板在 `frontend/`。
#: 仓库根不再直接含 `wb_proxy.py`，所以「项目根」与「Python 模块目录」要分开认。
BACKEND_DIR = "backend"
FRONTEND_DIR = "frontend"

KIND_PYTHON = "python"
DEFAULT_PORT_PYTHON = 8788

#: 随 APK 分发的 Go 数据面网关（jniLibs/<abi>/libwb_gateway.so，由 CI 交叉编译）。
#: Android 10+ 只允许从只读目录 exec：安装后的 nativeLibraryDir 满足这个条件，
#: 可写目录里的文件不行（W^X）。找不到时退回 Python 经典内核。
GO_LIBRARY = "libwb_gateway.so"
_STATE_LOCK = threading.RLock()
_SERVER = None
_THREAD = None
_ARGS = None
_BOOTED = False
_ERROR = ""
_STARTED_AT = 0.0
_HOME = None
_CORE = None
_LOGS = None
_LOG_FH = None
_STDIO_ORIGINAL = None
_WB = None
_PROJECTS_DIR = None


# --------------------------------------------------------------------------
# 项目导入
# --------------------------------------------------------------------------
def _purge_gateway_modules(projects_dir):
    """把上一份项目 import 进来的模块从 `sys.modules` 里摘掉，返回摘掉的模块名。

    更新网关必须换掉内存里的旧代码，而 Android 上「重启进程」这条路走不通：
    进程自己死掉之后，系统会拦掉「从后台启动 Activity」（真机日志：
    `Abort background activity starts from 10237`），普通闹钟、精确闹钟、
    `setAlarmClock` 都一样——用户只会看到 App 在更新后凭空消失。所以只能在
    原地换代码：停掉 server、把老项目目录里的模块摘掉、把老目录从 sys.path 去掉，
    下一次 start() 就会真正 import 新版本。

    这么做是安全的，因为网关是纯标准库实现，被摘掉的模块没有「必须活着」的
    全局状态：server 已 shutdown、线程已 join、账号数据都在磁盘上。
    """
    global _WB
    _WB = None
    root = os.path.abspath(projects_dir).rstrip(os.sep) + os.sep
    removed = []
    for name, module in list(sys.modules.items()):
        path = getattr(module, "__file__", None)
        if not path:
            continue
        try:
            full = os.path.abspath(path)
        except Exception:
            continue
        if full.startswith(root):
            sys.modules.pop(name, None)
            removed.append(name)
    if removed:
        # 目录 mtime 变了（新解出来的一份），import 缓存也要跟着失效。
        importlib.invalidate_caches()
    return removed


def _prune_sys_path(core, projects_dir):
    """sys.path 里只保留当前项目，别让旧项目把新版本删掉的模块「复活」。"""
    if not projects_dir:
        return
    root = os.path.abspath(projects_dir).rstrip(os.sep) + os.sep
    kept = []
    for entry in sys.path:
        try:
            full = os.path.abspath(entry)
        except Exception:
            kept.append(entry)
            continue
        if full.startswith(root) and os.path.abspath(core) != full:
            continue
        kept.append(entry)
    sys.path[:] = kept


def _layout(root):
    """认出一个目录属于哪种网关项目布局；不是项目根就返回 None。

    两种布局：
      * 旧布局（≤ v2.8）——Python 与面板都在仓库根：`wb_proxy.py` +
        `dashboard.html` 就在 `root` 下；
      * 新版源码布局（v2.9.x 起）——`backend/wb_proxy.py` +
        `frontend/dashboard.html`，仓库根只有子目录。

    返回 `{"root", "backend", "frontend"}`：`root` 是仓库根（相对路径基准），
    `backend` 是 Python 模块目录（要进 `sys.path`），`frontend` 是面板目录。
    旧布局下三者相同。
    """
    if not root or not os.path.isdir(root):
        return None
    # 旧布局：入口就在根下
    if os.path.isfile(os.path.join(root, MARKER)):
        return {"root": root, "backend": root, "frontend": root}
    # 新版：backend/ 下有入口（frontend 可缺，缺了面板自检会报出来）
    backend = os.path.join(root, BACKEND_DIR)
    if os.path.isfile(os.path.join(backend, MARKER)):
        frontend = os.path.join(root, FRONTEND_DIR)
        if not os.path.isdir(frontend):
            frontend = backend
        return {"root": root, "backend": backend, "frontend": frontend}
    return None


def _kind_at(root):
    """目录本身是不是一个网关项目根；不是就返回空串。"""
    return KIND_PYTHON if _layout(root) else ""


def _find_root(base):
    """在解压目录里找网关的项目根。

    GitHub 的 Download ZIP 会多套一层 `<repo>-main/`，直接解压出来的目录本身
    不是项目根，所以要往下探一层（也只探一层：再深就不是仓库结构了，多半是
    用户压错了东西）。往下一层要同时认两种布局——旧版看根下 `wb_proxy.py`，
    新版看 `backend/wb_proxy.py`（见 [_layout]）。
    """
    if _layout(base):
        return base
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return ""
    for name in entries:
        candidate = os.path.join(base, name)
        if os.path.isdir(candidate) and _layout(candidate):
            return candidate
    return ""


def project_info(root):
    """读导入项目自身的版本号，顺带自检面板。"""
    root = os.path.abspath(root or "")
    layout = _layout(root)
    if not layout:
        return {"ok": False,
                "error": "目录里没有 %s（也没有 %s/%s），看起来不是 Python 网关项目"
                         % (MARKER, BACKEND_DIR, MARKER)}
    version = ""
    entry = os.path.join(layout["backend"], MARKER)
    try:
        # wb_proxy.py 有两万多行，server_version 在文件靠后的位置：逐行扫，
        # 命中就停，别把整个文件读进内存（手机上内存比磁盘紧张）。
        with open(entry, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "server_version" not in line:
                    continue
                found = re.search(r'server_version\s*=\s*"wb-proxy/([0-9][0-9.]*)"', line)
                if found:
                    version = found.group(1)
                    break
    except Exception:
        pass
    has_panel = os.path.isfile(os.path.join(layout["frontend"], PANEL))
    try:
        files = len(os.listdir(root))
    except OSError:
        files = 0
    return {
        "ok": True,
        "root": root,
        "kind": KIND_PYTHON,
        "version": version,
        "has_panel": has_panel,
        "files": files,
        "default_port": DEFAULT_PORT_PYTHON,
    }


def _safe_members(zf):
    """逐个条目做路径校验，拒绝绝对路径与 ../（zip slip）。"""
    for info in zf.infolist():
        name = (info.filename or "").replace("\\", "/")
        if not name or name.endswith("/"):
            continue
        if name.startswith("__MACOSX/") or "/__MACOSX/" in name:
            continue
        parts = [p for p in name.split("/") if p not in ("", ".", "..")]
        if not parts:
            continue
        yield info, parts


def install(zip_path, projects_dir):
    """解压 ZIP 到 projects_dir/<时间戳>/，返回项目根与版本。

    每次导入都解到一个新目录，成功之后再让外壳把指针切过去——解压到一半失败
    时旧项目还在，不会出现「既跑不起来、也没得回退」的状态。
    """
    zip_path = os.path.abspath(zip_path or "")
    if not os.path.isfile(zip_path):
        return {"ok": False, "error": "压缩包不存在：%s" % zip_path}
    projects_dir = os.path.abspath(projects_dir)
    os.makedirs(projects_dir, exist_ok=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(projects_dir, stamp)
    suffix = 0
    while os.path.exists(dest):
        suffix += 1
        dest = os.path.join(projects_dir, "%s-%d" % (stamp, suffix))
    os.makedirs(dest, exist_ok=True)

    count = 0
    total = 0
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info, parts in _safe_members(zf):
                target = os.path.join(dest, *parts)
                parent = os.path.dirname(target)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as out:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                count += 1
                total += info.file_size
    except zipfile.BadZipFile:
        shutil.rmtree(dest, ignore_errors=True)
        return {"ok": False, "error": "不是有效的 ZIP 压缩包"}
    except Exception as exc:
        shutil.rmtree(dest, ignore_errors=True)
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}

    root = _find_root(dest)
    if not root:
        shutil.rmtree(dest, ignore_errors=True)
        return {"ok": False,
                "error": "压缩包里没有可识别的 Python 网关项目（需要 %s）；"
                         "请导入仓库 Download ZIP 的原包" % MARKER}

    info = project_info(root)
    if not info.get("ok"):
        shutil.rmtree(dest, ignore_errors=True)
        return info
    # 解压成功之后、外壳切指针之前，把内存里的旧网关摘掉：否则下一次 start()
    # 拿到的还是 sys.modules 里那份旧代码（导入新版本却不生效）。
    global _PROJECTS_DIR
    _PROJECTS_DIR = projects_dir
    purged = _purge_gateway_modules(projects_dir)
    info.update({"dest": dest, "files_extracted": count, "bytes": total,
                 "imported_at": time.time(), "purged": purged})
    return info


# --------------------------------------------------------------------------
# 运行环境
# --------------------------------------------------------------------------
class _Tee:
    """stdout/stderr 双写：logcat / 系统日志照旧，日志页也能读。"""

    def __init__(self, primary, secondary):
        self._primary = primary
        self._secondary = secondary

    def write(self, data):
        for stream in (self._primary, self._secondary):
            try:
                stream.write(data)
                stream.flush()
            except Exception:
                pass
        return len(data)

    def flush(self):
        for stream in (self._primary, self._secondary):
            try:
                stream.flush()
            except Exception:
                pass

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def isatty(self):
        return False

    def fileno(self):
        """转发主流的 fd：subprocess.Popen(stderr=sys.stderr) 需要真实描述符。

        上游 HybridSupervisor 用 stderr=sys.stderr 起 Go 子进程；Tee 若不提供
        fileno()，Popen 会抛 AttributeError('_Tee' object has no attribute
        'fileno')，Go 引擎直接失败并回退 Python。
        """
        return self._primary.fileno()


def _bind_stdio(log_path):
    """把 stdout/stderr 双写到日志文件。

    幂等：更新网关时 `_configure()` 会再调一次，这里必须始终从**原始流**重新包
    一层 Tee。否则每更新一次就会在旧 Tee 外面再套一层，同一行日志被写进文件
    两遍、三遍……（真机上表现为日志越更越长，且每行重复递增）。
    """
    global _LOG_FH, _STDIO_ORIGINAL
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    try:
        log_fh = open(log_path, "a", encoding="utf-8", buffering=1)
    except Exception:
        return
    if _STDIO_ORIGINAL is None:
        _STDIO_ORIGINAL = {
            name: getattr(sys, name, None) for name in ("stdout", "stderr")
        }
    previous = _LOG_FH
    _LOG_FH = log_fh
    for name, original in _STDIO_ORIGINAL.items():
        if original is None or not hasattr(original, "write"):
            setattr(sys, name, log_fh)
        else:
            setattr(sys, name, _Tee(original, log_fh))
    if previous is not None and previous is not log_fh:
        try:
            previous.close()
        except Exception:
            pass


def _bind_trust_store():
    """根证书：Android 的 /system/etc/security/cacerts 就是 OpenSSL 认的散列布局。"""
    if os.environ.get("SSL_CERT_FILE"):
        return "preset"
    try:
        import certifi  # noqa: F401
        bundle = certifi.where()
        if bundle and os.path.exists(bundle):
            os.environ["SSL_CERT_FILE"] = bundle
            os.environ["REQUESTS_CA_BUNDLE"] = bundle
            return "certifi"
    except Exception:
        pass
    for candidate in ("/system/etc/security/cacerts",
                      "/apex/com.android.conscrypt/cacerts",
                      "/etc/ssl/certs"):
        if os.path.isdir(candidate):
            os.environ["SSL_CERT_DIR"] = candidate
            return candidate
    return "default"


def _go_binary_candidates():
    """随包 Go 数据面二进制的可能位置。

    随包的 `libwb_gateway.so` 在 APK 安装后由系统解到 nativeLibraryDir；外壳
    （Kotlin）把该目录用 `WB_ANDROID_NATIVE_LIBRARY_DIR` 显式传进来（最可靠）。
    `java.library.path` 是另一个来源；再加 App 私有文件目录与 /data/app 的
    常见布局做兜底。全都没有就返回空列表（只剩 Python）。
    """
    dirs = []
    explicit = os.environ.get("WB_ANDROID_NATIVE_LIBRARY_DIR")
    if explicit:
        dirs.append(explicit)
    library_path = os.environ.get("java.library.path")
    if library_path:
        dirs.extend(p for p in library_path.split(os.pathsep) if p)
    # App 私有文件目录：外壳可能把二进制拷来（非标准安装位置）。
    if _HOME:
        dirs.append(os.path.join(_HOME, "native"))
    out = []
    for d in dirs:
        path = os.path.join(d, GO_LIBRARY)
        if path not in out and os.path.isfile(path):
            out.append(path)
    return out


def _go_bin_path():
    """随包 Go 二进制的绝对路径；没有就返回空串。"""
    found = _go_binary_candidates()
    return found[0] if found else ""


def _select_engine():
    """选数据面引擎：随包 Go 存在就用 go，否则 python。

    Go 缺席（例如旧 APK 或 CI 未编出该 ABI）时退回 Python 经典内核——不再抛错。
    仅当存在随包二进制时设置 WB_GATEWAY_BIN；用户显式设了引擎/二进制则以用户为准。
    """
    bundled = _go_bin_path()
    if bundled:
        os.environ.setdefault("WB_GATEWAY_BIN", bundled)
    if not os.environ.get("WB_GATEWAY_BIN"):
        return "python"
    if os.environ.get("WB_GATEWAY_ENGINE"):
        return os.environ["WB_GATEWAY_ENGINE"].strip().lower()
    return "go"


def _configure(project, data, library_dir=None):
    """固定环境变量并挂 sys.path。

    必须在 `import wb_proxy` 之前调用：wb_proxy 在模块级就按这些变量算好了
    ACCOUNTS_DIR / USAGE_DIR / CATALOG_DIR。

    `library_dir` 是外壳传来的 nativeLibraryDir（随包 Go 网关位置）：
    写入 `WB_ANDROID_NATIVE_LIBRARY_DIR` 并立即参与 `_select_engine()`。
    """
    global _HOME, _CORE, _LOGS
    home = os.path.abspath(data)
    project = os.path.abspath(project)
    layout = _layout(project)
    # core 指向 Python 模块目录：旧布局是项目根本身，新布局是 backend/。
    # 它要进 sys.path，wb_mobile_runtime 的 sync_core 也从这里找 wb_*.py。
    core = layout["backend"] if layout else project
    root = layout["root"] if layout else project
    _HOME, _CORE = home, core
    _LOGS = os.path.join(home, "logs")
    for sub in ("accounts", "usage", "catalog", "logs", "tmp"):
        os.makedirs(os.path.join(home, sub), exist_ok=True)

    os.environ["ACCOUNTS_DIR"] = os.path.join(home, "accounts")
    os.environ["WB_PROXY_USAGE_DIR"] = os.path.join(home, "usage")
    os.environ["WB_PROXY_CATALOG_DIR"] = os.path.join(home, "catalog")
    os.environ["WB_APP_ROOT"] = home
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    os.environ["HOME"] = home
    os.environ["TMPDIR"] = os.path.join(home, "tmp")
    # 新版 wb_layout 靠「backend 的父目录下有 frontend」判定源码布局（SOURCE），
    # 用它定位 dashboard.html / data/。容器解压后层级是 <时间戳>/<repo>-main/，
    # 不会被误判；这里不做额外改写，标出来便于排查。
    os.environ["WB_APP_PROJECT_ROOT"] = root
    # 外壳传进来的 nativeLibraryDir（随包 Go 网关所在目录）。
    if library_dir:
        os.environ["WB_ANDROID_NATIVE_LIBRARY_DIR"] = os.path.abspath(library_dir)
    # 数据面引擎：随包 Go 二进制存在时默认 go；缺席时回退 Python 经典内核。
    os.environ["WB_GATEWAY_ENGINE"] = _select_engine()
    # Go 失败时允许退回 Python（管理器在 fallback 为真时自动回退，不留下「起不来」）。
    os.environ.setdefault("WB_GATEWAY_FALLBACK_PYTHON", "1")

    _bind_stdio(os.path.join(_LOGS, LOG_NAME))
    trust = _bind_trust_store()
    _prune_sys_path(core, _PROJECTS_DIR)
    if core not in sys.path:
        sys.path.insert(0, core)
    return {"home": home, "core": core, "logs": _LOGS, "trust": trust}


def _ensure_configured():
    if _HOME is None:
        raise RuntimeError("运行时还没初始化：先调用 start()")


def _gateway():
    global _WB
    if _WB is None:
        import wb_proxy as gateway
        _WB = gateway
    return _WB


# --------------------------------------------------------------------------
# 生命周期
# --------------------------------------------------------------------------
def _status_locked():
    gateway = _WB
    host = getattr(_ARGS, "host", None) or os.environ.get("HOST") or "127.0.0.1"
    port = int(getattr(_ARGS, "port", None) or os.environ.get("PORT") or 8788)
    accounts = usable = 0
    pool = getattr(gateway, "POOL", None) if gateway else None
    if pool is not None:
        try:
            accounts = len(pool.accounts)
            usable = pool.count_ready()
        except Exception:
            pass
    try:
        version = gateway.running_version() if gateway else ""
    except Exception:
        version = ""
    return {
        "ok": not _ERROR,
        "running": _SERVER is not None,
        "host": host,
        "port": port,
        "url": "http://%s:%d/" % ("127.0.0.1" if host == "0.0.0.0" else host, port),
        "apiBase": "http://%s:%d/v1" % ("127.0.0.1" if host == "0.0.0.0" else host, port),
        "version": version,
        "accounts": accounts,
        "usable": usable,
        "home": _HOME or "",
        "core": _CORE or "",
        "log": os.path.join(_LOGS, LOG_NAME) if _LOGS else "",
        "error": _ERROR,
        "since": _STARTED_AT,
    }


def status(project, data):
    try:
        with _STATE_LOCK:
            return _dump(_status_locked())
    except Exception as exc:
        return _fail(exc)


def start(project, data, port, lan, library_dir=None):
    """启动（或恢复）网关监听。重复调用幂等。

    `library_dir`：外壳传入的 nativeLibraryDir（随包 Go 网关所在目录）；
    不给也能跑（退回 Python 经典内核）。
    """
    global _SERVER, _THREAD, _ARGS, _BOOTED, _ERROR, _STARTED_AT
    with _STATE_LOCK:
        if _SERVER is not None:
            return _dump(_status_locked())
        _ERROR = ""
        try:
            info = project_info(project)
            if not info.get("ok"):
                _ERROR = info.get("error") or "网关项目不可用"
                return _dump(_status_locked())
            # 项目换了（更新后重新 start）必须重新 configure：否则 sys.path 里
            # 还挂着旧项目目录，import 出来的仍是旧代码；顺带把 _BOOTED 复位，
            # 让新版本自己跑一次首启引导。
            switched = _CORE is not None and os.path.abspath(project) != _CORE
            if _HOME is None or switched:
                _configure(project, data, library_dir)
                if switched:
                    _BOOTED = False
            else:
                # 壳层每次启动都可以把 nativeLibraryDir 传进来；存下来并重新
                # 选引擎（_HOME 已存在时 _configure 不会被调用）。
                if library_dir:
                    os.environ["WB_ANDROID_NATIVE_LIBRARY_DIR"] = os.path.abspath(library_dir)
                os.environ["WB_GATEWAY_ENGINE"] = _select_engine()
            gateway = _gateway()

            host = "0.0.0.0" if lan else "127.0.0.1"
            argv = ["wb_proxy.py",
                    "--host", host, "--port", str(int(port)),
                    "--accounts-dir", os.path.join(_HOME, "accounts"),
                    "--usage-dir", os.path.join(_HOME, "usage")]
            if lan:
                argv.append("--lan")
            saved_argv = sys.argv
            sys.argv = argv
            try:
                args = gateway._parse_cli_args()
                gateway._apply_cli_overrides(args)
            finally:
                sys.argv = saved_argv

            if not _BOOTED:
                generated = gateway._bootstrap_runtime(args)
                gateway._report_first_run(args)
                gateway._log_startup_summary(args, generated)
                _BOOTED = True
            else:
                gateway._report_first_run(args)

            # 走上游自己的 `_serve_forever` → `wb_gateway_manager`：内部仍会按
            # WB_GATEWAY_ENGINE 选 python / go，go 缺席或失败时回退 Python。
            # 它内部阻塞（Python 的 serve_forever 或 hybrid 监督循环），因此
            # 放进 daemon 线程跑；stop() 通过上游的 manager/supervisor 关停。
            _log_line("[container] engine=%s bin=%s exists=%s libdir=%s" % (
                os.environ.get("WB_GATEWAY_ENGINE", ""),
                os.environ.get("WB_GATEWAY_BIN", ""),
                os.path.isfile(os.environ.get("WB_GATEWAY_BIN", "")),
                os.environ.get("WB_ANDROID_NATIVE_LIBRARY_DIR", "")))
            thread = threading.Thread(
                target=_run_gateway, args=(gateway, args), name="wb-gateway", daemon=True)
            thread.start()
            # 等待网关就绪：新版看 manager.listener（Go hybrid 要等 ready 握手），
            # 旧版（如 v2.5.2，无 manager）看 public 端口是否已在监听。期间不持锁。
            ready = False
            deadline = time.time() + 25.0
            while time.time() < deadline and thread.is_alive():
                if _gateway_listener(gateway) is not None:
                    ready = True
                    break
                if not hasattr(gateway, "_GATEWAY_MANAGER") and _gateway_port_open(
                        args.host, args.port):
                    ready = True
                    break
                time.sleep(0.05)
            mgr = getattr(gateway, "_GATEWAY_MANAGER", None)
            sup = getattr(gateway, "_HYBRID_SUPERVISOR", None)
            _log_line("[container] ready=%s thread_alive=%s mgr=%s running=%s sup=%s" % (
                ready, thread.is_alive(),
                getattr(mgr, "state", None),
                getattr(mgr, "running", None),
                sup is not None))
            if not ready and thread.is_alive():
                _log_line("[WARN] gateway did not become ready in time")
            _SERVER, _THREAD, _ARGS = _Listener(gateway, args), thread, args
            _STARTED_AT = time.time()
        except SystemExit as exc:
            _ERROR = str(exc.code or "gateway refused to start")
            _SERVER = None
        except OSError as exc:
            _ERROR = _listen_error(exc, port)
            _SERVER = None
        except Exception as exc:
            _ERROR = "%s: %s" % (type(exc).__name__, exc)
            _SERVER = None
            _traceback_to_log()
        return _dump(_status_locked())


def _run_gateway(gateway, args):
    """上游的 `_serve_forever` 会阻塞到被关停；放线程里跑，出错记日志不抛出。"""
    try:
        gateway._serve_forever(args)
    except SystemExit as exc:
        _log_line("[container] gateway thread SystemExit: %r" % (exc.code,))
        return
    except Exception as exc:
        _log_line("[container] gateway thread exception: %s: %s" % (
            type(exc).__name__, exc))
        _traceback_to_log()


class _Listener:
    """把上游的 blocking 运行器包装成 start()/stop() 认识的句柄。

    `_server` 是 `_serve_forever` 的 manager（Python 或 hybrid supervisor）；
    关停走它自己的入口（内部 listener.shutdown / supervisor.shutdown），
    不假设它是 socketserver。
    """

    def __init__(self, gateway, args):
        self.gateway = gateway
        self.args = args
        self.active = True

    def shutdown(self):
        self.active = False
        mgr = getattr(self.gateway, "_GATEWAY_MANAGER", None)
        if mgr is not None:
            try:
                state = getattr(mgr, "state", "")
                if state in ("running", "draining"):
                    mgr.drain()
                else:
                    listener = getattr(mgr, "listener", None)
                    if listener is not None:
                        listener.shutdown()
                        listener.server_close()
            except Exception:
                pass
        sup = getattr(self.gateway, "_HYBRID_SUPERVISOR", None)
        if sup is not None:
            try:
                sup.shutdown()
            except Exception:
                pass

    def serve_forever(self):
        # 只为兼容旧调用方式；真正在跑的是 _run_gateway 线程。
        return

    def server_close(self):
        self.shutdown()


def _gateway_listener(gateway):
    """当前 listener：Python 的 GatewayServer 或 hybrid 的内部服务器。

    hybrid 模式下 manager.listener 就是内部 Python HTTP 服务器（Go 拥有
    public socket），所以只在它已被 attach 后返回；启动握手期间为 None。
    """
    mgr = getattr(gateway, "_GATEWAY_MANAGER", None)
    if mgr is None:
        return None
    return getattr(mgr, "listener", None)


def _gateway_port_open(host, port):
    """public 端口是否能连上：兼容没有 manager 的旧版网关。

    新版 `_serve_forever` 会创建 manager，listener 在 attach 后非 None；
    旧版（如 v2.5.2）的 `_serve_forever` 直接帮 GatewayServer、没有 manager，
    这时改看 public 端口是否已在监听。
    """
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    try:
        with __import__("socket").socket(__import__("socket").AF_INET,
                                          __import__("socket").SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            return sock.connect_ex((probe_host, int(port))) == 0
    except Exception:
        return False


def _log_line(text):
    try:
        with open(os.path.join(_LOGS, LOG_NAME), "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    except Exception:
        pass


def _listen_error(exc, port):
    """把 bind 失败翻译成用户能照着做的一句话。

    手机上最常见的不是权限问题，而是**同一个端口上已经有一份网关**：比如用户
    在 Termux 里也跑着同一份网关脚本，或者上一次的进程没退干净。这时网关自己起不来，
    但 `127.0.0.1:<port>` 仍然是通的（通的是别人的进程），界面若不看这里的
    error，就会显示「运行中」并把别人的面板当成自己的——所以这条错误必须说清楚。
    """
    busy = getattr(exc, "errno", None) in (98, 48, 10048) or "in use" in str(exc).lower()
    if busy:
        return ("端口 %d 已被占用：这台手机上可能还有另一份网关在跑（例如 Termux 里"
                "的脚本），或上一次没有正常退出。到菜单「端口设置」换一个端口再启动，"
                "或先关掉占用的那一份。" % int(port))
    return "监听 %d 端口失败：%s" % (int(port), exc)


def _traceback_to_log():
    try:
        with open(os.path.join(_LOGS, LOG_NAME), "a", encoding="utf-8") as fh:
            fh.write("\n[container] gateway bootstrap failed\n" + traceback.format_exc() + "\n")
    except Exception:
        pass


def stop(project, data):
    global _SERVER, _THREAD
    with _STATE_LOCK:
        server, thread = _SERVER, _THREAD
        _SERVER = _THREAD = None
    if server is not None:
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass
    if thread is not None and thread.is_alive():
        thread.join(timeout=5)
    try:
        with _STATE_LOCK:
            return _dump(_status_locked())
    except Exception as exc:
        return _fail(exc)


def log_tail(project, data, lines):
    try:
        path = os.path.join(_LOGS, LOG_NAME) if _LOGS else ""
        if not path or not os.path.exists(path):
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data_lines = fh.readlines()
        return "".join(data_lines[-max(1, int(lines)):])
    except Exception as exc:
        return "日志不可用: %s" % exc


def describe(project):
    try:
        return _dump(project_info(project))
    except Exception as exc:
        return _fail(exc)


def loaded():
    """进程里是否还留着网关本体（`wb_proxy` 在 sys.modules 里）。

    正常路径上它总是 False：install() 成功时已经把旧项目 import 进来的模块摘掉，
    所以外壳不需要重启进程，直接重新 start() 就会加载新版本。留这个接口是为了
    诊断——真机上如果它返回 True 而版本号没变，说明某次 install 没走 purge。
    """
    return _dump({"ok": True, "loaded": "wb_proxy" in sys.modules})


def _dump(payload):
    return json.dumps(payload, ensure_ascii=False)


def _fail(exc):
    return _dump({"ok": False, "running": False,
                  "error": "%s: %s" % (type(exc).__name__, exc)})
