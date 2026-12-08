# Android On-Device Troubleshooting Cheat Sheet (HyperOS / MIUI)

English · [中文](ANDROID_TROUBLESHOOTING.zh.md)

> Applies to: 21091116AC, HyperOS 1.0 / Android 13 (API 33)
> Our own app package: `com.apythoncontainer.host`  SMS forwarder: `cn.ppps.forwarder`
> Every conclusion in this document has been verified on a real device; the commands can be copied and run directly.

## 0. Environment Setup

```bash
export PATH="/c/Users/Admin/AppData/Local/Android/Sdk/platform-tools:$PATH"
adb devices          # you should see the device serial + device
```

All following commands use variables such as `P=com.apythoncontainer.host` to avoid typos in package names.

---

## 1. SMS Not Forwarded (Third-Party SMS App)

**Symptom**: The channel test passes and the rules are correct, but a real SMS arrives with no log entry inside the app — as if it was never received.

### 30-Second Diagnosis

```bash
# ① check whether the broadcast was delivered to it
adb shell dumpsys activity broadcasts | grep -B2 -A6 "SMS_RECEIVED"

# ② check the MIUI private AppOp
adb shell cmd appops get cn.ppps.forwarder 10018
```

- If ① shows `Skipped 0 #1: (manifest)` + `name=cn.ppps.forwarder.receiver.SmsReceiver`
  → **the broadcast was skipped during system dispatch**, so no app-side configuration will help.
- If ② returns `MIUIOP(10018): ignore` → confirmed.

### Root Cause

`MIUIOP(10018)` = `OP_READ_NOTIFICATION_SMS` (reading notification-type SMS). Third-party apps default
to `ignore`, so the system skips every SMS carrying `miui.intent.SERVICE_NUMBER=true` (bank messages, 10010,
verification codes and so on all fall into this category).

### Fix

```bash
adb shell cmd appops set cn.ppps.forwarder 10018 0
adb shell cmd appops get cn.ppps.forwarder 10018     # must become allow
```

> **Pitfall**: you must pass the number `0` (MODE_ALLOWED). The string `allow` has no effect — the op stays at
> `default`, and it looks like "the setting succeeded" while nothing was actually set.

> **Pitfall**: HyperOS's permission page does **not** have this toggle (the SMS permission is reduced to
> Deny / Always allow / Blank pass), so do not look for it in Settings; it is normal that it is not there.

### When It Recurs

It stops working after clearing data, reinstalling or switching devices. **This is a device-level setting and does not
survive with the app data**.

### Closing the Loop

Send an SMS to yourself from the system SMS app (a normal SMS), then send "1" to 10010 and receive the service-number reply.
`dumpsys activity broadcasts` should then show `Deliver +xxms #1`, and the forwarding log should contain the full text.

---

## 2. Killed in the Background / Process Frozen

**Symptom**: Few apps are installed and memory is not tight, but the app dies shortly after going to the background.

### Step 1: Rule This Out First (the most common trap)

```bash
adb shell dumpsys activity | grep -E "CUR_MAX_CACHED_PROCESSES|CUR_MAX_EMPTY_PROCESSES"
```

- Normal: `32` / `16`
- **Abnormal: `4` / `2`** → Developer options → "Background process limit" has been set to "At most 4 processes",
  so the 5th cached process is killed immediately. This is **completely unrelated** to memory or the number of installed apps.
- This setting **exists only in memory**; rebooting the phone restores the default, which is why it often looks like
  "apps only start being killed after the phone has been used for a while".

Fix: Settings → Developer options → Background process limit → Standard limit. Re-run the command above right after changing it.

### Step 2: Check the Six-Point Keep-Alive Checklist

```bash
P=com.apythoncontainer.host

adb shell cmd appops get $P 10008                       # autostart, needs allow
adb shell dumpsys deviceidle whitelist | grep $P        # battery optimization whitelist, must be listed
adb shell am get-standby-bucket $P                      # should be 5 (exempted)
adb shell dumpsys activity services $P | grep -E "isForeground|foregroundNoti"
adb shell dumpsys activity processes | grep -A3 $P      # oom adj 200 or negative
```

Check `noRestrict` / `MILLET_NO_RESTRICT_APP` in `dumpsys power` for the power-saving policy.

### Pitfall List (all of these were hit; don't repeat them)

| Pitfall | Fact |
|---|---|
| `cmd appops set $P 10008 allow` | It is only written as `default`; **the autostart toggle must be tapped manually in the app details page** |
| Locking the card in Recents | On this HyperOS 1.0, a long press only offers "Split screen / Floating window / App info", and there is **no lock icon**; writing `settings put system locked_apps` does store the value but has no effect, and the original value has been restored. This path was abandoned |
| "One-tap extend for XX minutes" | It batch-disables "app autostart / battery-draining apps", and the forwarder is killed along with them — **do not tap it** |
| Clear memory when the screen locks / Disconnect data when the screen locks | Must be set to "Never", otherwise the app dies in the middle of the night |

Conclusion: on this ROM, **autostart + power-saving policy noRestrict + foreground service** is sufficient; locking the card is not needed.

---

## 3. Foreground Service Notification Missing → Process Frozen

**Symptom**: The service really is running, but there is no persistent notification in the notification shade; afterwards the process enters the `D` state and HTTP requests time out.

### Diagnosis

```bash
P=com.apythoncontainer.host
adb shell dumpsys activity services $P | grep -E "isForeground|foregroundNoti"   # isForeground=true
adb shell cmd notification list | grep $P                                        # but it cannot be found here
adb shell dumpsys notification | grep -E "numBlocked|numPostedByApp|POST_NOTIFICATIONS"
```

`isForeground=true` but nothing in `cmd notification list` → **the notification was dropped by the system**.

### Root Cause (this is the easiest one to misjudge)

Android 13+ decides whether this notification can be posted only at **the exact moment `startForeground()` executes**:

- If the `POST_NOTIFICATIONS` permission is missing at that moment (or "Allow notifications" is off on the MIUI side) → the notification is dropped;
- **The system does not retry posting it**; even if you enable the permission afterwards, the notification will never appear on its own;
- Result: the service is a foreground service but has no notification → MIUI freezes it as an ordinary background app → the process enters the `D` state and
  `/health` times out (HTTP 000, the socket stays in `CLOSE_WAIT`).

A permission carrying the `USER_SET` flag means it was enabled manually in Settings after the fact, which is exactly this scenario.

### Fix

App side (already implemented, `529b775`):

- `MainActivity.requestNotificationPermissionIfNeeded()`: requests it on first entry on TIRAMISU+;
- `GatewayService.ACTION_REFRESH`: only re-posts the notification, reusing `lastTitle`/`lastText`, and **does not restart the service**;
- Trigger points: `onRequestPermissionsResult` + `onResume`, and only when `GatewayService.alive` is true.

Third-party apps (such as Termux) have no such mechanism and can only do:

```bash
adb shell am force-stop com.termux     # am start does not re-post the notification; you must force-stop and then restart
```

### Stable Reproduction / Verification

```bash
adb shell pm revoke com.apythoncontainer.host android.permission.POST_NOTIFICATIONS
# launch the app → there should be no notification; then pm grant → return to the foreground → the notification appears and the service was not restarted (the port still returns 200)
adb shell pm grant com.apythoncontainer.host android.permission.POST_NOTIFICATIONS
```

---

## 4. Installation Acceptance (No Local Build)

**Convention: APKs always come from GitHub Actions; never run gradle locally.**

### Confirm CI Matches the Commit

```bash
cd /c/Users/Admin/Desktop/Projects/apythoncontainer
git log --oneline -1 && git rev-list --left-right --count origin/main...HEAD   # should be 0  0

# whether "the APK is from the latest code" depends on this, not on HEAD:
git log -1 --format='%h %s' -- mobile/android/

curl -s "https://api.github.com/repos/CRFH67I3/apythoncontainer/actions/runs?per_page=3" \
  | python -c "import sys,json;[print(r['name'],r['head_sha'][:7],r['conclusion'],r['created_at']) for r in json.load(sys.stdin)['workflow_runs']]"
```

> **Don't be fooled by HEAD**: the `push.paths` of `mobile-android.yml` / `mobile-ios.yml` only include
> `mobile/**` and the workflow files themselves, so **a commit that only changes docs will not rebuild the APK**.
> In that case it is normal for HEAD to be newer than the APK; the correct criterion is that the sha from
> `git log -1 -- mobile/android/` matches the sha corresponding to the CI artifact, combined with the md5 / symbol
> checks below.

All three pipelines (mobile-android / mobile-ios / tests) must be `success` on **the same sha**.

### Pitfalls When Downloading Artifacts

The download URL of `artifact.zip` 302-redirects to Azure Blob. **`curl -L` returns 401 because it still carries
the `Authorization` header across domains**, and `urllib`'s automatic redirect fails the same way. You must fetch the `Location`
manually and then request it without the token.

### Verify That the Version Installed on the Device Is Really This Build

```bash
P=$(adb shell pm path com.apythoncontainer.host | tr -d '\r' | sed 's/package://')
adb pull "$P" /tmp/dev.apk && md5sum /tmp/dev.apk
md5sum /c/Users/Admin/Downloads/wb-apk/app-arm64-release-*.apk      # must be identical to the previous line

# then confirm the new code symbols really are in the package (more reliable than looking at the version number)
unzip -p /tmp/dev.apk classes.dex | grep -ac "com.apythoncontainer.host.action.REFRESH"
unzip -p /tmp/dev.apk resources.arsc | grep -ac "后台保活设置"
```

Only a symbol hit count > 0 counts as "the new code is installed", which avoids the case where the version number is
the same but the package is old.

### Installation

```bash
adb install -r -d <apk>      # both downgrade and same-version overwrite require -d
```

---

## 5. UI Automation Notes

- The MIUI app details page performs a **second redirect**: `com.android.settings/.applications.InstalledAppDetails`
  → `com.miui.securitycenter/com.miui.appmanager.ApplicationsDetailsActivity`,
  so **wait about 4 seconds after launch** before running `uiautomator dump`; going too early will wrongly look like "no navigation happened".
- Reuse the UI helper scripts in the repository (wrapping `dump` / node parsing / `find`); don't rewrite them every time.
- Always dump and calibrate before clicking by coordinates; the MIUI page layout may differ every time.

---

## One-Page Cheat Sheet

| Symptom | One command to locate it | Conclusion / Fix |
|---|---|---|
| SMS not forwarded | `cmd appops get cn.ppps.forwarder 10018` | `ignore` → `set ... 10018 0` (numeric 0) |
| Constantly killed in the background | `dumpsys activity \| grep CUR_MAX_CACHED` | `4` → set the background process limit back to standard |
| Service runs but there is no notification | `cmd notification list \| grep <pkg>` | Not found → the permission was granted later, so the app side must re-post it / force-stop |
| Process times out in the `D` state | previous row + `dumpsys activity services` | No notification, so MIUI froze it |
| Is the installed package the latest | `adb pull` then compare `md5sum` with the artifact | Reinstall if they differ |
| Settings page did not navigate | wait 4 seconds before dumping | MIUI second redirect |
