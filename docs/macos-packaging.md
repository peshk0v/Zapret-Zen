# macOS Packaging and Distribution (STEP 5)

Branch: `feat/macos-support`. Companion to `docs/macos-audit.md`,
`docs/macos-implementation-roadmap.md` and `docs/macos-networking-backend.md`.

This document describes the macOS `.app` packaging pipeline for Zapret-Zen 3.3,
the separate native ARM64 and Intel x86_64 builds, code signing/notarization
handling, distribution artifacts and the user-facing installation/removal
procedure.

## Status and honesty note

- The packaging implementation, entitlement/metadata templates, signing and
  notarization script, validation script and GitHub Actions jobs are in this
  repository and are covered by automated static/unit tests.
- Automated jobs build, validate and smoke-test ad-hoc bundles on native
  GitHub-hosted macOS runners (`macos-15` for ARM64, `macos-15-intel` for
  x86_64). The local development environment (Linux, no macOS toolchain) cannot
  build or launch the bundle.
- No macOS artifact has been launched on physical Apple Silicon or Intel
  hardware, and no physical Touch Bar or external beta validation has been
  completed. Do not treat a green automated CI run as physical-hardware proof.
- Signing and notarization are conditional on Apple Developer credentials.
  Without them the pipeline produces an explicitly marked **ad-hoc signed**
  bundle (not Developer ID signed, not notarized). The pipeline never claims a
  bundle is signed with a Developer ID or notarized unless `codesign`,
  `xcrun notarytool`, `stapler` and `spctl` actually verified it.

## 1. Packaging approach

The approach mirrors the Linux bundle pipeline and uses only the tools already
required by the project:

- **Nuitka** (`--standalone --macos-create-app-bundle --enable-plugin=pyside6`)
  builds `Zapret-Zen.app` (stable) or `Zapret-Zen Beta.app` (beta) with the
  Python runtime and PySide6/Qt frameworks inside the bundle. No global user
  Python/PySide6 installation is required.
- **maturin** builds the PyO3 extension `zapret_zen_core` for the native host
  architecture and it is embedded in `Contents/MacOS`.
- **Cargo** builds the `zapret-zen-core` Rust sidecar for the native host
  architecture and it is placed in `Contents/MacOS` next to the launcher.
- **tg-ws-proxy-rs v2.8.3** is downloaded per architecture from the upstream
  release, verified against pinned archive and extracted-binary SHA-256 values
  and shipped as `Contents/Resources/runtime/tg-ws-proxy-rs`.
- **Capture engine `utunws2`.** `scripts/build_macos_utunws2.sh` clones pinned
  zapret2 `v1.0.9`, applies `scripts/zapret2-macos/patches/zapret2-macos.patch`
  and the utun/BPF overlay, builds static LuaJIT and produces `utunws2` with
  the utun + PF `route-to` + `/dev/bpf*` transport. It is shipped at
  `Contents/Resources/runtime/zapret2-macos/bin/utunws2`.
- **One-shot administrator helper, no persistent daemon or Network Extension.**
  The signed application binary is re-invoked in
  `--macos-privileged-action` mode through `osascript` authorization for DNS,
  hosts, routes, PF and `capture_start`; `zen-privileged` remains Linux-only and
  is not packaged on macOS. A root watchdog started for capture flushes the PF
  anchor and restores `keepinit` when the app/engine exits.
- `scripts/package_macos.py stage` copies all resources into
  `Contents/Resources`: `ui_assets` (icons incl. `app.icns`, fonts, service
  icons, licenses), `themes`, `sample_data`, `configs` templates,
  `default_packs`, translations, `strategies/zapret`,
  `strategies/zapret2-linux` (the POSIX strategies used on macOS),
  `strategies/netzapret`, `runtime/zapret2-macos` with `bin/utunws2`, payload
  blobs, lists/Lua/targets, `runtime/dns_manager.py`, `runtime/tg-ws-proxy`,
  `runtime/tg-ws-proxy-rs`, `LICENSE`, `THIRD_PARTY_NOTICES.md`,
  `third-party-licenses` and `INSTALL.txt`. It writes `Info.plist` from
  `packaging/macos/Info.plist.template` and `PkgInfo`.
- Existing code resolves the layout: `runtime_env.packaged_install_root()`
  returns `Contents/MacOS` (sidecar/launcher), `packaged_resource_root()`
  returns `Contents/Resources` (runtime assets/UI assets/translations), and
  `bootstrap` sets `paths.install_root` to `Contents/Resources` on macOS so
  `strategies/` resolve inside the signed bundle, while hydrating writable
  user-profile copies under `~/Library/Application Support/Zapret-Zen`.

### Architecture policy: separate native builds, no implicit universal2

Separate native artifacts are produced:

- `arm64` — built on an Apple Silicon host/runner (`macos-15` runner in this
  workflow).
- `x86_64` — built on an Intel host/runner (`macos-15-intel` runner).

`scripts/build_macos_app.sh` refuses to cross-build: `ARCH` must equal the
native `uname -m`. It also refuses sidecars, PyO3 modules or `tg-ws-proxy-rs`
that do not contain the target Mach-O slice. Validation scans **every** Mach-O
file in the bundle (launcher, sidecar, PyO3 `.so`, Qt/Python frameworks and
dylibs) and fails if any file lacks the target architecture. A universal2
library is accepted only when it contains the target slice; it is documented in
the validation report and cross-checked with `lipo -archs` on macOS. A
wrong-architecture or foreign-only library is never silently packaged.

`LSMinimumSystemVersion` and `MACOSX_DEPLOYMENT_TARGET` are set to `12.0`
(matching the minimum currently enforced by `macos_permissions.py` and the
PySide6/Qt macOS wheels).

## 2. Build commands

Requirements for building on a Mac:

- macOS 12+ matching the target architecture.
- Xcode Command Line Tools (clang, `codesign`, `otool`, `lipo`, `ditto`,
  `hdiutil`, `plutil`, `xcrun`, `make`).
- `git` and `curl` for pinned zapret2/LuaJIT checkout/build.
- Python 3.11+ with project dependencies and dev extras:
  `python3 -m pip install -e ".[dev,macos-touchbar]" maturin`
  (`macos-touchbar` installs PyObjC only on x86_64; on ARM64 the optional Touch
  Bar integration stays disabled).
- Rust stable toolchain (`cargo`, `rustc`).
- `make` and `xcrun` for the pinned zapret2/LuaJIT `utunws2` build.

Build both architectures on their native hosts:

```bash
# On Apple Silicon (arm64)
PYTHON=python3 ARCH=arm64 VERSION=3.3 PACKAGE_FORMATS=all \
  SIGN_MODE=adhoc NOTARIZE=off bash scripts/build_macos_app.sh

# On an Intel Mac (x86_64)
PYTHON=python3 ARCH=x86_64 VERSION=3.3 PACKAGE_FORMATS=all \
  SIGN_MODE=adhoc NOTARIZE=off bash scripts/build_macos_app.sh
```

Key environment variables:

- `ARCH`: `arm64` or `x86_64` (must match the host).
- `VERSION`: release version injected into the project/Info.plist. If omitted,
  the value from `src/zapret_zen/__init__.py` is used.
- `SIGN_MODE`: `adhoc` (default local CI), `developer-id` (require a Developer
  ID identity/certificate; fails clearly if absent), or `auto` (use Developer ID
  when credentials/identity are available, otherwise ad-hoc with a warning).
- `NOTARIZE`: `off`, `auto` (notarize when credentials exist, otherwise record
  `notarized=false` and warn), or `required` (fail if notarization is not
  possible/accepted).
- `PACKAGE_FORMATS`: `all`, `zip`, `dmg` or `none`.
- `BUILD_CHANNEL` (default `development`): canonical `stable`, `beta` or
  `development` (legacy aliases `intel-beta`→`beta`, `ci`→`development` are
  normalized). It is embedded both in `src/zapret_zen/build_info.py` and
  `Info.plist` `ZapretZenBuildChannel`, and drives exact branding
  (`Zapret-Zen by peshk0v` / `Zapret-Zen Beta by peshk0v`), bundle identifier
  (`com.peshkov.zapret-zen` / `com.peshkov.zapret-zen.beta`) and bundle name.
  Beta builds never use `stable`; missing/invalid metadata resolves to
  `unknown`, never stable.
- `OUTPUT_DIR` (default `dist_macos`) and `RELEASE_DIR` (default `release`).

Before signing, `scripts/package_macos.py normalize-deps` rewrites any
bundled Mach-O reference to an external path whose library basename is already
present in the bundle (for example Homebrew OpenSSL copied by Nuitka on Intel)
to `@loader_path/...`; unresolved external dependencies fail the build.
Validation then confirms that no Homebrew, framework or user-path dylib
references remain.

Outputs:

- `dist_macos/Zapret-Zen.app` (stable) or `dist_macos/Zapret-Zen Beta.app`
  (beta) — staged, signed app bundle.
- `dist_macos/signing-status.json` — actual signed/notarized/stapled status.
- `dist_macos/validation-report.json` — validation result and Mach-O map.
- `release/zapret-zen-v<version>-macos-<arch>.zip` — app bundle zip (`ditto`).
- `release/zapret-zen-v<version>-macos-<arch>.dmg` — compressed DMG with
  `Applications` symlink and `INSTALL.txt`.

Reproducibility details: the tg-ws-proxy-rs version/asset/SHA-256 values are
pinned in `scripts/package_macos.py` and `scripts/build_macos_app.sh`; the
Nuitka/PySide6/maturin/Rust versions come from the pinned Python environment and
`Cargo.lock`; `Info.plist`/entitlements are version-controlled templates.

## 3. Signing and notarization

### Entitlements and metadata

- `packaging/macos/entitlements.plist` enables only
  `com.apple.security.automation.apple-events` (needed for `osascript`
  administrator authorization under Hardened Runtime). It does **not** include
  `com.apple.security.get-task-allow`, JIT or disabled library validation.
- Every nested Mach-O (launcher, sidecar, PyO3 extension, Qt/Python
  frameworks/dylibs/plugins), framework bundles, and finally the `.app` are
  signed inner-to-outer with `--force`, `--options runtime` and `--timestamp`
  for Developer ID builds. The main app receives the entitlements plist.
  `codesign --verify --deep --strict` is run immediately after signing.
- `Info.plist` metadata: channel-specific `CFBundleIdentifier`
  (`com.peshkov.zapret-zen` stable, `com.peshkov.zapret-zen.beta` beta),
  `CFBundleName`/`CFBundleDisplayName` (`Zapret-Zen` /
  `Zapret-Zen by peshk0v` stable, `Zapret-Zen Beta` /
  `Zapret-Zen Beta by peshk0v` beta), `CFBundleExecutable=zapret-zen`,
  `CFBundleIconFile=app.icns`, `CFBundleShortVersionString`, numeric
  `CFBundleVersion`, `LSMinimumSystemVersion=12.0`,
  `NSHighResolutionCapable=true`, `NSPrincipalClass=NSApplication`,
  `LSApplicationCategoryType`, `NSAppleEventsUsageDescription` and
  `ZapretZenBuildChannel` (`stable`/`beta`/`development`). Validation rejects a
  beta version (`3.3bN`) labelled as `stable` and verifies exact branding,
  bundle id and the expected channel when supplied.

### Credentials (GitHub Actions secrets, never committed)

Repository secrets used by `release.yml` / reusable `macos-build.yml`:

| Secret | Purpose |
| --- | --- |
| `MACOS_CERTIFICATE_P12_BASE64` | Base64-encoded Developer ID Application `.p12` |
| `MACOS_CERTIFICATE_PASSWORD` | Password for the `.p12` |
| `MACOS_SIGN_IDENTITY` | Optional exact signing identity name |
| `MACOS_KEYCHAIN_PASSWORD` | Optional temporary keychain password |
| `MACOS_NOTARY_KEY_ID` | App Store Connect API key ID |
| `MACOS_NOTARY_ISSUER_ID` | App Store Connect issuer ID |
| `MACOS_NOTARY_KEY_P8_BASE64` | Base64-encoded App Store Connect `.p8` key |
| `MACOS_NOTARY_APPLE_ID` | Alternative Apple ID notarization login |
| `MACOS_NOTARY_PASSWORD` | Alternative app-specific password |
| `MACOS_NOTARY_TEAM_ID` | Alternative notarization team ID |

The signing script creates a temporary keychain, imports the `.p12` with
`security import`, restores the keychain search list and deletes the temporary
keychain in `finally`. It never writes certificates, private keys or passwords
into the repository and redacts secret arguments from failure messages.

### Missing credentials handling

- `SIGN_MODE=adhoc` always ad-hoc signs and records `signing_mode=adhoc`,
  `notarized=false`.
- `SIGN_MODE=auto` (used by release CI) uses Developer ID when a certificate or
  installed identity is available; otherwise signs ad-hoc and records a clear
  warning and `signing_mode=adhoc`. It never claims Developer ID signing.
- `SIGN_MODE=developer-id` fails with a descriptive error when no certificate
  or identity is available.
- `NOTARIZE=auto` skips notarization with a recorded reason when notary
  credentials are missing; `NOTARIZE=required` fails instead. Notarization is
  never attempted for an ad-hoc signed bundle.
- When notarization credentials are present, `xcrun notarytool submit ... --wait`
  must return `Accepted`; the app is stapled with `xcrun stapler staple` and
  validated with `stapler validate` and `spctl --assess`.

**Current verified status:** signing/notarization code paths and missing-secret
handling are implemented and unit-tested with mocked tool runners. No real
Apple Developer ID signature, notarization submission or Gatekeeper launch has
been performed in this environment; therefore no artifact is claimed as
signed/notarized until the release workflow actually records it in
`signing-status.json` and validation reports.

## 4. Distribution artifacts for testing

- **Apple Silicon:** `zapret-zen-v<version>-macos-arm64.dmg` and
  `zapret-zen-v<version>-macos-arm64.zip`.
- **Intel:** `zapret-zen-v<version>-macos-x86_64.dmg` and
  `zapret-zen-v<version>-macos-x86_64.zip`.

The Intel artifact can be installed and tested independently on an Intel Mac:
download `zapret-zen-v<version>-macos-x86_64.dmg`, open it, drag
`Zapret-Zen.app` to `Applications`, eject and launch. Do not mix architectures;
the Intel build contains only x86_64 (or universal2-with-x86_64) binaries and
is rejected by validation if any arm64-only dependency is present.

Preliminary builds for the external Intel Touch Bar tester use the dedicated
`macOS Intel beta (Touch Bar)` workflow (`.github/workflows/macos-beta.yml`),
which calls the same reusable `macos-build.yml` on `macos-15-intel` with
`build_channel: beta` (bundle `Zapret-Zen Beta.app`, identifier
`com.peshkov.zapret-zen.beta`) and publishes a clearly marked GitHub
**pre-release** (`macos-beta-<version>-<beta-id>`) containing the ZIP, DMG,
`SHA256SUMS-macos-x86_64.txt` and `MACOS-BETA-TESTING.md`. It never creates a
stable release or marks a build latest. GitHub Actions artifacts remain
short-lived CI inspection outputs (`retention-days: 14`), while GitHub
Releases pre-releases are the distribution channel for external testers;
see `docs/macos-beta-testing.md` and `docs/ci-testing-matrix.md`.

## 5. Installation, first launch, permissions

- **Install:** open `.dmg` (or unzip `.zip`) and move `Zapret-Zen.app` (stable)
  or `Zapret-Zen Beta.app` (beta) to `/Applications`.
- **First launch:** signed/notarized builds open normally. Ad-hoc/unsigned CI
  builds are not notarized; macOS Gatekeeper may block them. Use Finder
  Control-click → Open, or once:
  `xattr -dr com.apple.quarantine /Applications/Zapret-Zen.app`.
  Do not disable Gatekeeper globally.
- **Permissions:**
  - Normal UI/strategies/diagnostics/Telegram proxy use needs no admin rights.
  - DNS/hosts/routing/PF actions request one-shot macOS administrator
    authorization via `osascript`; Admin group membership is required.
  - Packet capture uses `utunws2` with a one-shot administrator prompt, PF
    `route-to` into `utun50` and BPF reinjection; native macOS traffic validation
    remains a release gate.
  - Autostart creates `~/Library/LaunchAgents/com.peshkov.zapret-zen.plist`.
  - No Accessibility, Screen Recording, Full Disk Access or local network
    entitlement is required.
- **State locations:** stable keeps the historical paths; beta uses isolated
  `* Beta` / `.beta` paths so both apps can coexist without sharing state:
  - `~/Library/Application Support/Zapret-Zen` (stable) /
    `~/Library/Application Support/Zapret-Zen Beta` (beta) — settings, runtime
    profile, networking state journal
  - `~/Library/Caches/Zapret-Zen` / `~/Library/Caches/Zapret-Zen Beta`
  - `~/Library/Logs/Zapret-Zen` / `~/Library/Logs/Zapret-Zen Beta`
  - `~/Library/LaunchAgents/com.peshkov.zapret-zen.plist` (stable) /
    `~/Library/LaunchAgents/com.peshkov.zapret-zen.beta.plist` (beta)
- **Start/stop:** launch from Applications/Dock; quit from the menu/tray. DNS
  and routing/PF changes are restored on clean shutdown and at startup from the
  journal; use DNS Manager reset before quitting manually if you want to clear
  DNS sooner. Autostart launch passes `--autostart-launch` and can start hidden
  to tray depending on settings.

## 6. Updating

- 3.3 macOS builds are distributed as full `.app` bundles. Replace
  `/Applications/Zapret-Zen.app` (stable) or
  `/Applications/Zapret-Zen Beta.app` (beta) with the new signed/notarized
  bundle (Finder drag/merge or `rm -rf` old app then copy). Do not patch files
  inside the app bundle: any change invalidates the code signature.
- User data under `~/Library` is preserved across app replacement of the same
  channel; stable and beta profiles are separate, so beta does not overwrite
  stable data and vice versa.
- In-app updates are intentionally disabled for macOS builds. The app
  detects the macOS bundle, reports manual updates only, disables/refuses
  update checks and self-update paths, and never selects Windows/Linux assets
  or a stable/development channel. Beta builds carry
  `ZapretZenBuildChannel=beta` and lock the settings channel display to
  beta/manual-only; their exact name is `Zapret-Zen Beta by peshk0v`. Full
  Homebrew/App Store update alignment remains a future roadmap step; update
  manually from GitHub Releases pre-releases/releases (or the Homebrew
  tap/cask `zapret-zen-beta` for beta). Homebrew/App Store ownership must not
  be overwritten in-place.
- See `docs/macos-beta-testing.md` for the Intel beta update policy and
  tester instructions.
- App Translocation: if launched directly from a quarantined DMG without
  copying to `/Applications`, macOS may run it from a read-only random path.
  Move the app to `/Applications` before enabling autostart or changing
  settings.

## 7. Uninstalling / clean removal

1. Quit Zapret-Zen.
2. Disable Autostart in the app, or manually unload/remove the LaunchAgent:
   ```bash
   launchctl bootout "gui/$(id -u)/com.peshkov.zapret-zen" 2>/dev/null || true
   rm -f "$HOME/Library/LaunchAgents/com.peshkov.zapret-zen.plist"
   ```
3. If DNS/routing/PF changes are active, restore/reset them in the app (or run
   the backend cleanup) so `/etc/hosts`, DNS and `/etc/pf.conf` are back to
   their original state.
   For beta use `launchctl bootout "gui/$(id -u)/com.peshkov.zapret-zen.beta"`
   and remove `~/Library/LaunchAgents/com.peshkov.zapret-zen.beta.plist`; beta
   state lives in the `Zapret-Zen Beta` Application Support/Caches/Logs
   directories.
4. Move `/Applications/Zapret-Zen.app` to the Trash.
5. Remove per-user state (optional purge; this also deletes the networking
   journal, so do it only after restoring network settings):
   ```bash
   rm -rf "$HOME/Library/Application Support/Zapret-Zen"
   rm -rf "$HOME/Library/Caches/Zapret-Zen"
   rm -rf "$HOME/Library/Logs/Zapret-Zen"
   ```
6. System PF files are cleaned by the backend when PF is restored/stopped; if
   left behind after a crash they are:
   `/etc/pf.anchors/zapret-zen.rules` and
   `/etc/pf.anchors/zapret-zen.state.json`. Remove them only if the backend
   state journal has already been restored and no PF reference remains in
   `/etc/pf.conf` (check with `pfctl -sr`).
7. There is no root LaunchDaemon/persistent helper or Network Extension to
   uninstall. Stop Zapret in the app before deleting it: the capture watchdog
   flushes the PF anchor, stops `utunws2` and releases the PF token when the app
   exits. If the app was force-killed, check `pfctl -a com.apple/zapret-zen -sr`
   and `pgrep -x utunws2`, and stop it before reinstall/update.

## 8. Troubleshooting

- **"App is damaged" / "cannot be opened":** confirm architecture matches the
  Mac (`uname -m`: `arm64` vs `x86_64`), verify `SHA256SUMS.txt`, and use the
  Control-click → Open flow for ad-hoc builds. Do not disable Gatekeeper.
- **Bundle fails to launch after copying files into it:** the signature is
  invalid; replace the whole app bundle instead of editing inside it.
- **Permission errors on DNS/hosts/routing:** the user must be an administrator
  and approve the macOS authorization prompt; running the app as root is not
  required or recommended.
- **Capture does not start / administrator prompt:** approve the one-shot
  macOS authorization prompt, check `~/Library/Logs/Zapret-Zen/zapret.log` for
  `utunws2`, verify a default IPv4 route and gateway ARP entry exist, and run
  `pfctl -a com.apple/zapret-zen -sr`. Capture is IPv4 route-to only; a
  transparent Network Extension proxy is not part of this release.
- **Autostart does not run:** check
  `~/Library/LaunchAgents/com.peshkov.zapret-zen.plist` points to the current
  app path and `~/Library/Logs/Zapret-Zen/autostart.log`; use the app's
  Autostart toggle to repair it. App Translocation or moving the app requires
  re-enabling autostart.
- **Logs/diagnostics:** `~/Library/Logs/Zapret-Zen` and the Diagnostics window
  show platform/backend/permission state. `--diagnose-window` with an isolated
  `HOME` writes a startup diagnosis report used by CI smoke tests.

## 9. Automated validation

`scripts/validate_macos_bundle.py` checks:

- bundle structure (`Contents/MacOS`, `Contents/Resources`, required files);
- `Info.plist`/`PkgInfo` metadata against expected version, channel-specific
  bundle id/name/display name, min OS and build channel (beta versions cannot
  be labelled `stable`, expected channel mismatch is rejected);
- executable permissions on launcher, sidecar, `tg-ws-proxy-rs` and
  `runtime/zapret2-macos/bin/utunws2`;
- required resource inclusion (icons, fonts, themes, mods, configs, templates,
  translations, runtime, strategies, licenses);
- absence of Linux/Windows payloads (`nfqws2`, `winws2.exe`, WinDivert, Linux
  runtime, `.desktop`, `.deb`, `.rpm`, AppImage, ELF/PE binaries);
- Mach-O architecture of **every** Mach-O file in the bundle (pure-Python
  header parser plus `lipo -archs` cross-check on macOS);
- external library dependencies with `otool -L` and external `LC_RPATH` paths
  (must be system or bundle-relative; missing `@loader_path` reference warns);
- code signature with `codesign --verify --deep --strict` and Developer ID /
  Gatekeeper / stapler checks when required;
- ZIP structure and (on macOS) extraction + full re-validation; DMG
  `hdiutil verify` + mount/extraction validation on macOS.

The reusable workflow runs validation on every build, validates both ZIP and
DMG, performs a headless `--diagnose-window` smoke test from the packaged app
with an isolated `HOME`/`TMPDIR` and `QT_QPA_PLATFORM=offscreen`, and runs
`scripts/smoke_macos_capture.py` as root on the native runner: it starts the
staged `utunws2`, verifies `utun50`, the PF `com.apple/zapret-zen` route-to
anchor and the watchdog teardown. This exercises root setup without an
`osascript` prompt; physical Mac/DPI traffic validation remains separate.

## 10. Remaining limitations

- Automated CI builds and smoke tests run on native macOS runners, but the
  Nuitka/PySide6/runtime layout still needs confirmation on physical Apple
  Silicon and Intel Macs by external testers; the local Linux environment
  cannot run the bundle.
- Developer ID signing and Apple notarization are not verified yet; they need
  the repository secrets/certificate and a real notary submission.
- `MACOSX_DEPLOYMENT_TARGET=12.0`/`LSMinimumSystemVersion=12.0` should be
  confirmed against the exact PySide6 6.12 wheel minimum once built.
- `runtime/tg-ws-proxy-rs` is pinned to upstream v2.8.3 macOS assets; upstream
  has no separate arm64/x86_64 issue, both are verified thin Mach-O slices, but
  runtime behaviour of the proxy on macOS remains to be tested on hardware.
- `utunws2` capture and no persistent privileged helper: DNS/routing/PF and
  capture rely on one-shot administrator authorization. Capture is IPv4 PF
  `route-to`/utun/BPF; real traffic behavior still needs physical Mac
  validation, and the Flowseal zapret1 first-TCP-gap workaround has not been
  ported to zapret2 reassembly.
- Hosted macOS runner capacity varies; during final validation GitHub
  cancelled ARM64 jobs before runner acquisition (`not acquired by Runner of
  type hosted`) and they passed on rerun. Both `core-macos-x64` and
  `core-macos-arm64` (via `.github/workflows/core-macos.yml`) and both macOS
  build jobs are blocking, and the `ci-status` report fails if a job is
  skipped/cancelled. Release secrets/runner capacity must be confirmed by
  maintainers before a production release; see `docs/ci-testing-matrix.md`.
- Homebrew/install-method alignment and a full in-app macOS self-update remain
  future roadmap work. macOS 3.3 ships manual-update policy only (in-app
  updates disabled, beta channel isolated; see `docs/macos-beta-testing.md`).
- Physical Apple Silicon/Intel hardware validation and the Intel Touch Bar
  external beta are **not complete** until reported as passed in
  `docs/macos-beta-testing.md`; automated CI does not substitute for them.
