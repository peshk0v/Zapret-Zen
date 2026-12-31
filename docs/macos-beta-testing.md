# macOS Intel Beta Testing Guide (Touch Bar)

Branch: `feat/macos-support`. Companion to `docs/macos-packaging.md`,
`docs/macos-touchbar.md` and `docs/ci-testing-matrix.md`.

The first macOS beta targets external testing on an **Intel MacBook Pro with a
physical Touch Bar** (x86_64). Apple Silicon (ARM64) results are tracked
separately and are not implied by Intel beta feedback.

## Status and honesty note

- Automated CI can build, validate and smoke-test the app bundle on native
  macOS runners, but it **cannot** replace physical Touch Bar, real DNS/route/PF
  or real network testing.
- The initial state of the hardware checklist is `NOT RUN`, and external beta
  feedback is `AWAITING EXTERNAL BETA FEEDBACK`. Do not mark any physical
  hardware item as passed until it has actually been performed and reported.
- `core-macos-x64`/`core-macos-arm64` automated results are tracked separately
  in the workflow run's `ci-status` report; a green automated run is still not
  full platform validation.

## Update channel policy

- Beta builds use a beta version (`3.3bN`) and embed
  `ZapretZenBuildChannel=beta` in `Info.plist` (the channel is also embedded
  in the application binary metadata). Their exact application name is
  `Zapret-Zen Beta by peshk0v`; the app bundle is `Zapret-Zen Beta.app` with
  bundle identifier `com.peshkov.zapret-zen.beta`.
- The in-app updater is **disabled** on macOS builds, including this beta.
  The beta app never checks or selects a stable, development or Windows asset,
  and its settings screen shows the beta channel as locked/manual-only.
- Do not install a stable build over the beta while testing: stable and beta
  use separate identifiers and profiles and can coexist, but the beta build
  must keep its embedded beta channel. To update the beta, replace
  `Zapret-Zen Beta.app` with the next Intel beta pre-release build by hand.
- Beta builds are published only as GitHub **pre-releases** with a distinct
  tag (`macos-beta-<version>-<beta-id>`). They are never stable releases and
  are never marked latest. Do not use `GitHub Actions artifacts` as the long
  term distribution link (they expire and require GitHub access); use the
  pre-release `GitHub Releases` assets. Artifacts remain useful for CI
  inspection only.

## Getting the Intel beta build

1. A maintainer dispatches the **macOS Intel beta (Touch Bar)** workflow
   (`.github/workflows/macos-beta.yml`) from `feat/macos-support`, optionally
   supplying a beta version such as `3.3b3` and a `beta_id` (for example
   `intel-1`). Stable versions are rejected.
2. Download `zapret-zen-v<version>-macos-x86_64.dmg` (or `.zip`),
   `SHA256SUMS-macos-x86_64.txt` and `MACOS-BETA-TESTING.md` from the
   pre-release page. Clearly expect a **beta / pre-release**, not a stable
   release.
3. Signing is auto: if repository Developer ID/notary secrets are configured on
   the runner the build may be signed/notarized; otherwise it is explicitly
   ad-hoc signed. Check the release notes or workflow run for the recorded
   signing status.

## Installation instructions

1. Confirm the Mac is Intel (x86_64) with a Touch Bar:
   ```bash
   uname -m                         # expected: x86_64
   sysctl -n hw.model               # e.g. MacBookPro14,3
   sw_vers -productVersion          # expected: macOS 12 or newer
   ```
   Supported Touch Bar models are the documented Intel MacBook Pro whitelist
   (`MacBookPro13,2/3`, `14,2/3`, `15,1-4`, `16,1-4`).
2. Verify the download before opening it:
   ```bash
   shasum -a 256 -c SHA256SUMS-macos-x86_64.txt
   ```
3. Open the `.dmg`, drag **Zapret-Zen Beta.app** to **Applications**, eject
   the disk image, and launch it from Applications. Do not run from the DMG
   (App Translocation breaks settings/autostart paths).
4. Gatekeeper for ad-hoc builds: if macOS says the developer cannot be
   verified, use Finder → Control-click → **Open** once. If it still refuses,
   run once and try again:
   ```bash
   xattr -dr com.apple.quarantine /Applications/Zapret-Zen\ Beta.app
   ```
   Never disable Gatekeeper globally. If the app is signed and notarized this
   step is not needed.
5. Confirm the app version/channel:
   ```bash
   /usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' /Applications/Zapret-Zen\ Beta.app/Contents/Info.plist
   /usr/libexec/PlistBuddy -c 'Print :ZapretZenBuildChannel' /Applications/Zapret-Zen\ Beta.app/Contents/Info.plist
   /usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' /Applications/Zapret-Zen\ Beta.app/Contents/Info.plist
   ```
   Expect a beta version (`3.3bN`), channel `beta` and bundle id
   `com.peshkov.zapret-zen.beta`.
6. Permissions: normal UI/strategies/diagnostics/Telegram proxy need no admin
   rights. DNS/hosts/routing/PF actions and starting the `utunws2` capture
   engine show a one-shot macOS administrator prompt via `osascript`; the user
   must be an administrator. Capture uses PF `route-to`/utun50/BPF (IPv4) and a
   root watchdog cleans it up when the app/engine exits; a transparent Network
   Extension proxy is not part of this release. Native macOS traffic validation
   of `utunws2` is still pending.

## Testing checklist

Record each item as `PASS`, `FAIL`, `BLOCKED` or `NOT RUN`, with exact steps,
expected result and observed result. Keep **Intel (x86_64)** and
**macOS ARM64 (Apple Silicon)** results in separate columns/sections.

### Installation and application lifecycle

- [ ] SHA-256 checksum matches; app launches from `/Applications`.
- [ ] Info.plist shows beta version, `beta` channel, exact name
      `Zapret-Zen Beta by peshk0v` and bundle id `com.peshkov.zapret-zen.beta`.
- [ ] No quarantine/signature error after the documented ad-hoc workaround.
- [ ] Main window, menus, tray/Dock behavior, settings, diagnostics window open.
- [ ] Quit and relaunch work; single-instance behavior is sane.
- [ ] App does not auto-check or install updates; Settings shows manual-only
      beta channel and cannot switch to Stable/Beta toggle.
- [ ] Crash/forced quit and relaunch leaves no broken UI/state.

### Touch Bar (physical Intel MacBook Pro hardware)

- [ ] Touch Bar controls appear when Zapret-Zen is focused: Status, Start/Stop,
      Connection, Services, Open.
- [ ] Status/connection/services text and colours match the dashboard state.
- [ ] Start/Stop button starts and stops the same master action as the UI and
      is disabled while busy.
- [ ] Duplicate taps do not start duplicate operations.
- [ ] Open button restores/focuses the main window.
- [ ] Touch Bar stays correct after language changes and error states.
- [ ] Fallback: launch with Touch Bar disabled:
      `ZAPRET_ZEN_TOUCHBAR=0 /Applications/Zapret-Zen\ Beta.app/Contents/MacOS/zapret-zen`
      (or from a terminal); app works normally, no Touch Bar objects/crash,
      unsupported host stays disabled.
- [ ] Sleep/wake and window minimize/restore behavior (note any reattach bug;
      Qt may recreate the native NSWindow).

### Networking, DNS, routing and PF (real hardware)

- [ ] Diagnostics window reports platform/backend/permission state correctly.
- [ ] DNS snapshot, apply (IPv4/IPv6 where applicable), verify and restore
      work through the administrator prompt; internet still resolves after
      restore.
- [ ] DNS reset clears Zapret-Zen DNS servers and flushes cache.
- [ ] Hosts file update and restore work; backup/restore leaves expected
      entries.
- [ ] Explicit route add/verify/delete works and never overwrites the default
      route or an existing specific route.
- [ ] PF anchor rules validate/apply/restore; `/etc/pf.conf` returns to its
      original state after stop/quit; `pfctl -sr` shows no leftover anchor
      after cleanup.
- [ ] Crash/relaunch recovery restores pending DNS/route/PF state from
      `~/Library/Application Support/Zapret-Zen Beta/networking-state.json`.
- [ ] Autostart creates the LaunchAgent at
      `~/Library/LaunchAgents/com.peshkov.zapret-zen.beta.plist`, launch works,
      disable removes it cleanly.
- [ ] Telegram WS proxy starts/stops and traffic flows through it.
- [ ] Capture engine is clearly unavailable; no fake engine starts.
- [ ] Clean uninstall leaves no LaunchAgent/state residue (see
      `docs/macos-packaging.md`).

### Update and beta isolation

- [ ] Manual "Check updates" does not fetch a Windows/Linux asset and does not
      offer a stable/development channel update.
- [ ] Replacing the app manually with a new beta preserves
      `~/Library/Application Support/Zapret-Zen Beta` user data.
- [ ] Beta app shows the `BETA` badge, exact name `Zapret-Zen Beta by peshk0v`,
      and does not share profile, cache, logs or autostart with stable.

## Hardware and results tracking

| Area | Intel x86_64 (MacBook Pro with Touch Bar) | macOS ARM64 (Apple Silicon) |
| --- | --- | --- |
| Automated CI build/tests | Reported by CI run `ci-status` | Reported by CI run `ci-status` |
| Physical OS launch/smoke | `NOT RUN` — external beta pending | `NOT RUN` — physical Apple Silicon pending |
| Touch Bar automation (mocked) | `PASSED` only when CI job passes | `PASSED` only when CI job passes |
| Physical Touch Bar rendering/input | `AWAITING EXTERNAL BETA FEEDBACK` | Not applicable (no Touch Bar hardware) |
| Real DNS/hosts/routing/PF/autostart | `AWAITING EXTERNAL BETA FEEDBACK` | `NOT RUN` |
| Overall hardware validation | `AWAITING EXTERNAL BETA FEEDBACK` | `NOT RUN` |

## Troubleshooting

- **"App is damaged" / cannot be opened:** verify architecture (`uname -m`
  must be `x86_64` on the Intel test Mac), verify the checksum, and use the
  Control-click → Open or `xattr -dr com.apple.quarantine` flow for ad-hoc
  builds. Do not disable Gatekeeper.
- **App runs from a read-only random path:** you launched from the DMG;
  quit, move `Zapret-Zen Beta.app` to `/Applications`, and relaunch.
- **Signature errors after editing files:** never edit inside the app bundle;
  replace the whole `.app` from the next beta release.
- **Touch Bar is empty/not shown:** confirm hardware model is in the Intel
  Touch Bar whitelist, app is focused, and `ZAPRET_ZEN_TOUCHBAR` is not set to
  `0`; check logs for `Touch Bar` messages. Unsupported hosts intentionally skip
  initialization.
- **Permission denied on DNS/hosts/routing:** approve the macOS administrator
  prompt and confirm the account is an administrator; do not run the whole app
  as root.
- **DNS not restored after crash:** relaunch the app so the journal restore
  runs, or use DNS Manager reset; capture `networking-state.json` and logs
  before deleting state.
- **Autostart does not launch:** inspect
  `~/Library/LaunchAgents/com.peshkov.zapret-zen.beta.plist` and
  `~/Library/Logs/Zapret-Zen Beta/autostart.log`; re-enable Autostart in the app if
  the app moved.
- **Touch Bar feature disabled:** run the app from Terminal with
  `ZAPRET_ZEN_TOUCHBAR=0` to confirm the fallback works; for normal enablement
  omit the variable and check the logged capability code.
- **App does not update:** expected for macOS builds; updates are manual by
  design so beta never jumps to stable/development channels.

## Collecting application logs

Logs and state live at:

- `~/Library/Logs/Zapret-Zen Beta/` (stable: `~/Library/Logs/Zapret-Zen/`)
- `~/Library/Application Support/Zapret-Zen Beta/networking-state.json`
- `~/Library/LaunchAgents/com.peshkov.zapret-zen.beta.plist`
- Diagnostics window in the app (platform/backend/permission summary, includes
  the embedded release channel)

Collect a diagnostic bundle without sudo:

```bash
bash scripts/collect_macos_beta_logs.sh
# optional custom destination or app path:
APP_PATH="/Applications/Zapret-Zen Beta.app" bash scripts/collect_macos_beta_logs.sh ~/Desktop/my-beta-logs
```

The script captures `sw_vers`, `uname`, `hw.model`, `system_profiler`, app
Info.plist/codesign/xattr info, executable architecture, app logs, networking
state, LaunchAgent state, DNS/PF snapshots and recent unified logs into a
`zapret-zen-beta-logs-*.tar.gz`. Review the archive before sharing: remove
passwords/tokens or unrelated personal files. Do not run it with `sudo`.

## Reporting issues

1. Open a GitHub issue using the **macOS beta test report** issue form
   (`.github/ISSUE_TEMPLATE/macos-beta-report.yml`, label `macos-beta`).
2. Include the beta version, `macOS Intel (x86_64)` vs
   `macOS ARM64 (Apple Silicon)` architecture, `sysctl -n hw.model`, macOS
   version, signing status (ad-hoc vs notarized), checklist result and exact
   reproduction steps.
3. Attach the `.tar.gz` from `collect_macos_beta_logs.sh` and any relevant
   Diagnostics output. Keep Intel and ARM64 reports separate; state clearly
   that physical Touch Bar validation is pending/not performed if you could not
   test it.
4. Do not include secrets, passwords, personal files or unrelated screenshots.
