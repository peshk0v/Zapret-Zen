# Linux ARM64 (AArch64) Technical Audit

Branch: `feature/linux-arm64-support` (from `origin/main` at `d9c5d95`).
Scope: native Linux ARM64 support for the existing application, build and
release pipeline — no separate fork, no duplicated code.

## 1. Current ARM64 compatibility

| Area | State | Notes |
| --- | --- | --- |
| Rust core (`core-rs/*`) | Architecture-neutral | Pure-Rust deps (`serde`, `serde_json`, `sha2`, `idna`, `flate2`, `tar`, `thiserror`, `libc`), PyO3 `abi3-py311`. No x86-specific code or intrinsics. |
| Rust `TargetArch` (asset rules) | Already ARM64-aware | `zen_core::install::TargetArch::{X86_64, Aarch64}`, `parse()` accepts `aarch64`/`arm64`; `linux()` → `aarch64`; `windows()` → `arm64`; `expected_asset_name`/`asset_matches` are generic. `current_target_arch()` uses `std::env::consts::ARCH`. |
| Rust privileged helper (`zen-privileged`) | Architecture-neutral | Linux-only `libc`, no arch-specific code; nftables/NFQUEUE logic is CPU-agnostic. |
| Python UI (`src/zapret_zen`) | Mostly ready | `services/install_method.py` already maps `arm`/`aarch64` to `aarch64`; `expected_asset_name` builds names from the arch argument; `dev_components.py` only handles Windows arm64. |
| Runtime Lua/lists/strategies | Portable | Tracked payloads (`zapret2-linux/lua`, `lists`, `strategies/*-linux`) are text; `.bin` blobs are arch-neutral. |
| `runtime/zapret2-linux/bin/nfqws2` | **x86-64 only** | Not tracked (gitignored); built locally from zapret2 sources by `scripts/build_nfqws2.sh`; build script has no arch gate but is native-only. Prebuilt copy in this tree is x86-64 ELF. |
| `runtime/zapret2-linux/lib/*.so*` | **x86-64 only** | Collected via `ldd` from the build host; requires an aarch64 build host to produce aarch64 `.so` files. |
| `runtime/tg-ws-proxy-rs` | **x86-64 only** | Downloaded prebuilt binary (`tg-ws-proxy-x86_64-unknown-linux-musl.tar.gz`); upstream publishes an `aarch64-unknown-linux-musl` asset, but `build_linux_bundle.sh` leaves `TG_RS_SHA256` empty for aarch64. |
| `runtime/tg-ws-proxy` (Python) | Portable | Pure Python proxy sources. |
| `scripts/build_linux_bundle.sh` | Partially ready | Forwards `ARCH` from `uname -m`; `x86_64` RUSTFLAGS baseline only for x86_64; aarch64 branch exists for tg-ws-proxy-rs asset but without checksum. |
| `scripts/package_linux.py` | Partially ready | `.deb` arch map already has `aarch64 → arm64`; `.rpm` map has `aarch64 → aarch64`; tar.gz names use `${ARCH}`. AppImage path is **x86_64-only**. |
| `scripts/install_linux.sh` | **x86_64 only** | `detect_arch()` aborts for anything except `x86_64`/`amd64`. |
| CI (`.github/workflows/ci.yml`) | x86_64 only | `core-linux` runs on `ubuntu-latest`; `build-linux-x64` builds/tests only x86_64 artifacts. |
| Release (`.github/workflows/release.yml`) | x86_64 Linux only | `build-linux-x64` on `ubuntu-22.04`; job/asset paths, verification steps, upload lists, `label_release_assets.py`, and `publish-aur` hardcode `linux-x86_64`. |
| AUR PKGBUILDs | Mostly x86_64 | `zapret-zen-bin` and `zapret-zen-beta-bin` declare `arch=('x86_64')`; `zapret-zen-source` already declares `('x86_64' 'aarch64')` but is not published by the workflow. |
| Windows ARM64 | Supported, reusable pattern | `build-windows-arm64` job on `windows-11-arm`, MSVC `arch: arm64`, Nuitka native build, separate artifact, `prepare_nuitka_release.py --arm64-source`, Inno Setup `ArchitecturesAllowed=x64compatible arm64` with per-arch payload selection, `label_release_assets.py` Windows ARM64 label. |

Windows ARM64 does **not** imply Linux ARM64 readiness: the Windows engine
(`winws2` + WinDivert) and the Linux engine (`nfqws2` + nftables/NFQUEUE) are
separate binaries with separate packaging/tooling. Only the architectural
pattern is reusable (native per-arch runner → arch-tagged artifact → shared
packaging with arch-aware naming).

## 2. Unsupported dependencies / blocker points

1. **`scripts/package_linux.py` AppImage path**
   - `build_appimage()` explicitly fails for any arch except `x86_64`/`amd64`.
   - `APPIMAGE_TOOL_URL` / `APPIMAGE_TOOL_SHA256` are pinned to `appimagetool-x86_64.AppImage`; `APPIMAGE_RUNTIME_URL` / `APPIMAGE_RUNTIME_SHA256` to `runtime-x86_64`.
   - `build_appimage()` sets `env["ARCH"] = "x86_64"` unconditionally.
   - `_verify_x86_isa_baseline()` uses x86 `ISA needed:` notes (vacuous on aarch64) and its error text is x86-specific; should be gated to x86_64.
   - `_verify_appimage()` executes the produced AppImage via `--appimage-extract` — works natively on an aarch64 build host, not on x86_64 without emulation.
2. **`scripts/install_linux.sh`** — `detect_arch()` rejects `aarch64`/`arm64`.
3. **`scripts/build_linux_bundle.sh`** — tg-ws-proxy-rs aarch64 asset has no pinned SHA-256 (empty string disables verification); `RUSTFLAGS` baseline is x86-only.
4. **CI / release workflows** — no aarch64 Linux runner job; all Linux artifact paths, checks and labels are `x86_64` literals; `publish-aur` downloads `linux-x86_64.tar.gz`.
5. **`packaging/aur/zapret-zen-bin` & `zapret-zen-beta-bin`** — `arch=('x86_64')` only; AUR workflow does not generate aarch64 checksums.
6. **Prebuilt engine/tool binaries in the working tree** (`nfqws2`, `lib/*.so*`, `tg-ws-proxy-rs`) are x86-64 and gitignored; nothing x86-specific is committed, but every ARM64 bundle needs a native aarch64 build host to produce them.
7. **Dependencies to verify on an aarch64 host**: PySide6 6.12.x manylinux aarch64 wheels; Nuitka standalone with PySide6 plugin on aarch64; `maturin`/PyO3 `abi3-py311` wheel build; zapret2 (`nfqws2`) compile and runtime on aarch64; Ubuntu 22.04 arm64 packages (`libluajit-5.1-dev`, `libnetfilter-queue-dev`, `libnfnetlink-dev`, `libmnl-dev`, `libcap-dev`, `zlib1g-dev`, `libpcap-dev`); `appimagetool` availability for aarch64 (upstream `type2-runtime` publishes `runtime-aarch64`; `appimagetool` aarch64 binary must be verified or built).

## 3. Required source changes

- None required in Rust domain logic for asset selection/updater: `TargetArch`
  and `current_target_arch()` already handle aarch64. Add tests/fixtures for
  aarch64 asset names where missing (Rust `expected_asset_name` tests use
  x86_64 only; Python already has an aarch64 tar.gz case).
- No Python UI changes required for arch detection (`install_method.py`
  already maps `aarch64`); verify `InstallContext.target_arch` fallbacks when
  the native module is absent.
- `scripts/install_linux.sh`: accept `aarch64|arm64` in `detect_arch()`
  (`ARCH="aarch64"`), update the fatal message, keep asset naming through
  `${ARCH}`.
- `scripts/package_linux.py`:
  - Gate `_verify_x86_isa_baseline()` to x86_64; add an ELF `e_machine` check
    against the requested arch so wrong-arch binaries fail packaging.
  - Parameterize AppImage tool/runtime URLs, checksums and `env["ARCH"]` by
    `arch`; add aarch64 pins (or keep AppImage explicitly x86_64-only for the
    first ARM64 milestone if no verified aarch64 appimagetool exists).
  - `.deb`/`.rpm` arch mappings already handle aarch64; keep Debian `arm64`
    naming (`zapret-zen-vX-linux-aarch64.deb`, `Architecture: arm64`).
- `scripts/build_linux_bundle.sh`: pin the aarch64 `tg-ws-proxy-rs` SHA-256
  for the chosen release; keep the nfqws2 build native (no cross-compile);
  ensure the x86 baseline flag stays x86-only (aarch64 default generic target
  is the baseline).
- `scripts/build_nfqws2.sh`: only the x86 `-march=x86-64` optimization path
  exists; aarch64 falls back to `-Os` (fine). Verify the helper produces and
  bundles an aarch64 `nfqws2` and reports its architecture.
- No source changes to `src/zapret_zen` platform integration (nftables, polkit,
  paths, AppImage detection are arch-independent).

## 4. Required build-system changes

- Add an aarch64 Linux CI job (e.g. `core-linux-arm64` on an arm64 Ubuntu
  runner: `cargo fmt`/`clippy`/`test` + `nfqws2` build; plus Python tests).
- Extend `scripts/build_linux_bundle.sh` usage in CI to a native arm64 runner
  (e.g. `ubuntu-22.04-arm` for glibc 2.35 baseline parity if available) and
  produce `zapret-zen-vX-linux-aarch64.{tar.gz,deb,rpm}` (+ `Zapret-Zen-aarch64.AppImage`
  if AppImage tooling is verified).
- Add `build-linux-arm64` job to `.github/workflows/release.yml` (mirroring
  `build-windows-arm64`): native arch build, artifact upload
  (`zapret-zen-linux-arm64`), verification step parameterized by arch.
- Parameterize Linux artifact names/checks in `release.yml` and `ci.yml`
  instead of hardcoding `x86_64`; include aarch64 assets in upload/verify
  lists and `SHA256SUMS.txt`.
- Update `.github/scripts/label_release_assets.py` with aarch64 Linux asset
  labels (and its tests in `tests/test_release_metadata.py`).
- `publish-aur`: resolve the asset per arch (`linux-x86_64`/`linux-aarch64`),
  set `arch=('x86_64' 'aarch64')` and per-arch checksums in the prebuilt
  PKGBUILDs (or keep AUR x86_64-only and gate explicitly).
- Update README supported-platforms table and build/packaging docs.

## 5. Potential runtime limitations

- No aarch64 code paths in the app itself; the engine is generic Linux C
  (`nfqws2`) and Rust (`zapret-zen-core`, privileged helper).
- Performance/behavior of `nfqws2` on aarch64 must be validated on real
  hardware/VM (kernel nftables + NFQUEUE), including the `--self-test` hook
  and strategy payloads.
- AppImage on aarch64 depends on verified `appimagetool`/`type2-runtime`
  aarch64 binaries; if unavailable, ship `.deb`/`.rpm`/`.tar.gz` first and
  keep AppImage x86_64-only with a clear failure message.
- AUR on Arch Linux ARM is a separate ecosystem from Arch Linux x86_64;
  prebuilt `-bin` packages need aarch64 assets and checksums before declaring
  aarch64.
- Builds remain native-only (Nuitka + `nfqws2` compile + core self-test);
  cross-compilation from x86_64 is not a viable shortcut without emulation.
- Windows-only features (DNS manager, YouTube WS profile) remain Windows-only
  and are unaffected.

## 6. Proposed implementation sequence

1. **Baseline & tooling audit** (this document), committed on the feature
   branch.
2. **Scripts**: add aarch64 to `install_linux.sh`; make `package_linux.py`
   arch-aware (ELF machine check, gated x86 ISA baseline, aarch64 AppImage
   params or explicit x86-only AppImage); pin aarch64 `tg-ws-proxy-rs` SHA-256
   in `build_linux_bundle.sh`; verify `build_nfqws2.sh` aarch64 build.
3. **Rust/Python asset-rule tests**: add aarch64 asset-name/update tests;
   keep updater behavior arch-generic.
4. **CI**: add aarch64 Linux test/build job (cargo + Python + nfqws2).
5. **Release**: add `build-linux-arm64` job, parameterize artifact
   verification/upload/labels, extend `SHA256SUMS.txt`, update AUR handling
   (x86_64/aarch64 or explicit gate), update README/docs.
6. **Verification**: build and package natively on an aarch64 Linux host/VM;
   verify ELF arch of every bundled binary, core `--self-test`, bundle/GUI
   launch smoke test, install/update path from `install.sh`.
7. **PR**: open only after all stages and local verification are complete.
