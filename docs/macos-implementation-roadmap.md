# macOS Support Implementation Roadmap

Companion to `docs/macos-audit.md`. Branch: `feat/macos-support`.
This is the roadmap; see each step's status note and the companion documents
for implemented work (Steps 1–8 have landed on this branch; the multi-platform
CI/CD/testing infrastructure is documented in `docs/ci-testing-matrix.md` and
`docs/macos-beta-testing.md`).

Status update (3.3b3): macOS ARM64/x86_64 native backend, application
integration, optional Touch Bar (Intel MacBook Pro), app bundle packaging and
beta/stable channel branding are implemented; the CI matrix covers Windows
x86_64/ARM64, Linux x86_64/ARM64 and macOS ARM64/x86_64. The `utunws2`
zapret2 engine (utun + PF route-to + BPF) is implemented on this branch with
one-shot administrator setup and a root cleanup watchdog; see
`docs/macos-networking-backend.md`. Physical macOS hardware validation
(including native `utunws2` traffic), physical Touch Bar testing, Developer
ID/notarization confirmation and the external Intel beta remain open gates and
are reported as pending, not passed.

Each step must keep Linux x86_64/ARM64 and Windows x86_64 green, stay on the
single `feat/macos-support` branch, and commit completed units separately.
Steps are ordered by dependency; steps 3 and 5 may run in parallel once step 2
is in place. Do not mark any macOS capability as supported until it passes on
both Apple Silicon and Intel hosts and in blocking CI.

## Step 0 — Native baseline and CI truth

Goal: prove the current tree on macOS instead of hiding failures behind a
non-blocking Intel job.

- Add an Apple Silicon macOS runner (`macos-14`/`macos-15` or current
  equivalent; verify labels) and keep an Intel x86_64 runner
  (`macos-13`/`macos-15-intel`). Prefer a reusable `core-macos.yml` called
  twice, mirroring `core-linux.yml`.
- Run `cargo fmt --all --check`, `cargo clippy --workspace --all-targets -- -D warnings`,
  `cargo test --workspace` natively on both arches.
- Build the PyO3 extension with `maturin` on both arches, install it, run
  `python -m compileall` and the Python test suite with an offscreen Qt
  platform; add macOS skip markers for Linux/Windows-only tests.
- Record every failure; fix only genuine portability bugs or add guarded skips
  where a test is platform-specific. Remove `continue-on-error` once green.
- Confirm existing Linux/Windows workflows and test suites are unchanged.

Exit criteria: both macOS jobs pass Rust + PyO3 + Python suites natively and
are blocking; `docs/macos-audit.md` assumptions about current macOS compilation
are either confirmed or corrected.

Status update (CI/CD infrastructure): the shared blocking
`.github/workflows/core-macos.yml` runs Rust + PyO3 + full Python suites and
mocked Touch Bar tests on native `macos-15` (arm64) and `macos-15-intel`
(x86_64) runners; `ci-status` reports automated/hardware/beta boundaries
explicitly. The dedicated Intel beta pre-release workflow and manual test guide
are in `docs/macos-beta-testing.md`. Physical hardware/Touch Bar validation
remains pending external beta feedback.

## Step 1 — Platform abstraction and capability model

Goal: make OS differences explicit in the core contract before adding macOS
behaviour.

- Extend `PlatformCapabilities`/platform info with engine/capture availability,
  capture kind, privilege mechanism, autostart kind, DNS backend, firewall
  backend, install/update kind (Rust trait and Python/runtime exposure).
- Keep `cfg(target_os)` out of `zen-core`/`zen-supervisor` domain logic; keep
  `MacosSystem` behind the trait. Verify supervisor compiles and behaves on
  macOS with no Linux-only assumptions (`privileged` module already gated).
- Decide and implement the `Dialect::Macos` contract: no silent fallback to
  `nfqws2` capabilities on macOS; either a future macOS engine dialect or an
  explicit unsupported-capture state surfaced to `components.py`.
- Add fake-runner/unit tests for capability reporting on all platforms; keep
  existing Linux/Windows tests unchanged.

Exit criteria: capability matrix test passes on Linux, Windows and macOS;
macOS is never classified as Linux or advertised as having a capture engine by
accident.

## Step 2 — macOS paths, profile layout and host utilities

Goal: make the app run correctly as a macOS bundle in a sensible profile.

- Unify macOS directories across Rust (`zen-core::paths`,
  `zen-platform/src/macos/cache.rs`) and Python (`platform_compat.user_data_root`,
  `user_config_root`, `user_cache_root`, `system_cache_root`): e.g.
  `~/Library/Application Support/Zapret-Zen`, `~/Library/Caches/Zapret-Zen`,
  `~/Library/Logs/Zapret-Zen` (pick exact names once, document them).
- Fix `.app` resource resolution: `runtime_env.packaged_install_root()` /
  `packaged_resource_root()` and `bootstrap.py` `_is_system_install()` for a
  macOS Nuitka `.app` (`Contents/MacOS` vs `Contents/Resources`), without
  changing Linux/Windows layout or legacy migrations.
- Autostart: add macOS LaunchAgent (`~/Library/LaunchAgents/<reverse-dns>.plist`)
  create/remove/validate, bootstrap/bootout via `launchctl` or SMAppService,
  and wire `AutostartManager` to it; keep Windows/Linux branches intact.
  Do not write XDG `.desktop` files on macOS.
- Desktop integration: skip XDG `.desktop`/icon sync on macOS in `app.py` and
  `desktop_integration.py`; add `.icns`/app icon handling and review macOS
  menu/Dock/reopen behavior in PySide6 (no GUI framework change).
- Detached process helpers: remove `pkexec`/`setsid` assumptions on macOS in
  `zen-platform/src/process.rs` and Python helpers; use POSIX-safe spawn or
  launchd for macOS.
- Fix Telegram `.app` discovery and probe argument differences (notably
  `ping -W` units) with tests.

Exit criteria: GUI boots from a macOS build with state under `~/Library`,
macOS autostart round-trips, no XDG files created, Linux/Windows tests pass.

## Step 3 — Privileges, hosts, DNS and PF/QUIC (no capture engine)

Status update (STEP 2 networking backend): the Rust host networking backend is
implemented and documented in `docs/macos-networking-backend.md` (DNS via
`networksetup`/`scutil`, explicit routes via `route`, PF anchor/managed
`/etc/pf.conf` lifecycle, launchd health/start/stop, state journal and Network
Extension assessment). The persistent privileged helper and real-hardware
verification remain open blockers; no capture engine is claimed.

Goal: real macOS system integration for the non-engine features.

- Choose and implement macOS privileged mechanism:
  - `SMAppService` (macOS 13+) root daemon/agent, or
  - signed root LaunchDaemon installed by pkg/installer + authenticated IPC,
  - one-shot Authorization/`osascript` only where persistent service is not
    needed.
  Define the minimum supported macOS version accordingly and record it.
- Implement a signed macOS privileged helper (separate from the Linux
  `zen-privileged` target) with secure IPC peer validation (code-signing
  requirement/audit token, no trusting user-writable paths), command allowlist,
  idempotent install/uninstall/cleanup.
- `/etc/hosts`: write through the helper (atomic write, backup/restore,
  permission checks), never direct unprivileged `std::fs::write`.
- DNS: add macOS backend (`networksetup -getdnsservers`/`-setdnsservers`,
  `scutil --dns`, `dscacheutil -flushcache`, `killall -HUP mDNSResponder`)
  with snapshot/apply/restore/reset; gate UI explicitly; do not run Linux
  commands on macOS.
- PF/QUIC: fix anchor activation/enablement (referenced anchor in active
  ruleset, PF enabled, root via helper), validate with `pfctl -sr` /
  `pfctl -a zapret-zen -sr` and real traffic; implement persistent restore
  without clobbering `/etc/pf.conf`; clean up on stop/crash.
- Add tests using fake command runners and macOS-only integration tests that
  run without root where possible; document root-required checks as an explicit
  real-hardware gate.

Exit criteria: on a real macOS host, hosts update, DNS apply/restore and QUIC
block work and clean up; helper install/uninstall leaves no residue; Linux
polkit/helper code untouched.

## Step 4 — Networking feasibility spike (decision gate)

Goal: decide, with evidence, whether 3.3 macOS includes packet interception.

- Verify Apple Developer Program access, Network Extension capability/
  provisioning profile and system extension signing on a test bundle.
- Build minimal spikes:
  1. `NETransparentProxyProvider` system extension (macOS 11+) — verify
     activation, flow handling, what can/cannot be manipulated.
  2. `NEPacketTunnelProvider` system extension — verify packet access, user
     approval, limits, whether a user-space TCP/IP stack + strategy logic is
     feasible.
  3. `pf` + `utun`/userspace transparent proxy prototype — verify routing,
     original-destination handling, TCP/UDP/QUIC behaviour.
- Map existing strategy features (hostlists, TTL/fragment/fake, QUIC, TCP/UDP,
  per-process/per-domain rules) to what each option supports.
- Write a short decision record: chosen option (or Option D — no engine in
  3.3), required OS minimum, distribution channel (Developer ID vs App Store),
  entitlements/profiles, effort/risks, and what the UI/README will claim.
- Do not start large engine implementation before this record is accepted.

Exit criteria: documented spike results with real measurements and an explicit
3.3 scope decision; no unsupported feature claims.

## Step 5 — Packaging and distribution foundation

Status update (STEP 5 packaging): implemented in `scripts/build_macos_app.sh`,
`scripts/package_macos.py`, `scripts/sign_macos_app.py`,
`scripts/validate_macos_bundle.py`, `packaging/macos/`, and the reusable
`.github/workflows/macos-build.yml` called from `ci.yml` and `release.yml`.
Separate native arm64/x86_64 builds, `.icns`, `Info.plist`, entitlements,
pinned `tg-ws-proxy-rs` assets, ad-hoc/Developer ID signing, conditional
notarization, ZIP/DMG artifacts and validation are wired. No physical Mac build
or real Developer ID/notary verification has been performed in this
environment; see `docs/macos-packaging.md` for the honest status and remaining
limitations.

Goal: produce a runnable, signed macOS app bundle per architecture.

- Add `scripts/build_macos_app.sh` (or equivalent) mirroring the Linux bundle
  pipeline: build sidecar, PyO3 module, macOS helper/extension, Nuitka `.app`,
  copy runtime assets/strategies/ui_assets/themes/sample_data/translations,
  `Info.plist`, `.icns`, license/notices.
- Resolve resource layout inside `Contents/MacOS`/`Contents/Resources`; verify
  packaged runtime detection (`is_packaged_runtime`, `packaged_install_root`,
  `packaged_resource_root`) and update paths/state.
- Verify Mach-O architecture for every bundled binary with `file`/`lipo`;
  decide per-arch vs `universal2`; ensure PySide6/Qt frameworks and PyO3 `.so`
  are included and signed.
- Add signing/notarization/staple scripts for release:
  sign inner binaries → helper/extension → `.app` with hardened runtime and
  entitlements; `codesign --verify --deep --strict`; build `.dmg`/`.zip`
  (and `.pkg` if a LaunchDaemon/installer is used); notarize with
  `notarytool`; staple; validate with `spctl --assess` and Gatekeeper launch.
- Add CI build job (ad-hoc signing for smoke) and release jobs (Developer ID
  secrets: certificate/keychain, provisioning profiles, notarytool API key)
  for arm64 and x86_64; upload arch-tagged artifacts and add macOS assets to
  `SHA256SUMS.txt`, attestations, labels, release notes and mirror checks.
- Update `README.md` platform table and docs only after first verified build.

Exit criteria: notarized `.dmg`/`.zip` launches on clean Apple Silicon and
Intel Macs; bundle contents/plist/entitlements validated in CI; existing
Linux/Windows releases unaffected.

## Step 6 — Install method, updates and Homebrew alignment

Goal: macOS installations report their real method and update safely.

- Extend `zen-core::install::InstallMethod` / Python `InstallMethod` with
  macOS packaged/Homebrew/App Store detection and asset naming/matching
  (`TargetArch` macOS helpers, `SHA256SUMS.txt` parsing), plus tests for
  x86_64/aarch64.
- Remove the “non-linux → Windows” classification in
  `install_method.py`, `zen-py/src/lib.rs` and `Zen-core` probes.
- Treat Homebrew installs on macOS (`/opt/homebrew/Cellar`, `/usr/local/Cellar`)
  as package-manager-managed (`brew upgrade`), not in-place self-updates.
- Implement safe macOS self-update policy (signed bundle replacement with
  rollback, or block in-app update and defer to Homebrew/App Store); handle
  App Translocation and read-only `/Applications`; add `update_guard` macOS
  support and tests.
- Ensure uninstall path/cleanup is documented and works (app, LaunchAgent/
  LaunchDaemon, helper, PF anchor, state directories).

Exit criteria: update/skip logic unit-tested for every macOS method; no
Windows asset is ever selected on macOS; real update/reinstall tested on both
arches.

## Step 7 — Engine integration only if the Step 4 gate passes

Goal: implement the selected packet-interception path or ship Option D.

- If Network Extension selected:
  - Add the system extension target (signed, entitlements/provisioning profile),
    activation via SystemExtensions, XPC control channel from the app/supervisor.
  - Implement the engine as a Rust library reusing `zen-core` strategy
    compilation/heuristics where applicable; do not expect to reuse `nfqws2`.
  - Add DNS proxy/provider if in scope, hostlist/strategy coverage, logging and
    failure recovery; map unsupported strategies to explicit warnings.
  - Update `Dialect`, capabilities, supervisor capture flow, Python UI states
    and diagnostics; add end-to-end traffic tests on Apple Silicon and Intel.
- If Option D (non-engine):
  - Gate engine actions in UI/supervisor with a clear capability message;
    keep strategy/routing/mod management usable; ensure no fake `nfqws2`
    start path is reachable.
  - Update README/wiki/diagnostics to state macOS captures are unavailable.
- Either way: keep Linux/Windows engine paths unchanged and re-run their suites.

Exit criteria: only verified capabilities are advertised; real traffic tests
pass on both arches for any implemented capture path (or explicit
unsupported state verified in Option D).

## Step 8 — Final verification, documentation and PR

- Full matrix on real hardware/VM: macOS ARM64 and Intel (install from
  `.dmg`/`.pkg`, Gatekeeper launch, first run, state paths, autostart, hosts,
  DNS snapshot/apply/restore, QUIC block, helper install/uninstall, update/
  rollback, clean uninstall, sleep/wake, logs/diagnostics).
- Re-run Linux x86_64/ARM64 and Windows x86_64 CI/build/tests; confirm no
  regressions and no cross-platform file leaks in packages.
- Confirm Apple notarization acceptance and document required secrets/permissions
  for maintainers in release docs.
- Update `docs/macos-audit.md` status/roadmap checklists, `README.md` supported
  platforms and known limitations, `.github/release-notes/` for 3.3, and add
  regression tests for every fixed macOS issue.
- Only then open/merge the PR from `feat/macos-support`; keep commits focused
  and do not create additional branches unless explicitly approved.

## Open questions to answer in steps 4–5

- Minimum macOS version to support (driven by PySide6/Qt wheels and chosen
  Network Extension/SMAppService/SystemExtensions APIs).
- Distribution channel: Developer ID direct download only, or also Mac App
  Store (which forces sandbox + app-extension shape).
- Whether a macOS `tg-ws-proxy-rs` upstream binary exists for both arches or
  must be built/maintained separately.
- Whether `universal2` or separate per-arch artifacts are shipped (and how
  Homebrew cask/formula and mirror size limits handle them).
- Whether the 3.3 macOS release ships an engine or only host/UI/proxy/DNS
  features (decision from Step 4).
