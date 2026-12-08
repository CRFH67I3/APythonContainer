# Changelog · APythonContainer (Container)

English · [中文](CHANGELOG.zh.md)

This file records only changes to **the container repository itself**. The gateway implementation, panel and protocol behavior belong to an external project
and are not in this repository.

## Unreleased

### The default source for Auto Import switched to the current repository

The previously hardcoded source has disappeared from GitHub (all three download addresses measured as 404), so both the first-install "Auto Import"
and the menu's "Auto Update" could not fetch a package, and users could only download a ZIP and import it manually. The default source is now the `main` branch
of the currently maintained upstream repository; the download order is unchanged, still preferring the gh-proxy mirror and falling back to a direct connection to github.com.

- **Android**: `GatewayBridge.REPO` now points to the new repository, and `BRANCH` remains `main`;
  the three addresses in `PROJECT_ZIP_URLS` were updated accordingly, while the mirror priority and the redirect/magic-number validation are unchanged.
- **iOS**: the default value of `CORE_ZIP_URL` in `sync-core.sh` switched sources in the same way,
  and the two overrides `GATEWAY_CORE_ZIP_URL` / `GATEWAY_CORE_ZIP` are kept as before.
- **Contract unchanged**: the recognition marker is still `wb_proxy.py` + `dashboard.html`; the data directory, the panel
  path `/`, the health check `GET /health` and the `accounts`/`accounts_ready` fields are all untouched;
  the full `install → start → /health → /` chain was verified end to end.
- **Tests**: the repository assertions in `_test_android_auto_import.py` and `_test_gateway_container.py` were updated in sync;
  the number of suites is still 8.

### Repository history reset

The container once included gateway source code in its early days and was later reduced to a pure shell. That history is now meaningless and carried references to the old project,
so it has been rebuilt as a single commit, and the repository keeps only the final state of the current shell.

### Added "Open in Browser"

The original menu only had "Copy API Address", so viewing the panel meant staying inside the app. Added "Open in Browser":
it opens the gateway panel address with the system browser, which makes it convenient to debug side by side on a computer or to open another window and watch the panel at the same time.

- **Same address source**: reuses GatewayProfile.panelBase; locally it is 127.0.0.1:<actual port>
  (including the real port after the port is incremented), and with remote access it points to that device.
- **No `?sysdark=`**: that parameter is for the in-app WebView to follow the system light/dark mode; browsers have their own
  prefers-color-scheme, and forcing it in would actually lock it.
- **No crash**: when no browser is installed (or the default browser is disabled), both ActivityNotFoundException /
  SecurityException are caught, and a prompt is shown instead of a crash.
- **Tests**: `_test_android_auto_import.py` adds `test_open_in_browser_entry`.

### The top address opens the browser, the About page shows the repository address, and the panel supports pinch zoom

- **Top status bar**: the line "Running · 127.0.0.1:8788 · accounts x/y" becomes clickable, and tapping it opens the same address
  with the system browser; it shares the same `openUrl()` exception fallback as the menu's "Open in Browser".
  It is clickable only when the gateway is actually running — `render()` resets it every round, avoiding opening an unreachable page after the gateway is stopped.
- **About and project info**: added "Repository Address", wrapped as a link with `ClickableSpan` (`setMessage`
  only renders plain text, so links would not respond), and tapping it opens the system browser. `URLSpan` was not used because it sends
  `ACTION_VIEW` on its own, bypassing this app's unified fallback.
- **Panel zoom**: the WebView enables `setSupportZoom` + `builtInZoomControls`, supporting pinch-in/
  pinch-out; `displayZoomControls = false` turns off the overlay that would cover the +/- controls in the bottom-right corner of the panel.
- **Tests**: `_test_android_auto_import.py` adds 3 cases (top address, About page repository link, zoom switches).

### Added armeabi-v7a artifact, fixed the iOS CFBundleVersion format

- **armv7**: added the `armv7` flavor (`armeabi-v7a`). Chaquopy only provides a 32-bit interpreter for Python 3.11 and earlier,
  so this flavor uses Python 3.11 separately (`libpython3.11.so`),
  while arm64 / x64 still use 3.13. CI installs both the 3.11 and 3.13 build-machine interpreters.
- **iOS CFBundleVersion**: previously the 14-digit `yyyyMMddHHmmss` was used directly, which did not satisfy Apple's
  "1–3 dot-separated integer segments, each ≤255" format requirement, and some signing tools would report
  "Payload not found", which is unrelated to the real cause. It is now the three-segment `yyyyMMdd.DDD.SLOT`, monotonically increasing and compliant.
- **IPA packaging hardening**: `zip -qryX` (strips extra attributes/uid, preserves symlinks), plus a build-time check in
  Python that "all entries are under Payload/, the first entry is Payload/, and a .app exists";
  a wrong structure fails the build immediately.
- **iOS bundle size**: after copying the standard library, large chunks that are never used, such as `test/`, `idlelib`, `tkinter`,
  and `__pycache__`, are stripped.
- **Release**: added `.github/workflows/release.yml`, which after a `v*` tag is pushed aggregates the artifacts of both platforms
  and publishes a Release (previously both builds were waiting for a draft that did not exist, wasting 30 minutes).