"""把本仓库的 Android 适配补丁重新施加到同步来的上游 gateway/ 上。

`upstream-go-watch.yml` 用 GitHub API 比较上游 `gateway/**` 并拉取上游
`gateway/` 目录覆盖本仓库的那份（`cmd/`、`internal/`、`go.mod`）。上游没有
android 构建目标，所以每次同步后都要重新补上这三处本地适配：

  1. `cmd/wb-gateway/disk_lock_unix.go`：build tag 要包含 `android`
     （否则 `GOOS=android` 编译时缺 `openDiskGatewayLock` 定义；flock 在
     Android 上可用）。
  2. `cmd/wb-gateway/launcher_nonandroid.go`（由上游 `launcher_unix.go` 改名
     而来）：tag 改成 `(linux || darwin) && !android`。Go 对 GOOS=android 会
     同时满足 `linux` 约束，不排除 android 就会和 `launcher_android.go` 冲突。
  3. `cmd/wb-gateway/launcher_android.go`：Android 上不能 `execLauncher`
     （W^X），提供一个返回可读错误的桩。
  4. `cmd/wb-gateway/main.go`：加 `var goBuildRef = "local"`，CI 用
     `-X main.goBuildRef=<sha>` 注入；二进制里能查到这个标记。

全部操作幂等：上游哪天自己补了这些文件，脚本不会重复改。

用法（仓库根）：
    python scripts/patch_gateway_android.py
"""
import io
import os
import sys

ANDROID_LAUNCHER = """//go:build android

package main

// Android 上不能 execLauncher（W^X），提供桩函数。
import "errors"

func execLauncher(args []string) error {
	_ = args
	return errors.New("restart via launcher is not supported on Android")
}
"""

NONANDROID_LAUNCHER = """//go:build (linux || darwin) && !android

package main

import (
\t"os"
\t"syscall"
)

// execLauncher 只在非 Android 的 Unix 上做 exec 重启。
// Go 对 GOOS=android 会同时满足 linux 约束（Android 基于 Linux），所以这里
// 必须排掉 android，否则会和 launcher_android.go 里的同名函数冲突。
func execLauncher(args []string) error { return syscall.Exec(args[0], args, os.Environ()) }
"""


def main(root="."):
    g = os.path.join(root, "gateway", "cmd", "wb-gateway")
    if not os.path.isdir(g):
        print("error: %s not found" % g, file=sys.stderr)
        return 1

    # 1) disk_lock_unix.go 的 build tag 要含 android。
    lock = os.path.join(g, "disk_lock_unix.go")
    src = io.open(lock, encoding="utf-8").read()
    want = "//go:build linux || darwin || android\n"
    if src.startswith("//go:build linux || darwin\n"):
        src = src.replace("//go:build linux || darwin\n", want, 1)
        io.open(lock, "w", encoding="utf-8", newline="\n").write(src)
        print("patched disk_lock_unix.go build tag -> android")
    elif src.startswith(want):
        print("disk_lock_unix.go build tag already android-aware")
    else:
        print("disk_lock_unix.go: unexpected build tag head, left untouched")

    # 2) launcher_unix.go -> launcher_nonandroid.go（排除 android）。
    unix_launcher = os.path.join(g, "launcher_unix.go")
    nonandroid = os.path.join(g, "launcher_nonandroid.go")
    if os.path.isfile(unix_launcher):
        src = io.open(unix_launcher, encoding="utf-8").read()
        if src.startswith("//go:build linux || darwin\n"):
            io.open(nonandroid, "w", encoding="utf-8", newline="\n").write(
                NONANDROID_LAUNCHER)
            os.remove(unix_launcher)
            print("moved launcher_unix.go -> launcher_nonandroid.go (tag excludes android)")
        else:
            print("launcher_unix.go has an unexpected tag, left untouched")
    elif os.path.isfile(nonandroid):
        print("launcher_nonandroid.go already present")
    else:
        print("no launcher_unix.go / launcher_nonandroid.go found (left as is)")

    # 3) launcher_android.go 桩。
    launcher = os.path.join(g, "launcher_android.go")
    if not os.path.isfile(launcher):
        io.open(launcher, "w", encoding="utf-8", newline="\n").write(
            ANDROID_LAUNCHER)
        print("added launcher_android.go")
    else:
        print("launcher_android.go already present")

    # 4) main.go 的 goBuildRef 变量。
    main_go = os.path.join(g, "main.go")
    msrc = io.open(main_go, encoding="utf-8").read()
    if "var goBuildRef" not in msrc:
        marker = 'const (\n\tversion     = "2.8.5"'
        if marker in msrc:
            msrc = msrc.replace(
                marker, 'var goBuildRef = "local"\n\n' + marker, 1)
        else:
            msrc = msrc.replace(
                "const (\n", 'var goBuildRef = "local"\n\nconst (\n', 1)
        io.open(main_go, "w", encoding="utf-8", newline="\n").write(msrc)
        print("added goBuildRef to main.go")
    else:
        print("main.go already has goBuildRef")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
