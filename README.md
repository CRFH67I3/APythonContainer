# MobileGateway

English · [中文](README.zh.md)

> **MobileGateway is the mobile host for the workbuddy2api-hub gateway.** The app ships an
> embedded CPython runtime plus a cross-compiled **Go data-plane gateway** (bundled into the
> APK for arm64), and imports the gateway's Python management plane from a ZIP at runtime.
> Gateway *source* under `gateway/` is kept in this repository only so CI can build the
> bundled Go binary — the Python gateway implementation is never packaged into the app.

Turn an Android / iOS phone into a runtime that hosts a gateway project: embedded CPython,
a foreground service with background keep-alive, a WebView panel, project import and update,
system light/dark mode following, notifications and Live Activities.

## What runs on the phone

| Engine | Where it comes from | What it handles |
|---|---|---|
| **Go data plane** (`libwb_gateway.so`) | Cross-compiled by CI from `gateway/` (upstream `workbuddy2api-hub`), bundled into the **arm64** APK | `/v1` request routing, chat/responses/messages |
| **Python management plane** | Imported at runtime as a ZIP (the upstream `workbuddy2api-hub` repo) | Panel, accounts, usage ledger, scheduling |

- On **arm64** the Python launcher (`wb_hub_env.py`) starts the Go engine (`WB_GATEWAY_ENGINE=go`,
  binary found in `nativeLibraryDir`); if Go is absent or fails, it falls back to the pure
  Python engine automatically.
- On **x64 / armv7** only the Python engine is bundled (pure-Go cross-build supports android/arm64
  only; amd64/arm need cgo external linking).
- The gateway's `_serve_forever` → `wb_gateway_manager` path is used so the manager/supervisor
  can hand the public port to the Go child and keep the panel/ledger in Python.

## Boundaries

| What this repository has | What it does not have |
|---|---|
| Android Kotlin shell + Chaquopy CPython | Gateway Python implementation (`wb_*.py`) in the APK |
| iOS Swift shell + Python.framework | Panel (`dashboard.html`) in the APK |
| Thin runtime, bridge layer, unzip / pointer switch / restart | Business data and account credentials |
| `gateway/` Go source (for CI cross-build) | Prebuilt binaries committed to git |
| Build scripts, CI, container tests | |

There is exactly one contract between the container and the gateway: **a recognizable Python gateway ZIP**.

| Recognition marker | Panel / health check | How it runs on the phone |
|---|---|---|
| `wb_proxy.py` + `dashboard.html` | `/` · `/health` | Hosted locally by CPython; the ZIP supports hot updates |

The container does not care where the ZIP comes from or which version it contains; switching
gateways does not require reinstalling the app. The integration contract is centralized in
`GatewayProfile.kt` / `GatewayProfile.swift`, and the thin Python runtime is only responsible for recognition.

## Go data plane & automatic builds

- The Go gateway source lives in `gateway/` (synced from
  `niyouqianma/workbuddy2api-hub`). CI cross-compiles it with Go 1.24 for `GOOS=android`,
  `GOARCH=arm64`, `-buildmode=pie` into `lib/arm64-v8a/libwb_gateway.so` (ELF PIE, 4 KB page
  aligned) and packages it with `useLegacyPackaging` so it extracts to the read-only
  `nativeLibraryDir` — the only place Android 10+ allows `exec` of an app-owned ELF.
- Android-specific adaptations kept on top of upstream (re-applied by
  `scripts/patch_gateway_android.py` after every sync): `disk_lock_unix.go` build tag includes
  `android`; `launcher_nonandroid.go` is tagged `(linux || darwin) && !android` and a
  `launcher_android.go` stub provides `execLauncher`; `main.go` has `var goBuildRef` that CI
  fills with `-X main.goBuildRef=<sha>`.
- **Automatic rebuild on upstream Go changes**: the `upstream-go-watch` workflow polls
  `niyouqianma/workbuddy2api-hub`'s `gateway/**` every 6 hours (or on manual dispatch). Only a
  change under `gateway/` triggers a rebuild: it syncs the Go source into this repository,
  commits it, and dispatches `mobile-android` with `gateway_ref=<upstream sha>`. The baseline
  commit is stored as the `upstream-go-watch-state` artifact. Upstream changes outside
  `gateway/` are covered by the runtime ZIP hot-update instead.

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

Artifacts are produced by CI and archived under the Artifacts of the two workflows `mobilegateway-android` / `mobilegateway-ios`;
they are not built locally. See [`mobile/README.md`](mobile/README.md) for implementation details.

## Testing

```sh
python tests/run_all.py              # run all 8 container suites
```

Four CI workflows: `tests` (Python 3.9 / 3.12 / 3.13 × Ubuntu / Windows), `mobile-android`,
`mobile-ios`, plus `upstream-go-watch` (Go change watcher). Adding `WB_LIVE_GATEWAY_CONTAINER=1`
verifies recognition using a real repository ZIP.

The container purity test inspects the APK directly and asserts that the package contains no `*.py` / `dashboard.html` / `assets/core/`.
This boundary is easier to break silently than any feature. The only bundled native binary
besides Chaquopy's is `libwb_gateway.so` (arm64).

## Notes

- Package identifier `com.mobilegateway.host` (was `com.apythoncontainer.host`); upgrading from
  the old package name requires an uninstall and reinstall.
- The iOS artifact is an **unsigned IPA** and must be signed by yourself; the repository contains no app icon.
- The container does not verify the signature or origin of imported packages; it only performs path safety checks (rejecting `../` and absolute paths).
  Please confirm the ZIP source yourself. Downloaded executables are **never** executed — the only
  executable is the cross-built Go gateway bundled inside the APK.
- See [`CONTRIBUTING.md`](CONTRIBUTING.md) for commit conventions, including hard rules for AI / agents.
