//go:build android

package main

// Android 上不能 execLauncher：GOOS=android 虽然可以编译 syscall.Exec，
// 但 Android 10+ 的 W^X 不允许执行来自可写目录的二进制，运行时必然失败。
// 这里显式返回一个可读的错误，让上层（autonomous 的 `pythonSwitch`）走
// 「回去用 Python 引擎」而不是抛一个难懂的 EACCES。
//
// 之所以单独一个文件而不是改 launcher_unix.go：后者的 build tag 是
// `linux || darwin`，把 android 加进去也会把 syscall.Exec 一起带进来——
// 那在 Android 上虽然能编过，却是一条注定失败的路。

import "errors"

func execLauncher(args []string) error {
	_ = args
	return errors.New("restart via launcher is not supported on Android")
}
