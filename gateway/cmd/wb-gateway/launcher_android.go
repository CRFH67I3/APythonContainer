//go:build android

package main

// Android 上不能 execLauncher（W^X），提供桩函数。
import "errors"

func execLauncher(args []string) error {
	_ = args
	return errors.New("restart via launcher is not supported on Android")
}
