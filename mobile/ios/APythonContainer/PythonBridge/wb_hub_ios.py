"""iOS 桥接层：Swift → 这里 → 共享运行时。

与 Android 侧 `wb_hub_android.py` 一一对应：只做路径转换与 JSON 序列化，
业务逻辑全部留在导入项目的 `wb_mobile_runtime` / `wb_proxy` 里；容器侧只做
路径转换与 JSON 序列化，不含任何网关实现。
"""

import json
import os
import sys

_ready = False

#: faulthandler 的输出流必须活到进程结束，否则会写进已关闭的文件。
_fault_fh = None

#: 网关离不开的二进制扩展。iOS 上它们全在标准库的 lib-dynload 里，必须以
#: `Frameworks/<名字>.framework` 的形式存在才能被 dlopen。打包时漏掉这一步的
#: 表现是 `hashlib has no attribute 'sha1'`——报在启动第一步，日志也还没建好，
#: 排查成本极高。这里提前探测，把「缺什么、该怎么修」直接写进错误信息。
_CRITICAL_EXTENSIONS = ("_sha1", "_hashlib", "_socket", "_ssl", "_json", "zlib")


def _missing_extensions():
    missing = []
    for name in _CRITICAL_EXTENSIONS:
        try:
            __import__(name)
        except Exception:
            missing.append(name)
    return missing


def _runtime(core, data):
    global _ready
    if core and core not in sys.path:
        sys.path.insert(0, core)
    import wb_mobile_runtime as runtime
    if not _ready:
        runtime.configure(home=data, core=core,
                          logs=os.path.join(data, "logs"))
        _ready = True
    _arm_faulthandler(data)
    return runtime


def sync_path(raw):
    """把一组目录前置到 `sys.path`（幂等），供 Swift 侧在解释器已初始化后调用。

    为什么需要它：解释器只能 `Py_Initialize` 一次，而**首次安装**时项目目录
    还不存在——那时 `PYTHONPATH` 里只有包内 `app/`。装好之后如果不把新目录补进
    `sys.path`，当前进程就 import 不到 `wb_proxy`（表现为「找不到 wb_proxy.py」，
    用户以为安装失败）。这里只调路径、不重载已加载模块：iOS 的策略仍是「新代码
    下次启动生效」，本函数只保证本进程能找到新目录。
    """
    payload = _payload(raw)
    paths = payload.get("paths") or []
    for path in reversed([p for p in paths if p]):
        while path in sys.path:
            sys.path.remove(path)
        sys.path.insert(0, path)
    import importlib
    importlib.invalidate_caches()
    return {"ok": True, "paths": list(paths)}


def _arm_faulthandler(data):
    """把解释器级崩溃（段错误、abort、栈溢出）写到单独的日志文件。

    设备上解释器挂掉时系统只留一句「App 闪退了」，看不到死在哪一行；
    `faulthandler` 会把出事的 Python 栈直接落盘。只装一次，失败也不影响启动：
    这是诊断手段，不是功能。
    """
    global _fault_fh
    if _fault_fh is not None:
        return
    try:
        import faulthandler
        logs = os.path.join(data, "logs")
        os.makedirs(logs, exist_ok=True)
        _fault_fh = open(os.path.join(logs, "faulthandler.log"), "a", buffering=1)
        faulthandler.enable(file=_fault_fh, all_threads=True)
    except Exception:
        _fault_fh = None


def _payload(raw):
    try:
        return json.loads(raw or "{}")
    except Exception:
        return {}


def _wrap(action):
    def run():
        return action()
    try:
        return json.dumps(run(), ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "running": False,
                           "error": "%s: %s" % (type(exc).__name__, exc)},
                          ensure_ascii=False)


def start(raw):
    payload = _payload(raw)

    def action():
        missing = _missing_extensions()
        if missing:
            raise RuntimeError(
                "包内缺少 Python 二进制扩展（%s）。这是打包问题，不是账号或配置问题："
                "iOS 包没有把标准库 lib-dynload 里的 .so 转成 Frameworks/*.framework，"
                "请用 mobile/ios 下的最新构建脚本重新出包。"
                % "、".join(missing)
            )
        runtime = _runtime(payload.get("core", ""), payload.get("data", ""))
        return runtime.start(port=int(payload.get("port", 8788)),
                             lan=bool(payload.get("lan", False)))
    return _wrap(action)


def stop(raw):
    payload = _payload(raw)

    def action():
        return _runtime(payload.get("core", ""), payload.get("data", "")).stop()
    return _wrap(action)


def status(raw):
    payload = _payload(raw)

    def action():
        return _runtime(payload.get("core", ""), payload.get("data", "")).status()
    return _wrap(action)


def log_tail(raw):
    payload = _payload(raw)
    try:
        return _runtime(payload.get("core", ""), payload.get("data", "")) \
            .log_tail(int(payload.get("lines", 300)))
    except Exception as exc:
        return "日志不可用: %s" % exc


# --------------------------------------------------------------------------
# 项目导入（与 Android 的 wb_hub_env 对齐）
#
# iOS 是「构建时注入」起家的，但那样每换一次网关就要重装 App。这里补上与
# Android 相同的运行时导入：把用户选的 ZIP 解到沙盒 `data/projects/<时间戳>/`，
# 再把该目录插到 sys.path 最前面。包内 `app/` 只剩桥接层，不含任何网关源码。
#
# 与 Android 的一处差异：Android 更新后能在同一进程里换代码（摘 sys.modules），
# iOS 不摘——解压成功即视为「下次启动生效」，切换后由 Swift 侧提示重开 App。
# 这样不会在运行中的解释器里留下半新半旧的模块。
# --------------------------------------------------------------------------
MARKER = "wb_proxy.py"
PANEL = "dashboard.html"
#: 新版源码布局（v2.9.x 起）：Python 在 `backend/`，面板在 `frontend/`。
BACKEND_DIR = "backend"
FRONTEND_DIR = "frontend"
KIND_PYTHON = "python"
DEFAULT_PORT_PYTHON = 8788


def _projects_dir(data):
    path = os.path.join(data, "projects")
    os.makedirs(path, exist_ok=True)
    return path


def _layout(root):
    """认出一个目录属于哪种网关项目布局；不是项目根就返回 None。

    与 Android `wb_hub_env._layout`、共享 `wb_mobile_runtime.layout_of` 同义：
    旧布局的 `wb_proxy.py` 在仓库根，新布局在 `backend/`、面板在 `frontend/`。
    """
    if not root or not os.path.isdir(root):
        return None
    if os.path.isfile(os.path.join(root, MARKER)):
        return {"root": root, "backend": root, "frontend": root}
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
    """在解压目录里找项目根（GitHub 的 ZIP 会多套一层 `<repo>-main/`）。"""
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


def _safe_members(zf):
    """拒绝绝对路径与 ../，跳过 __MACOSX。"""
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


def project_info(root):
    """读项目版本，顺带自检面板。"""
    root = os.path.abspath(root or "")
    layout = _layout(root)
    if not layout:
        return {"ok": False,
                "error": "目录里没有 %s（也没有 %s/%s），看起来不是 Python 网关项目"
                         % (MARKER, BACKEND_DIR, MARKER)}
    version = ""
    entry = os.path.join(layout["backend"], MARKER)
    try:
        import re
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
    try:
        files = len(os.listdir(root))
    except OSError:
        files = 0
    return {
        "ok": True,
        "root": root,
        "kind": KIND_PYTHON,
        "version": version,
        "has_panel": os.path.isfile(os.path.join(layout["frontend"], PANEL)),
        "files": files,
        "default_port": DEFAULT_PORT_PYTHON,
    }


def install(raw):
    """把 ZIP 解到 data/projects/<时间戳>/，返回项目根与版本。

    与 Android 一样：每次导入解到新目录，成功才由外壳切换指针；中途失败时
    旧项目仍在，不会两头落空。
    """
    payload = _payload(raw)
    zip_path = payload.get("zip", "")
    data = payload.get("data", "")

    def action():
        import shutil
        import time
        import zipfile

        zip_path_local = os.path.abspath(zip_path or "")
        if not os.path.isfile(zip_path_local):
            return {"ok": False, "error": "压缩包不存在：%s" % zip_path_local}
        projects = _projects_dir(data)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest = os.path.join(projects, stamp)
        suffix = 0
        while os.path.exists(dest):
            suffix += 1
            dest = os.path.join(projects, "%s-%d" % (stamp, suffix))
        os.makedirs(dest, exist_ok=True)

        count = 0
        total = 0
        try:
            with zipfile.ZipFile(zip_path_local) as zf:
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
                    "error": "压缩包里没有可识别的 Python 网关项目（需要 %s）"
                             % MARKER}
        info = project_info(root)
        if not info.get("ok"):
            shutil.rmtree(dest, ignore_errors=True)
            return info
        info.update({"dest": dest, "files_extracted": count, "bytes": total,
                     "imported_at": __import__("time").time()})
        return info

    return _wrap(action)


def describe(raw):
    payload = _payload(raw)
    return _wrap(lambda: project_info(payload.get("core", "")))

