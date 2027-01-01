# Multi-Platform CI/CD and Testing Matrix

Branch: `feat/macos-support`. Companion to `docs/macos-packaging.md`,
`docs/macos-touchbar.md` and `docs/macos-beta-testing.md`.

This document describes the automated testing infrastructure for Zapret-Zen
3.3. It is intentionally explicit about what CI proves and what it cannot
prove: a green matrix means the automated code tests and build/packaging
validation passed on native runners, **not** that physical hardware, Touch Bar
or external beta testing passed.

## 1. Platform matrix and native runners

| Platform | Architecture | Primary native runner | Build/test jobs |
| --- | --- | --- | --- |
| Windows | x86_64 | `windows-latest` (Windows Server x64) | `core-windows`, `build-windows-x64` |
| Windows | ARM64 | `windows-11-arm` (Windows 11 ARM64) | `core-windows-arm64`, `build-windows-arm64` |
| Linux | x86_64 | `ubuntu-latest` for core tests; `ubuntu-22.04` for package build (glibc 2.35 baseline) | `core-linux`, `build-linux-x64` |
| Linux | ARM64 | `ubuntu-24.04-arm` (native aarch64) | `core-linux-arm64`, `build-linux-arm64` |
| macOS | ARM64 | `macos-15` (Apple Silicon arm64) | `core-macos-arm64`, `build-macos-arm64` |
| macOS | x86_64 | `macos-15-intel` (Intel x86_64) | `core-macos-x64`, `build-macos-x64` |

Runner investigation (as of this step, verified against GitHub's official
hosted-runner documentation and `actions/runner-images`):

- GitHub currently offers standard native macOS runners for both Intel
  (`macos-15-intel`, `macos-26-intel`) and Apple Silicon (`macos-15`,
  `macos-26`, `macos-latest`). The workflows pin `macos-15` and
  `macos-15-intel` rather than `macos-latest`, because `-latest` migrates
  between macOS versions.
- Standard Linux ARM64 runners (`ubuntu-24.04-arm`, `ubuntu-22.04-arm`) and
  Windows ARM64 (`windows-11-arm`) are part of the six-target matrix. Windows
  ARM64 runs the same Rust/Python checks and Nuitka build as x86_64 on the
  native `windows-11-arm` runner; the release workflow also builds Windows
  ARM64 portable/installer payloads. Physical Windows ARM64 hardware is still
  not tested, and `tg-ws-proxy-rs` has no upstream Windows ARM64 binary yet
  (the Python worker fallback is used).
- No runner is assumed to be available on every plan or repository. Standard
  runners are free/unlimited on public repositories; on private repositories
  they consume the account's included Actions minutes and macOS runner usage
  is billed at a higher rate. This repository is public, but forks/private
  mirrors may see minute consumption. The workflows use standard hosted
  runners only (no larger/paid runners) and pin job timeouts.
- The developer does not need Mac hardware or a macOS VM: macOS builds and
  tests run on GitHub-hosted native macOS runners. The only physical-hardware
  work is the external Intel MacBook Pro beta test described in
  `docs/macos-beta-testing.md`.

## 2. Workflow overview

| Workflow | Trigger | Purpose |
| --- | --- | --- |
| `.github/workflows/ci.yml` | Push to main/beta/feat/fix/codex, PRs, `workflow_dispatch` | Full six-target automated CI; no write permissions; final `ci-status` report job |
| `.github/workflows/core-linux.yml` | Reusable (`workflow_call`) | Native Linux Rust fmt/clippy/test, PyO3 build, nfqws2 runtime build |
| `.github/workflows/core-windows.yml` | Reusable (`workflow_call`) | Native Windows Rust fmt/clippy/test, PyO3 build and full Python suite for x86_64 and ARM64 |
| `.github/workflows/windows-build.yml` | Reusable (`workflow_call`) | Native Windows Nuitka build, PE architecture/channel checks and artifact upload for x86_64 and ARM64 |
| `.github/workflows/core-macos.yml` | Reusable (`workflow_call`) | Native macOS Rust fmt/clippy/test, PyO3 + sidecar build, Mach-O/dependency checks, macOS tests, mocked Touch Bar tests, full Python suite |
| `.github/workflows/linux-build.yml` | Reusable | Native Linux bundle/AppImage/deb/rpm build, packaging verification and full Python tests |
| `.github/workflows/macos-build.yml` | Reusable | Native macOS `.app` build, signing/ad-hoc status, Mach-O/dependency/channel checks, ZIP/DMG validation, packaged smoke test, optional pre-release publication |
| `.github/workflows/macos-beta.yml` | Manual `workflow_dispatch` | Clearly marked Intel (x86_64) Touch Bar beta build: beta version validation, `beta` channel, GitHub pre-release only |
| `.github/workflows/release.yml` | Tags / manual | Stable/beta releases; passes the resolved stable/beta channel to Windows, Linux, macOS builds and channel-specific Homebrew files |

Job dependencies and failure propagation:

- `ci.yml` runs the platform jobs and builds in parallel to save minutes.
- `ci-status` has `if: always()` and `needs` every job; it fails if any job
  fails, is cancelled/timed out, is missing or is skipped. Skipped jobs are
  not silently treated as validated.
- Build jobs are only published from `release.yml`/`macos-beta.yml` when all
  preceding build/validation steps succeeded. `ci.yml` has read-only
  permissions (`contents: read`) and never publishes releases or pushes tags.
- Caches (`Swatinem/rust-cache@v2` for `core-rs`, pip cache keyed on
  `pyproject.toml`) are scoped per runner/OS/architecture by the actions;
  build outputs are not cached across architectures.
- Artifacts and reports use a 14-day retention for CI builds; beta distribution
  assets are attached to GitHub pre-releases instead of relying on short-lived
  artifacts.

## 3. Tests executed per platform

Automated tests passed / failed are reported by GitHub Actions and summarized
by the `ci-status` job:

- **Rust core (all six targets):** `cargo fmt --all --check`,
  `cargo clippy --workspace --all-targets -- -D warnings`,
  `cargo test --workspace`, native PyO3 extension build and sidecar
  `--self-test` where the job builds it.
- **Windows x86_64 and ARM64:** Rust checks, PyO3 + Nuitka build, Python suite
  including routing UI tests, Rust core presence in the dist, PE machine type
  verification (x64/ARM64), ProductName/channel metadata and SignPath
  placeholder. Windows ARM64 uses the Python `tg-ws-proxy` worker fallback
  because no upstream Windows ARM64 `tg-ws-proxy-rs` binary exists yet.
- **Linux x86_64 and ARM64:** Rust core checks via `core-linux.yml`;
  `linux-build.yml` builds the bundle and packages, lints scripts (`bash -n`,
  `shellcheck`), checks Python syntax, runs the full Python suite with
  `QT_QPA_PLATFORM=offscreen`, verifies ELF/package architectures and contents,
  and performs a headless packaged AppImage startup smoke test on the native
  host.
- **macOS ARM64 and x86_64:** `core-macos.yml` verifies the native runner
  architecture, runs Rust fmt/clippy/tests, builds PyO3 and the Rust sidecar,
  checks `lipo -archs` slices and `otool -L` dependencies (no Homebrew leaks),
  runs macOS platform/packaging tests, explicit Touch Bar mock tests and the
  full Python suite. `macos-build.yml` builds `Zapret-Zen.app` (stable) or `Zapret-Zen Beta.app` (beta), verifies the
  Info.plist build channel, Mach-O architecture and dependencies, validates the
  staged bundle and both ZIP and DMG (including extraction validation on
  macOS), runs the packaged `--diagnose-window` smoke test with an isolated
  `HOME`/`TMPDIR` and `QT_QPA_PLATFORM=offscreen`, and runs
  `scripts/smoke_macos_capture.py` as root to start `utunws2`, verify `utun50`,
  the PF `route-to` anchor and watchdog teardown on the hosted macOS runner.
- **Packaging validation:** `validate_macos_bundle.py --strict-native-tools`
  checks bundle metadata/structure/resources, absence of Linux/Windows payloads,
  every Mach-O file's architecture, external dylib/rpath dependencies, code
  signature state and ZIP/DMG integrity/contents.
- **Touch Bar automated tests:** capability detection (non-macOS, Apple
  Silicon, Rosetta, Intel without Touch Bar, unknown model, old macOS, missing
  PyObjC/AppKit, environment opt-out), mocked AppKit interactions, state
  mapping/synchronization, duplicate-tap guard, fallback to `NSApplication`
  windows, window-provider exception fallback, and graceful degradation. These
  run on both macOS architectures in `core-macos.yml`.

## 4. Test status categories

| Category | Meaning | Where it is reported |
| --- | --- | --- |
| **Automated tests passed** | All required jobs succeeded on their native runners. | `ci-status` table row `PASSED`; final line `AUTOMATED CI PASSED` (code/tests/builds only) |
| **Automated tests failed** | Any job failed, timed out or was missing; the report job fails the workflow. | `ci-status` row `FAILED`; workflow exit status 1 |
| **Tests skipped because of runner limitations** | A matrix job was skipped (e.g. runner unavailable/dependency skipped). Marked `SKIPPED (not validated)` and treated as a gate failure. | `ci-status` table row; job log |
| **Tests requiring physical hardware** | Physical Apple Silicon/Intel Mac, real traffic/DPI, real DNS/route/PF/autostart behavior, Gatekeeper UX and Touch Bar rendering/input. Automated hosted-runner smoke covers build, `utun50`/PF anchor setup and watchdog teardown, but not physical-hardware validation. Always `NOT RUN` / `PENDING` in automated CI. | `ci-status` report and macOS job summaries; `docs/macos-beta-testing.md` |
| **Tests awaiting external beta feedback** | Intel MacBook Pro Touch Bar networking/UI/Touch Bar results from the external tester. | `ci-status` report (`AWAITING EXTERNAL BETA FEEDBACK`) and `docs/macos-beta-testing.md` |

A green `AUTOMATED CI PASSED` result does not mark a platform as fully
validated when physical hardware or external beta testing has not happened.
The `ci-status` job writes `ci-status-report.json` and a Markdown summary to
the workflow run.

## 5. Build artifacts produced

- **Windows x86_64:** `zapret-zen-ci-windows` artifact (Nuitka standalone
  `dist_nuitka/main.dist/**`).
- **Windows ARM64:** `zapret-zen-ci-windows-arm64` artifact (Nuitka ARM64
  standalone `dist_nuitka/main.dist/**`).
- **Linux x86_64:** `zapret-zen-linux-x64` artifact (`.tar.gz`, `.deb`, `.rpm`,
  AppImage).
- **Linux ARM64:** `zapret-zen-linux-arm64` artifact (native aarch64
  `.tar.gz`, `.deb`, `.rpm`, AppImage).
- **macOS ARM64:** `zapret-zen-macos-arm64` artifact + `-reports` artifact
  (`zip`, `dmg`, `signing-status.json`, validation reports).
- **macOS x86_64:** `zapret-zen-macos-x64` artifact + `-reports` artifact
  (`zip`, `dmg`, `signing-status.json`, validation reports).
- **Reports/logs:** `ci-status-report.json`, failed-test log artifacts on
  failure.
- **Intel beta:** `macos-beta.yml` uploads `zapret-zen-macos-x64-intel-beta`
  artifacts and publishes a GitHub **pre-release** with the x86_64 ZIP/DMG,
  `SHA256SUMS-macos-x86_64.txt` and `MACOS-BETA-TESTING.md`. It never creates a
  stable release or marks a build latest.

## 6. Known runner limitations

- macOS hosted runners are virtual machines without a physical Touch Bar;
  automated Touch Bar tests are mocked only.
- No physical Apple Silicon or Intel Mac is available in the development
  environment; the first complete macOS build/smoke validation happens in
  GitHub Actions, and real networking (DNS, routes, PF, LaunchAgent), GUI and
  Touch Bar behavior require the external beta hardware run.
- Hosted macOS runner capacity can vary. During final validation GitHub
  cancelled ARM64 jobs before runner acquisition due to capacity constraints;
  both passed on rerun. The job is blocking and the `ci-status` report fails if
  it is skipped or cancelled.
- Developer ID signing and Apple notarization require repository secrets; CI
  builds are honestly marked ad-hoc when secrets are absent.
- Runner availability and included-minute billing depend on repository
  visibility/plan; private forks may consume macOS minute multipliers.
- Hosted runners cannot validate Gatekeeper UX on a real user account or real
  network conditions; those are manual checklist items.
- Windows ARM64 CI runs on a hosted ARM64 VM, not physical ARM64 hardware.
  `tg-ws-proxy-rs` is not available for Windows ARM64 upstream, so the package
  uses the Python worker fallback; the native winws2/WinDivert path on ARM64
  still needs physical-device confirmation.
