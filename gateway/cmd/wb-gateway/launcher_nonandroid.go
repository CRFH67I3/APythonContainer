//go:build (linux || darwin) && !android

package main

import (
	"os"
	"syscall"
)

// execLauncher 只在非 Android 的 Unix 上做 exec 重启。
// Go 对 GOOS=android 会同时满足 linux 约束（Android 基于 Linux），所以这里
// 必须排掉 android，否则会和 launcher_android.go 里的同名函数冲突。
func execLauncher(args []string) error { return syscall.Exec(args[0], args, os.Environ()) }
