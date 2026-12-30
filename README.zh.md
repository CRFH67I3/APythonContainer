# MobileGateway

中文 · [English](README.md)

> **MobileGateway 是 workbuddy2api-hub 网关的移动端宿主。** App 内嵌 CPython 运行时，
> 并随包（arm64）带一份交叉编译的 **Go 数据面网关**；网关的 Python 管理层则在运行时
> 通过 ZIP 导入。仓库里的 `gateway/` 源码只供 CI 编译随包 Go 二进制——Python 网关
> 实现永远不打进 APK。

把一部 Android / iOS 手机变成可以运行外部网关项目的运行时：内嵌 CPython、
前台服务与后台保活、WebView 面板、项目导入与更新、系统深浅色跟随、通知与
实时活动。

## 手机上实际跑什么

| 引擎 | 来自哪里 | 负责什么 |
|---|---|---|
| **Go 数据面**（`libwb_gateway.so`） | CI 用 `gateway/`（上游 `workbuddy2api-hub`）交叉编译，随 **arm64** APK 打包 | `/v1` 请求路由、chat/responses/messages |
| **Python 管理层** | 运行时导入的 ZIP（上游 `workbuddy2api-hub` 仓库） | 面板、账号、用量账本、调度 |

- **arm64** 上 Python 启动器（`wb_hub_env.py`）启动 Go 引擎（`WB_GATEWAY_ENGINE=go`，
  二进制位于 `nativeLibraryDir`）；Go 缺席或失败时自动回退纯 Python 引擎。
- **x64 / armv7** 只随包 Python 引擎（纯 Go 交叉编译只支持 android/arm64；amd64/arm
  需要 cgo 外部链接）。
- 走网关自己的 `_serve_forever` → `wb_gateway_manager` 路径：manager/supervisor 把
  公共端口交给 Go 子进程，面板与账本仍留在 Python。

## 边界

| 仓库里有什么 | 仓库里没有什么 |
|---|---|
| Android Kotlin 外壳 + Chaquopy CPython | 打进入 APK 的网关 Python 实现（`wb_*.py`） |
| iOS Swift 外壳 + Python.framework | 打进入 APK 的面板（`dashboard.html`） |
| 薄运行时、桥接层、解压 / 切指针 / 重启 | 业务数据与账号凭证 |
| `gateway/` Go 源码（供 CI 交叉编译） | 提交进 git 的预编译二进制 |
| 构建脚本、CI、容器测试 | |

容器与网关之间只有一条契约：**一份可识别的 Python 网关 ZIP**。

| 识别标志 | 面板 / 探活 | 手机上怎么跑 |
|---|---|---|
| `wb_proxy.py` + `dashboard.html` | `/` · `/health` | CPython 本地托管，ZIP 可热更新 |

ZIP 来自哪里、里面是什么版本，容器不关心；换网关不需要重装 App。接入契约集中在
`GatewayProfile.kt` / `GatewayProfile.swift`，Python 薄运行时只负责识别。

## Go 数据面与自动构建

- Go 网关源码在 `gateway/`（同步自 `niyouqianma/workbuddy2api-hub`）。CI 用 Go 1.24 以
  `GOOS=android`、`GOARCH=arm64`、`-buildmode=pie` 交叉编译出
  `lib/arm64-v8a/libwb_gateway.so`（ELF PIE，4KB 页对齐），并用 `useLegacyPackaging`
  打包，安装后解到只读的 `nativeLibraryDir` —— Android 10+ 只允许在这里 `exec` 应用
  自有的 ELF。
- 相对上游保留的 Android 适配（每次同步后由 `scripts/patch_gateway_android.py` 重新
  施加）：`disk_lock_unix.go` 的 build tag 加 `android`；`launcher_nonandroid.go` 的 tag
  为 `(linux || darwin) && !android`，另有 `launcher_android.go` 桩提供 `execLauncher`；
  `main.go` 里有 `var goBuildRef`，CI 用 `-X main.goBuildRef=<sha>` 注入来源。
- **上游 Go 变动自动重建**：`upstream-go-watch` 工作流每 6 小时（或手动）轮询
  `niyouqianma/workbuddy2api-hub` 的 `gateway/**`。只有 `gateway/` 有变动才重建：把
  Go 源码同步进本仓库并提交，然后以 `gateway_ref=<上游 sha>` 派发 `mobile-android`。
  基线 commit 存在 `upstream-go-watch-state` artifact 里。上游 `gateway/` 之外的变动
  由运行时 ZIP 热更新覆盖。

## 两个导入入口

1. **自动导入（联网下载）** — 首装界面下方按钮，装好后在右上角菜单叫「自动更新」。
   自动拉取网关项目仓库的最新快照，首选 gh-proxy 镜像，失败依次退到第二个镜像、
   直连。换源改 `GatewayBridge.kt` 的 `REPO` / `BRANCH`。
2. **手动导入（选择压缩包）** — 选一份本地 ZIP，离线可用，也能装任意版本或回退。
   菜单里叫「手动更新」。

导入后解压到 App 沙盒 `filesDir/data/projects/<时间戳>/`，**成功才切指针**，失败时
旧项目继续可用；数据放在独立的 `data/{accounts,usage,catalog,logs}`，覆盖升级不丢
配置。面板地址默认 `http://127.0.0.1:8788/`。iOS 与 Android 同为运行时导入。

## 远程接入

可把容器接到别处已运行的实例：面板、探活与「复制 API 地址」全部指向那台设备，
本机不启动进程、不占前台服务。开关**默认关**。入口在 Android「端口设置」→
「连接外部网关」、iOS 菜单「远程网关接入…」。

## 版本

`mobile/VERSION` 是容器版本的唯一来源，与导入的网关版本彼此独立。
`versionName` = `1.0-yyyyMMdd-HHmmss-AI`（构建时间按 Asia/Shanghai），
`versionCode` 由同一份构建时间算出，越晚构建越大。

产物由 CI 产出，归档在 `mobilegateway-android` / `mobilegateway-ios` 两个工作流的
Artifacts 里，不在本地构建。实现细节见 [`mobile/README.md`](mobile/README.md)。

## 测试

```sh
python tests/run_all.py              # 跑全部 8 个容器套件
```

四条 CI 工作流：`tests`（Python 3.9 / 3.12 / 3.13 × Ubuntu / Windows）、`mobile-android`、
`mobile-ios`，外加 `upstream-go-watch`（Go 变动监视）。加 `WB_LIVE_GATEWAY_CONTAINER=1`
会用真实仓库 ZIP 验证识别。

容器纯度测试会直接翻 APK，断言包里没有 `*.py` / `dashboard.html` / `assets/core/`。
这条边界比功能更容易被悄悄破坏。除 Chaquopy 自带库外，随包的原生二进制只有
`libwb_gateway.so`（arm64）。

## 注意

- 包标识 `com.mobilegateway.host`（原 `com.apythoncontainer.host`）；从旧包名升级必须
  卸载重装。
- iOS 产物是**未签名 IPA**，需自行签名；仓库不含 App 图标。
- 容器不校验导入包的签名或来源，只做路径安全校验（拒绝 `../` 与绝对路径）。
  请自行确认 ZIP 来源。下载来的可执行文件**永远不会**被执行——唯一的可执行文件是
  随 APK 打包的交叉编译 Go 网关。
- 提交规范见 [`CONTRIBUTING.md`](CONTRIBUTING.md)，含面向 AI / 智能体的硬性规则。
