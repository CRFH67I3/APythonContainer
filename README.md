# APythonContainer

English · [中文](README.zh.md)

> **This repository contains only the mobile container shell, not the gateway source code.**
> The gateway implementation is loaded by the user inside the app via "Auto Import / Manual Import".
> The repository has no gateway source code and does not distribute gateway binaries;
> it only covers loading, hosting, bridging and presentation.

Turn an Android / iOS phone into a runtime that can run an external gateway project: embedded
CPython, a foreground service with background keep-alive, a WebView panel, project import and
update, system light/dark mode following, notifications and Live Activities.

## Boundaries

| What the repository has | What the repository does not have |
|---|---|
| Android Kotlin shell + Chaquopy CPython | Gateway Python implementation (`wb_*.py`) |
| iOS Swift shell + Python.framework | Panel (`dashboard.html`) |
| Thin runtime, bridge layer, unzip / pointer switch / restart | Business data and account credentials |
| Build scripts, CI, container tests | Gateway binary |

There is exactly one contract between the container and the gateway: **a recognizable Python gateway ZIP**.

| Recognition marker | Panel / health check | How it runs on the phone |
|---|---|---|
| `wb_proxy.py` + `dashboard.html` | `/` · `/health` | Hosted locally by CPython, the ZIP supports hot updates |

The container does not care where the ZIP comes from or which version it contains; switching
gateways does not require reinstalling the app. The integration contract is centralized in
`GatewayProfile.kt` / `GatewayProfile.swift`, and the thin Python runtime is only responsible for recognition.

## Two import entry points

1. **Auto Import (download from the network)** — the button at the bottom of the first-install screen; after installation it is called
   "Auto Update" in the top-right menu. It automatically fetches the latest snapshot of the gateway project repository,
   preferring the gh-proxy mirror, then falling back to a second mirror on failure, and finally
   a direct connection. To change the source, edit `REPO` / `BRANCH` in `GatewayBridge.kt`.
2. **Manual Import (choose an archive)** — pick a local ZIP; it works offline and can also install any version or perform a rollback.
   It is called "Manual Update" in the menu.

After import, the archive is unzipped into the app sandbox `filesDir/data/projects/<timestamp>/`, and **the pointer is only switched on success**;
on failure the old project remains usable. Data lives in a separate `data/{accounts,usage,catalog,logs}`, so
overwrite upgrades do not lose configuration. The default panel address is `http://127.0.0.1:8788/`. iOS and Android both import at runtime.

## Remote Access

The container can be connected to an instance already running elsewhere: the panel, health check and "Copy API Address" all point to that device,
and the local device starts no process and occupies no foreground service. The switch is **off by default**. The entry point is
"Port Settings" → "Connect External Gateway" on Android, and the "Remote Gateway Access…" menu item on iOS.

## Version

`mobile/VERSION` is the single source of truth for the container version and is independent of the imported gateway version.
`versionName` = `1.0-yyyyMMdd-HHmmss-AI` (build time in Asia/Shanghai),
and `versionCode` is computed from the same build time, so later builds get larger values.

Artifacts are produced by CI and archived under the Artifacts of the two workflows `apythoncontainer-android` / `apythoncontainer-ios`;
they are not built locally. See [`mobile/README.md`](mobile/README.md) for implementation details.

## Testing

```sh
python tests/run_all.py              # run all 8 container suites
```

Four CI workflows: `tests` (Python 3.9 / 3.12 / 3.13 × Ubuntu / Windows), `mobile-android`,
`mobile-ios`. Adding `WB_LIVE_GATEWAY_CONTAINER=1` verifies recognition using a real repository ZIP.

The container purity test inspects the APK directly and asserts that the package contains no `*.py` / `dashboard.html` / `assets/core/`.
This boundary is easier to break silently than any feature.

## Notes

- Package identifier `com.apythoncontainer.host`; upgrading from the old package name requires an uninstall and reinstall.
- The iOS artifact is an **unsigned IPA** and must be signed by yourself; the repository contains no app icon.
- The container does not verify the signature or origin of imported packages; it only performs path safety checks (rejecting `../` and absolute paths).
  Please confirm the ZIP source yourself. Downloaded executables are **never** executed.
- See [`CONTRIBUTING.md`](CONTRIBUTING.md) for commit conventions, including hard rules for AI / agents.