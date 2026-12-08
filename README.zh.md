# APythonContainer

中文 · [English](README.md)

> **本仓库只包含移动端容器外壳，不包含网关源码。**
> 网关实现由用户在 App 内通过「自动导入 / 手动导入」装载。仓库里没有网关源码，
> 也不分发网关二进制；这里只有装载、托管、桥接与展示。

把一部 Android / iOS 手机变成可以运行外部网关项目的运行时：内嵌 CPython、
前台服务与后台保活、WebView 面板、项目导入与更新、系统深浅色跟随、通知与
实时活动。

## 边界

| 仓库里有什么 | 仓库里没有什么 |
|---|---|
| Android Kotlin 外壳 + Chaquopy CPython | 网关 Python 实现（`wb_*.py`） |
| iOS Swift 外壳 + Python.framework | 面板（`dashboard.html`） |
| 薄运行时、桥接层、解压 / 切指针 / 重启 | 业务数据与账号凭证 |
| 构建脚本、CI、容器测试 | 网关二进制 |

容器与网关之间只有一条契约：**一份可识别的 Python 网关 ZIP**。

| 识别标志 | 面板 / 探活 | 手机上怎么跑 |
|---|---|---|
| `wb_proxy.py` + `dashboard.html` | `/` · `/health` | CPython 本地托管，ZIP 可热更新 |

ZIP 来自哪里、里面是什么版本，容器不关心；换网关不需要重装 App。接入契约集中在
`GatewayProfile.kt` / `GatewayProfile.swift`，Python 薄运行时只负责识别。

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

产物由 CI 产出，归档在 `apythoncontainer-android` / `apythoncontainer-ios` 两个工作流的
Artifacts 里，不在本地构建。实现细节见 [`mobile/README.md`](mobile/README.md)。

## 测试

```sh
python tests/run_all.py              # 跑全部 8 个容器套件
```

四条 CI 工作流：`tests`（Python 3.9 / 3.12 / 3.13 × Ubuntu / Windows）、`mobile-android`、
`mobile-ios`。加 `WB_LIVE_GATEWAY_CONTAINER=1` 会用真实仓库 ZIP 验证识别。

容器纯度测试会直接翻 APK，断言包里没有 `*.py` / `dashboard.html` / `assets/core/`。
这条边界比功能更容易被悄悄破坏。

## 注意

- 包标识 `com.apythoncontainer.host`；从旧包名升级必须卸载重装。
- iOS 产物是**未签名 IPA**，需自行签名；仓库不含 App 图标。
- 容器不校验导入包的签名或来源，只做路径安全校验（拒绝 `../` 与绝对路径）。
  请自行确认 ZIP 来源。下载来的可执行文件**永远不会**被执行。
- 提交规范见 [`CONTRIBUTING.md`](CONTRIBUTING.md)，含面向 AI / 智能体的硬性规则。
