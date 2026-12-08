# 变更记录 · APythonContainer（容器）

中文 · [English](CHANGELOG.md)

本文件只记录**容器仓库本身**的变更。网关实现、面板与协议行为属于外部项目，
不在本仓库。

## 未发布 / Unreleased

### 自动导入的默认源换到当前仓库

原先写死的源已从 GitHub 消失（三个下载地址实测全部 404），首装「自动导入」与
菜单「自动更新」都拉不到包，用户只能手动下载 ZIP 导入。默认源改为当前维护的
上游仓库 `main` 分支；下载顺序不变，仍以 gh-proxy 镜像优先、直连 github.com 兜底。

- **Android**：`GatewayBridge.REPO` 改为新仓库，`BRANCH` 仍为 `main`；
  `PROJECT_ZIP_URLS` 的三个地址随之更新，镜像优先级与重定向/魔数校验未改。
- **iOS**：`sync-core.sh` 的 `CORE_ZIP_URL` 默认值同步换源，
  `GATEWAY_CORE_ZIP_URL` / `GATEWAY_CORE_ZIP` 两个覆盖手段保持原样。
- **契约未变**：识别标志仍是 `wb_proxy.py` + `dashboard.html`，数据目录、面板
  路径 `/`、探活 `GET /health` 与 `accounts`/`accounts_ready` 字段一律不动；
  实测 `install → start → /health → /` 全链路通过。
- **测试**：`_test_android_auto_import.py`、`_test_gateway_container.py` 里的
  仓库断言同步更新；套件数仍为 8。

### 仓库历史重置

容器早期曾包含网关源码，后来收敛为纯外壳。这段历史已无意义且夹带旧项目引用，
现重建为单一提交，仓库只保留当前外壳的最终状态。

### 新增「在浏览器中打开」

原菜单里只有「复制 API 地址」，想看面板只能留在 App 内。新增「在浏览器中打开」：
用系统浏览器打网关面板地址，方便在电脑上对照调试或另开窗口同时看面板。

- **地址同源**：复用 GatewayProfile.panelBase，本机是 127.0.0.1:<实际端口>
  （含端口顺延后的真实端口），远程接入时指向那台设备。
- **不带 ?sysdark=**：那是给 App 内 WebView 跟随系统深浅用的；浏览器自己有
  prefers-color-scheme，硬塞反而会锁死。
- **不崩**：没装浏览器（或默认浏览器被禁用）时 ActivityNotFoundException /
  SecurityException 都会被捕获，弹提示而不是闪退。
- **测试**：_test_android_auto_import.py 新增 	est_open_in_browser_entry。

### 顶部地址可点开浏览器、关于页显示仓库地址、面板支持双指缩放

- **顶部状态栏**：那行「运行中 · 127.0.0.1:8788 · 账号 x/y」变成可点，点开即用
  系统浏览器打开同一地址；和菜单「在浏览器中打开」共用 `openUrl()` 一套异常兜底。
  只在网关真的在跑时可点——`render()` 每轮先复位，避免停掉后点开一个连不上的页面。
- **关于与项目信息**：新增「仓库地址」，用 `ClickableSpan` 包成链接（`setMessage`
  只画纯文本，链接点不动），点击走系统浏览器。未用 `URLSpan`：它会自己发
  `ACTION_VIEW`，绕过本 App 的统一兜底。
- **面板缩放**：WebView 开 `setSupportZoom` + `builtInZoomControls`，支持双指捏合/
  外拉；`displayZoomControls = false` 关掉会盖住面板右下角的 +/- 浮层。
- **测试**：`_test_android_auto_import.py` 新增 3 例（顶部地址、关于页仓库链接、缩放开关）。

### 新增 armeabi-v7a 产物、修复 iOS CFBundleVersion 格式

- **armv7**：新增 `armv7` flavor（`armeabi-v7a`）。Chaquopy 只对 Python 3.11 及更早
  提供 32 位解释器，因此该 flavor 单独用 Python 3.11（`libpython3.11.so`），
  arm64 / x64 仍是 3.13。CI 同时安装 3.11 与 3.13 两个构建机解释器。
- **iOS CFBundleVersion**：此前直接用 14 位 `yyyyMMddHHmmss`，不满足 Apple
  「1~3 段点分整数、每段 ≤255」的格式要求，部分签名工具会报出与真实原因无关的
  「找不到 Payload」。现改为 `yyyyMMdd.DDD.SLOT` 三段式，单调递增且合规。
- **IPA 打包硬化**：`zip -qryX`（去额外属性/uid、保留符号链接），并在构建期用
  Python 校验「所有条目都在 Payload/ 下、首条是 Payload/、存在 .app」，
  结构不对直接判红。
- **iOS 包体**：标准库复制后剥离 `test/`、`idlelib`、`tkinter` 等永远用不到
  的大块内容与 `__pycache__`。
- **Release**：新增 `.github/workflows/release.yml`，打 `v*` tag 后汇总两端产物
  发 Release（此前两个构建都在等一个并不存在的 draft，会白等 30 分钟）。
