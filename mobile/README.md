# Mobile Containers (iOS / Android)

English · [中文](README.zh.md)

> **This repository contains only the containers, not the gateway source.** The gateway
> implementation (`wb_*.py` / `dashboard.html`, and other business implementations) belongs to
> an external project: on Android the Python-type project is imported on first install,
> on iOS the Python-type project is injected from an external ZIP at build time. The repository
> contains no gateway source or binaries, and it does not distribute gateway packages.

The container does exactly three things: **load** (project ZIP → app sandbox), **host** (embedded
CPython starts the Python gateway, foreground service / background keep-alive), and **display**
(WebView panel, notifications, Live Activities).

Android uses **runtime import** of Python-type projects: the APK contains only the CPython runtime
and the thin runtime, and the two entries on the first-install screen install an external gateway
project into the sandbox (see "Android's container mode"). iOS uses **build-time injection** of
Python-type projects: `sync-core.sh` pulls the core from an external project ZIP into the bundle,
which then ships with the app; there is no runtime import UI. The container only accepts
Python-type projects.

> **How this was built: Vibe Coding**
>
> Every line of code under `mobile/` — the Kotlin shell, the Swift shell, `wb_mobile_runtime.py`,
> the Gradle / XcodeGen project descriptions, the build scripts and the CI workflows — is a
> product of **Vibe Coding**: requirements described in conversation, generated directly by AI
> and iterated on repeatedly, with almost no line-by-line human review.
> It is therefore **experimental code**: both platforms build and the main paths run on devices,
> but exception branches, edge cases and long-term maintainability have not been through human
> review. Evaluate it yourself before using it in production or distributing it.

```
mobile/
├── shared/
│   └── wb_mobile_runtime.py     # iOS launcher: sandbox directories, core sync, certificates, start/stop/status
├── android/                     # Kotlin shell + Chaquopy (embedded CPython 3.13)
│   ├── app/src/main/
│   │   ├── java/com/apythoncontainer/host/
│   │   │   ├── HubApp.kt            # Application: initializes CPython
│   │   │   ├── GatewayBridge.kt     # Kotlin ⇄ Python channel, project unzip and pointer, auto download
│   │   │   ├── GatewayProfile.kt    # Integration contract: paths / fields / remote address
│   │   │   ├── GatewayService.kt    # Foreground service + persistent notification (including port fallback)
│   │   │   ├── MainActivity.kt      # WebView loads the panel + native menu
│   │   │   └── Prefs.kt             # Port / LAN / autostart / current project
│   │   └── python/wb_hub_env.py     # Container runtime: unzip ZIP, find project root, host the gateway
│   └── app/build.gradle.kts         # Version number read from mobile/VERSION; does not bundle the gateway core
└── ios/                         # Swift shell + embedded Python.framework
    ├── project.yml                  # XcodeGen project description
    ├── scripts/sync-core.sh         # Pull the external Python core + lay out the stdlib + install certifi
    ├── scripts/install-python.sh    # Post-build: convert lib-dynload .so files to Frameworks/*.framework
    ├── APythonContainer/Sources/
    │   ├── PyBridge.swift           # CPython C API bridge (GIL, PYTHONHOME/PYTHONPATH)
    │   ├── RootViewController.swift  # WKWebView panel + yielding on foreground/background
    │   ├── BackgroundKeepAlive.swift # iOS 26 continuous background task (BGContinuedProcessingTask)
    │   ├── LiveActivityController.swift  # Lock screen/Dynamic Island Live Activity (ActivityKit)
    │   ├── BackgroundSettingsViewController.swift  # Three "Background Keep-Alive" switches
    │   ├── CorePaths.swift          # Sandbox paths / shell switches (including remote access, port fallback) / LAN address
    │   ├── GatewayProfile.swift     # Integration contract aligned with Android
    │   ├── APythonContainer-Bridging-Header.h  # #include <Python/Python.h>
    │   └── AppDelegate.swift
    ├── Shared/GatewayActivityAttributes.swift  # Activity definition shared by the main app and the Widget
    ├── APythonContainerWidget/          # Widget Extension: lock screen/Dynamic Island views for the Live Activity
    ├── APythonContainer/PythonBridge/wb_hub_ios.py
    └── APythonContainer/Resources/       # Generated at build time (not committed)
        ├── app/                      # Core code + bridge layer + certifi → PYTHONPATH
        └── python/lib/python3.13/    # CPython standard library → PYTHONHOME
```

## Why "embedded Python" instead of a rewrite

The gateway that gets loaded is a pure standard-library Python project, but it **is not in this
repository**. The container neither rewrites it nor bundles its source; it just embeds CPython so
the project runs as-is: swapping gateways only means swapping a ZIP, no shell changes are needed,
and there is no long-term drift between two implementations.

- Android: Chaquopy 16.1 + CPython 3.13 (`libpython3.13.so` + OpenSSL + sqlite3);
- iOS: BeeWare [python-app-support](https://github.com/beeware/Python-Apple-support)
  `Python.xcframework`, embedded in the bundle as `Python.framework`.

The in-bundle layout follows the CPython official [Using Python on iOS](https://docs.python.org/3/using/ios.html)
`install_python` conventions, and **this shape cannot be changed**:

| In-bundle path | Contents | Purpose |
|---|---|---|
| `app/` | `wb_*.py`, `dashboard.html`, `wb_hub_ios.py`, `certifi/` | `PYTHONPATH` |
| `python/lib/python3.13/` (including `lib-dynload`) | CPython standard library | `PYTHONHOME` |
| `Frameworks/_sha1.framework` and 67 others, 68 in total | Binary extensions of the standard library (`_hashlib`, `_socket`, `_ssl`, etc.) | `dlopen` inside the app |
| `Frameworks/Python.framework` | The interpreter itself (XCFramework slice) | Link + embed |

The standard library must sit at the `python/lib/pythonX.Y` level: CPython's getpath treats
`PYTHONHOME` as the prefix and only recognizes `prefix/lib/pythonX.Y`. If it is flattened under
`Resources/python`, the interpreter starts, but any import fails with
`No module named 'encodings'`.

**Binary extensions must be converted to frameworks**. iOS does not allow executable binaries
outside `Frameworks/` in an app bundle; the `.so` files in `lib-dynload` will not be signed even if
copied in, and `dlopen` always fails. The symptom is an immediate failure at startup with
`AttributeError: module 'hashlib' has no attribute 'sha1'` — CPython's hashlib goes through either
`_hashlib` or `_sha1`, both extension modules; `_socket` / `_ssl` / `_json` are broken the same
way, and the gateway cannot even listen on a port. So `install-python.sh` moves each `.so` into
`Frameworks/<name>.framework/` after the build, leaves a `.fwork` pointer in the original location,
and leaves an `.origin` in the framework pointing back (the CPython `AppleFrameworkLoader`
convention). These two parts are separate in the support package: `lib/python3.13` contains only
pure Python, the 68 `.so` files live under `ios-arm64/lib-arm64/python3.13/lib-dynload`, and
`sync-core.sh` merges the two.

The panel works the same way: `dashboard.html` is a "same-origin static page + JSON API", so
opening `http://127.0.0.1:8788/` directly in the WebView ports the entire UI and interactions —
new panel features later require no app changes.

## Container contract and remote access

The container only runs Python-type external gateways; the contract is centralized in
`GatewayProfile.kt` (Android) / `GatewayProfile.swift` (iOS):

| Contract | Value |
|---|---|
| Identification marker | `wb_proxy.py` |
| Panel / health check | `/` · `/health` |
| Health fields | `accounts` / `accounts_ready` |
| Default port | 8788 |
| Light/dark | `?sysdark=` + `wb:system-theme` event |

**Why only Python is hosted**: W^X on Android 10+ prohibits executing new artifacts from writable
directories, and iOS only allows running code that is signed into the bundle, so on a device you
can neither compile nor execute native binaries that ship with or are downloaded with the app.
Pure Python hosting is the only form in which "import a ZIP to hot-update" works.

**Remote access** (optional, off by default) is for connecting to an instance already running on a
computer / server. When enabled:

- Android `GatewayService` and iOS's CPython do not start a local process;
  `fetchHealth` / `refreshHealth` hit the remote address;
- The panel address, the copied API address, notifications and the About page all point at the
  remote origin; the log page tells you to look on the gateway side;
- Light/dark: Android in `onConfigurationChanged`, iOS in `traitCollectionDidChange`, dispatch the
  system value to the panel via the `wb:system-theme` event;
- Settings: on Android the remote switch / address in "Port Settings"; on iOS the menu item
  "Remote Gateway Access…".
  The address accepts `127.0.0.1:8788`, LAN IPs and `https://host:port`; if the port is omitted,
  8788 is appended.

**Automatic port fallback when the port is occupied** (off by default; a switch in Android "Port
Settings" / the iOS menu): when enabled, one loopback TCP probe runs before startup; if the
preset port is taken (typically because another gateway is running in Termux), it increments by
+1 and tries up to 10 ports, writes the effective port back to settings, and the status bar, the
panel and "Copy API Address" follow naturally. When disabled, the original behavior remains:
report "port is occupied" directly and let the user handle it manually. On Android this is in
`GatewayService.resolvePort()`, on iOS in `Settings.effectivePort()`.

`tests/_test_gateway_container.py` actually calls `install()` with an isomorphic ZIP (Python
package identification plus version/port), statically compares the paths, fields and ports of all
three sides, and runs the iOS extraction script separately.

## What each platform adapts

| Topic | Android | iOS |
|---|---|---|
| Process survival | Foreground service + persistent notification; the chain stays up when the screen is off / in the background | iOS 26+: continuous background task (`BGContinuedProcessingTask`) keeps the gateway listening in the background; on earlier systems listening stops after the 20-second grace period and resumes automatically on return to the foreground |
| Lock screen/Dynamic Island | — | Optional Live Activity: lock screen card + Dynamic Island, two independent switches |
| Control entry | Notification "Stop", in-app menu (restart gateway / port settings / manual update / auto update / copy API address / open in browser / logs / background keep-alive / about / exit) | In-app menu (including the "Background Keep-Alive" settings page) |
| Panel | System WebView + pull to refresh + pinch to zoom | `WKWebView` |
| Panel JS dialogs | `WebChromeClient` routes `alert/confirm/prompt` to native dialogs; `target=_blank` opens in the same WebView | `WKUIDelegate` provides the same three callbacks |
| Dark mode | The panel's "follow system" takes its value from `?sysdark=` passed in by the shell (see below); the native shell uses `values-night` resources | `WKWebView` follows the system appearance; the system value is also dispatched to the panel via the `wb:system-theme` event |
| Integration contract | `GatewayProfile.kt` + the remote switch / address in settings | `GatewayProfile.swift` + the menu item "Remote Gateway Access…" |
| Storage | `filesDir/data` (accounts/usage/catalog/logs) | `Library/Application Support/data` |
| Cleartext loopback | `network_security_config` allows it globally (remote LAN works too) | ATS exception + `NSAllowsLocalNetworking` + cleartext exception for user-entered addresses |
| HTTPS root certificates | Android system certificate directory (`SSL_CERT_DIR`) | Bundled `certifi` (iOS has no system CA path) |
| LAN access | Binds 0.0.0.0, IP shown in the notification; API Key generated automatically | Same as the left, plus the "Local Network" permission |
| Version number | Gradle reads `mobile/VERSION` | CI reads the same file and injects `MARKETING_VERSION` |

**Why Android's "follow system" needs a separate channel**: a WebView with `targetSdk 33+`
decides `prefers-color-scheme` from **the app theme's `isLightTheme`** ([Android 13 behavior changes](https://developer.android.google.cn/about/versions/13/behavior-changes-13)),
not from the phone's system setting. The shell used to pin `Theme.Material.Light`, so when the
phone switched to dark the WebView still reported `light`, and choosing "follow system" in the
panel was no different from choosing "light". Now both layers line up:

- The shell determines the system light/dark from `uiMode` and appends `?sysdark=1` / `?sysdark=0`
  to the panel address, so the page script reads it before the first frame (and caches it — the
  panel has a `history.replaceState` that rewrites the URL); in a browser that parameter is
  absent, so `prefers-color-scheme` is still used and desktop behavior is unchanged;
- `values-night/` provides dark-tier themes and colors, so status bar icons, the top bar, the
  navigation bar and the WebView's first-frame background all go dark together, and no white strip
  is left at the top of a dark panel.

The Activity is **not recreated** when toggling light/dark (the manifest allows `uiMode`):
recreation would destroy the WebView too, and the panel's login state lives in page memory (not in
cookies) — the user merely switched the phone to dark, and would have to re-enter the password
afterwards. This was observed twice on real devices, and system dark mode is a permanently enabled
setting for many people, not a one-off action. So the theme is swapped in place via
`onConfigurationChanged`: re-apply the native ring of colors (the `@color` values in XML do not
update automatically with the configuration), then dispatch the new value to the page via
`wb:system-theme`, so the page is not reloaded and scroll position and session are preserved.

There is one easy-to-miss detail: after the theme swap, `sysdark` in the URL is still the old
value, so `loadedUrl` must be updated in sync; otherwise the 2.5-second status poll notices
`loadedUrl != panelUrl` and calls `loadUrl` immediately, making the theme swap pointless.

Rotation still goes through recreation (`configChanges` is only `keyboardHidden|uiMode`): without
recreation the WebView keeps the previous pinch zoom and the right-side buttons get clipped in
landscape.

## Android shell and panel share one appearance

The native layer (top bar + overlay) and the panel inside the WebView sit on the same screen: the
status bar is pressed against the panel's top bar, and the overlay covers the panel area directly.
With a separate set of colors on each side it looks like two apps glued together, so the shell's
color resources map directly to the CSS tokens of the panel's new UI (`html[data-ui="next"]`,
which is what you see on the phone); rename or change a value and both sides move together:

| Shell resource | Panel token | Used for |
|---|---|---|
| `@color/page_bg` | `--bg` | Page background, overlay, WebView first-frame background |
| `@color/header_bg` | `--panel` | Top bar, status bar, navigation bar |
| `@color/text_primary` / `@color/text_secondary` | `--fg` / `--dim` | Top bar status, hint text |
| `@color/colorPrimary` | `--accent` | System dialog accent color, primary buttons |

> The panel also has an older `:root` token set (warm beige + terracotta, only effective in the
> old UI). The shell aligns with the next set (cool gray + indigo); do not change colors based on
> `:root`, or they will mismatch on real devices again.

There is only one button component, with two variants: `Hub.Button.Primary` (solid accent) and
`Hub.Button.Secondary` (panel background + 1dp line stroke). Height, minimum width, corner radius
and font size are defined once in `Hub.Button` and `values/dimens.xml`; layouts only write
`style=`, so do not add `android:textSize` / `background` / `textColor` to individual buttons —
the two "gray block + bare text" items on the first-install screen are the result of exactly that.
Also, `Hub.Button` must clear `backgroundTint`: `borderlessButtonStyle` still carries the theme's
`colorButtonNormal`, and failing to clear it tints the self-drawn rounded background solid system
gray.

`tests/_test_android_ui_tokens.py` watches two things at once: whether buttons have diverged in
layouts, and whether the shell colors have drifted from the panel tokens. The panel belongs to an
external project and its files are not in the repository, so this token set is written into the
test as an **explicit contract**; when the external panel changes its theme, update the contract
and `colors.xml` together.

## iOS background keep-alive and Live Activities

In-app menu → "Background Keep-Alive" has three switches, corresponding to three mechanisms:

| Switch | Mechanism | After turning it off |
|---|---|---|
| Continuous background processing | iOS 26's `BGContinuedProcessingTask`: once backgrounded, the system keeps giving the process background time and automatically creates a progress-bearing system card on the lock screen/Dynamic Island (the user can cancel it from the card) | Back to the old behavior: listening stops 20 seconds after backgrounding |
| Lock screen Live Activity | A Live Activity (ActivityKit) started by the app itself; a card on the lock screen shows the port, the number of accounts ready, and the status | Immediately `end(.immediate)`; the whole activity (including the Dynamic Island) disappears |
| Dynamic Island display | The compact/expanded views of the same Live Activity | The Dynamic Island no longer renders content; the lock screen card remains |

A few hard implementation constraints not to trip over when making changes:

- `BGTaskScheduler.register` must be called in `didFinishLaunching`, and the identifier must appear
  in the Info.plist's `BGTaskSchedulerPermittedIdentifiers` (along with `UIBackgroundModes:
  processing`), otherwise registration throws immediately / submission is rejected;
- A continuous background task **request can only be submitted while the app is in the foreground
  and triggered by a user action**. So there are two submission points:
  the moment the switch is turned on (most reliable, the app is definitely in the foreground), and
  `willResignActive` (the user has just switched away, not yet in the background) as a fallback.
  Putting it in `didEnterBackground` always fails; without GPU you need no extra
  entitlement (`Background GPU Access` is only needed when `requiredResources = .gpu`);
- `task.progress` must be reported continuously: staying still for a long time is judged as
  stalled, and the system guides the user to cancel. Here a "1800-second slice, restart another
  slice when it is used up" approach keeps progress monotonically increasing and never reaching
  100% (at 100% the system considers the task complete and reclaims the background time);
- The Live Activity's lock screen and Dynamic Island are **the same activity**, and it can only be
  `request`ed in the foreground. So "lock screen Live Activity" is effectively the master switch,
  and turning it off means `end`; "Dynamic Island display" controls the view through a flag in
  `ContentState`, which avoids needing an App Group (the Widget Extension reads `context.state`
  directly);
- Live Activity views live in the `APythonContainerWidget` app extension, and the main bundle must
  embed the `.appex` into `PlugIns/`, otherwise the card never appears;
- In an unsigned IPA the appex is unsigned too; re-signing with AltStore / Sideloadly handles
  nested bundles as well;
- The main target's deployment version is **iOS 15**, while ActivityKit requires 16.1, so
  `GatewayActivityAttributes` is annotated `@available(iOS 16.1, *)`, and in the controller
  `Activity` / `ContentState` are stored and accessed type-erased as `Any?` (same idea as storing
  `BGContinuedProcessingTask` as `AnyObject`). Writing them as stored properties directly gives
  `'Activity' is only available in iOS 16.1 or newer`. Also, escaping closures of `Task` /
  `DispatchQueue` do **not** inherit the enclosing availability, so `#available` must be checked
  again inside the closure body.

## Android's container mode

The APK is a **runtime environment**, not the gateway itself. Installing a gateway is one thing
only — putting a copy of the repository code in — and the only difference is where the code comes
from, so the menu has just two actions: **Manual Update** (you pick a ZIP) and
**Auto Update** (download the repository `main` over the network). First install and later
upgrades take the same two paths, need no credentials, and have no "import a project first"
prerequisite. The import layer only accepts Python-type ZIPs and starts the gateway with the
CPython inside the sandbox.

**1. Auto update (recommended)**

Open the app and tap "**Auto Update (download over network)**" on the first-install screen (once
installed, use "Auto Update" from the top-right menu). The app automatically pulls the latest
snapshot of the gateway project repository's `main` branch (the gh-proxy mirror first, falling back
to a second mirror on failure, then a direct connection), and once downloaded it goes through
exactly the same unzip / pointer switch / reload flow as a manual update. The overlay shows live
progress such as "Downloading… 42% (1.1 MB)", and on failure reports the failure reason for each
address separately.

> To point at your own repository or branch: change the `REPO` / `BRANCH` constants in
> `GatewayBridge.kt`, and `PROJECT_ZIP_URLS` follows automatically. Both entries and the
> subsequent unzip flow stay the same.

**2. Manual update**

1. In the **gateway project** repository click **Code → Download ZIP**, and send the archive to
   your phone (WeChat / cloud drive / data cable all work);
2. Open the app → tap "Manual Update (choose archive)" (or "Manual Update" in the menu) → select
   the ZIP in the system file picker;
3. The app unzips it to `filesDir/data/projects/<timestamp>/`, finds a recognizable project root
   (by looking for `wb_proxy.py`), reads the version number and default port, then switches the
   pointer;
4. The gateway then starts, and the panel is at `http://127.0.0.1:8788/`.

If a project is already installed, tapping the same entry again means **swapping the code in
place**: unzip to a new directory, and only switch the pointer on success, so the old project keeps
working until the new one is running. This path only checks whether the ZIP has a project root; it
**does not care about the source and requires no credentials** — swapping code has no concept of
identity in itself.

**3. How the two menu items divide the work**

- **Manual update**: installs the package you have. Works offline, and can install any version
  (including rolling back to an older one).
- **Auto update**: fetches the latest code from the repository's `main`. One-tap upgrade, without
  going to GitHub to download first.

Tapping "Auto Update" when no project has ever been installed also counts as an install (only the
wording switches to "install/update"), so it is not turned away with "no project yet".

**4. Remote access and port fallback**

"Port Settings" has two switches: connect to an external gateway (off by default) and port
fallback (off by default). After enabling remote access:

- The foreground service and local CPython gateway are not started, and notifications and logs
  clearly state that the gateway is elsewhere;
- Health checks hit `<address>/health`, and only 200 counts as reachable;
- The WebView loads `<address>/`;
- "Copy API Address" gives `<address>/v1` rather than the local loopback; "Open in Browser" opens
  `<address>/` in the system browser, also pointing at that device; the About page shows the
  current access mode and address.

Turning the remote switch off returns to the local runtime path, and the imported project and
account data are unchanged.

During an update the overlay shows live progress (the panel is still open, so progress must float
above it); after the update the process is **not restarted** — the Python side removes the old
project's modules and directly calls `start()` again, and reloading the panel once shows the new
version. If an update fails the old project is still usable; the overlay is simply dismissed and
only the reason is shown, without blocking the panel.

A few deliberate trade-offs:

- **Data directory separate from project directory**: `filesDir/data/{accounts,usage,catalog,logs}`
  is owned by the app, while projects are unzipped under `data/projects/`. So overwrite-upgrading
  with a new manual ZIP never loses logged-in accounts.
- **Each update unzips to a new directory and only switches the pointer on success**: if unzipping
  is interrupted the old project is still usable, so you never end up with neither.
- **No process restart after an update; code is swapped in place**: on a successful `install()`,
  the modules imported from the previous project are removed from `sys.modules` and the old
  directory is removed from `sys.path`, so the next `start()` genuinely `import`s the new version.
  Why not restart: on Android 10 and later a process that dies on its own can never be started
  again — the system blocks "background activity starts" (real-device log
  `Abort background activity starts from 10237`); ordinary alarms, exact alarms and
  `setAlarmClock` were all tried, and the user just sees the app vanish after an update.
- **ZIP structure is flexible**: GitHub's `repo-branch/` wrapper is detected automatically; a
  package made directly from the repository root is also accepted. A package that is not a Python
  gateway project produces an explicit error and never leaves half a project behind.
- **Validate the ZIP magic number before downloading anything else**: a 200 from a mirror does not
  mean you got a package (rate-limit pages and warning pages are also 200), so check whether the
  first two bytes are `PK`, and otherwise try the next address.
- **No signature/source verification**: what gets imported here is repository code you downloaded
  yourself; the app only does path safety checks (rejecting `../` and absolute paths, skipping
  `__MACOSX`).

**What exactly is in the APK (and how this boundary is guarded)**

The bundle contains only three things: Chaquopy's CPython 3.13 runtime,
`assets/chaquopy/app.imy` (whose only Python module is the thin runtime `wb_hub_env.pyc`), and the
native shell (Kotlin + layouts/strings/icons). There is **no** `wb_*.py`, no `dashboard.html`, no
`assets/core/`, no pip packages at all (`requirements-*.imy` is an empty ZIP), and no native
gateway artifacts. In other words: delete all the gateway source and this APK still installs and
starts, it just stops at "no gateway project imported yet". The gateway implementation comes
entirely from the imported ZIP.

Four gates guard this boundary:

1. `tests/_test_android_container_purity.py` pins it layer by layer: gateway files must not appear
   in the source tree, `src/main/python` may contain only one module and no `.pyc`/`__pycache__`
   leftovers, the thin runtime must not contain business-handling skeletons, Kotlin must not read
   `assets` or use `file://`, and `start()` must be preceded by an imported project; when an APK
   can be found locally it inspects the package directly (`app.imy` contains only
   `wb_hub_env.pyc`, the dependency list is empty, there is no `assets/core`).
2. The `mobile-android` workflow's `Report artifacts` checks each package: the presence of
   `assets/core/`, `.py`/`.pyc`, `dashboard.html` or pip dependencies fails the build.
3. `.gitignore` keeps the `assets/core/` and `jniLibs/` rules as tripwires — if someone does copy
   them back, at least they never reach the repository.
4. There is only one packaging path, `src/main/python`: build scripts do not rewrite
   `sourceSets` / `assets.srcDirs`, and only read `mobile/VERSION` once when computing the version
   number (read, not copied; the first two parts go into the version name, `versionCode` is
   computed from it, and the third part is replaced with the build date).

Automated tests: `python tests/_test_android_auto_import.py` (shell wiring + unzip contract,
offline, takes seconds); adding `WB_LIVE_IMPORT=1` really downloads and unzips from the mirror
once, verifying that the addresses are currently usable and the package structure has not changed.

Real-device end-to-end (taps the real UI, no mocks):

```bash
python mobile/android/tools/e2e_auto_import.py        # needs adb + this package already installed
python mobile/android/tools/e2e_auto_import.py --keep # do not stop the app at the end, for follow-up inspection
```

What it does: confirms both buttons are present on the first-install screen and that "Auto Update"
is below "Manual Update"; taps auto update and waits for the overlay to disappear; confirms from
`/proc/net/tcp`'s uid that "the process listening on that port really is this app" (so someone
else's panel is not mistaken for its own); checks that the status bar shows running, `/health`
returns 200 and the panel has content; then expands the top-right menu, confirms that "Manual
Update" and "Auto Update" are two separate entries and that "Project Info" has been merged into
"About & Project Info" (and that no credential wording appears in the About page), and finally
taps "Auto Update" once more to rerun the download flow, verifying that the gateway is still
listening and `/health` still returns 200 afterwards.

**A port being occupied is common on this phone**: if a `start-wb-proxy.sh` is also running in
Termux, it holds 8788. In that case this app's gateway fails to bind — the status bar directly
shows "Start failed: port 8788 is already in use… use menu 'Port Settings' to pick another port",
and it will not pretend to be running, let alone mistake the Termux panel for its own. When the
end-to-end script hits this, it automatically goes through the app's port settings to switch to
18788 and continues.

> iOS is still in the "bundled core" form; both platforms could later be unified into the container
> mode, but the iOS side would need changes to PyBridge's `PYTHONPATH` and the resource layout, a
> larger surface than Android's, so it has not been switched yet.

## CI

| Workflow | Trigger | Artifacts |
|---|---|---|
| `.github/workflows/tests.yml` | push / PR | 8 container suites, Python 3.9 / 3.12 / 3.13 × Ubuntu / Windows |
| `.github/workflows/mobile-android.yml` | changes under `mobile/**` | `apythoncontainer-android` (one debug + one release each for arm64 / armv7 / x64, 6 APKs in total) |
| `.github/workflows/mobile-ios.yml` | changes under `mobile/**` | `apythoncontainer-ios` (unsigned IPA) |

Both mobile pipelines first run a syntax gate (compiling only the container bridge layer + running
the container contract suites). Android asserts that **the APK contains no gateway source**
(`*.py` / `dashboard.html` / `assets/core/`) and only one ABI's native libraries; iOS asserts that
`app/wb_proxy.py`, `app/dashboard.html`, `python/lib/python3.*/os.py` and
`Frameworks/Python.framework` are all present. The former guards "the container ships no gateway
source", the latter guards "the external core really was injected". The container version is
supplied in one place by `mobile/VERSION`.

### Fixed Android signing

Hosted runners are a fresh VM every time, and without a keystore AGP generates a pair of **random**
keys on the spot, so the certificate differs on every build and builds cannot overwrite each other
(`INSTALL_FAILED_UPDATE_INCOMPATIBLE`). Signature material is not stored in the repository; it is
configured under **Settings → Secrets and variables → Actions** instead:

| Name | Type | Contents |
|---|---|---|
| `WB_ANDROID_KEYSTORE_B64` | Secret | base64 text of the keystore (not binary) |
| `WB_ANDROID_KEYSTORE_PASSWORD` | Secret | keystore password |
| `WB_ANDROID_KEY_ALIAS` | Secret | key alias |
| `WB_ANDROID_KEY_PASSWORD` | Secret | key password (same as the keystore password under PKCS12, may be left empty) |
| `WB_ANDROID_CERT_SHA256` | **Variable** | certificate SHA-256 fingerprint (optional; if set it is verified, and a mismatch fails the build) |

base64 must be text: secret values must be valid UTF-8, and putting raw binary in makes the whole
workflow fail at the startup stage with
`The secret ... is not properly UTF-8 encoded` — jobs are not even created. To generate the base64
and obtain the fingerprint:

```sh
base64 -w0 my.keystore        # on macOS use base64 -i my.keystore | tr -d '\n'
keytool -list -v -keystore my.keystore -alias <alias> -storepass <password> \
  | grep SHA256
```

After restoration the same keystore signs both debug and release, so both kinds of package share
the same signature. Without `WB_ANDROID_KEYSTORE_B64` configured, the workflow only warns and falls
back to random signing (packages still install, but cannot overwrite each other).

## Known limitations

1. **iOS background**: from iOS 26 you can enable **continuous background processing**
   (`BGContinuedProcessingTask`) in "Background Keep-Alive"; once backgrounded the system keeps
   giving the gateway background time and shows a progress card on the lock screen/Dynamic Island.
   The duration is decided by the system based on battery and the number of background tasks, and
   when it expires listening stops and resumes automatically on return to the foreground.
   Below iOS 26 this capability does not exist, and listening still stops after the 20-second
   grace period. For 24×7 uptime use Android.
2. **Account login**: the imported gateway project handles account login itself; the container
   provides no credential import entry; login is completed in the panel via QR-code
   authorization.
3. **Unsigned IPA**: you must sign it yourself; also, the repository has no built-in app icon
   (irrelevant for side-loading, but it must be added for store submission).
4. **Port**: default 8788, changeable in "Port Settings"; changing the port or the LAN switch
   restarts the gateway.
5. **Slow first start**: Android has to download / unzip the external gateway project and
   initialize the gateway (a few seconds to a few tens of seconds), during which the panel shows
   "Starting".
6. **"Exit" in the Android menu**: it stops the gateway and the foreground service together and
   then closes the app (the menu no longer lists "Start/Stop" separately — to stop only the
   gateway use the "Stop" button in the notification, and to start again reopen the app and tap
   "Start Gateway" on the overlay).
7. **Port occupied**: when the default 8788 is taken by another service the gateway reports "port
   is occupied" and stops there; you can change the port manually, or turn on "automatic fallback
   when the port is occupied" in both platforms' switches (+1 increment probing, up to 10 ports).
   To connect to an instance on a computer / server, use "Remote Access".
8. **Screen rotation recreates the UI (Android)**: the manifest only allows
   `keyboardHidden|uiMode`, so the Activity is recreated on rotation.
   When `orientation|screenSize` is allowed the Activity is not recreated, and the WebView keeps
   the previous page zoom, pushing about 12% of the right-side buttons in landscape (close
   gateway, change password, add API Key) off screen; measured behavior shows `reload()` cannot
   clear that zoom, and only a newly created WebView recomputes it for the new viewport. The
   gateway runs in the foreground service, so UI recreation does not affect listening; the panel
   restores its tab from the URL's `?tab=`, and the login state in cookies is unaffected.
