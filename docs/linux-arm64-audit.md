# Linux ARM64 (AArch64) Technical Audit

Branch: `feature/linux-arm64-support` (from `origin/main` at `d9c5d95`).
Scope: native Linux ARM64 support for the existing application, build and
release pipeline — one shared codebase, no separate fork, no emulation.

## 1. Compatibility matrix

| Area | State | Notes |
| --- | --- | --- |
| Rust core (`core-rs/*`) | Architecture-neutral, AArch64 verified (emulated runtime) | Pure-Rust deps (`serde`, `serde_json`, `sha2`, `idna`, `flate2`, `tar`, `thiserror`, `libc`), PyO3 `abi3-py311`. No x86 intrinsics or `cfg(target_arch)` application paths. `cargo test --workspace` passes on an aarch64 userland under QEMU user-mode emulation; native ARM64 hardware/native CI run still pending. |
| Rust `TargetArch` (asset rules) | Already ARM64-aware | `zen_core::install::TargetArch::{X86_64, Aarch64}`, `parse()` accepts `aarch64`/`arm64`; `linux()` → `aarch64`; `windows()` → `arm64`; `expected_asset_name`/`asset_matches` are generic. `current_target_arch()` uses `std::env::consts::ARCH`. |
| Rust privileged helper (`zen-privileged`) | Architecture-neutral | Linux-only `libc`, no arch-specific code; nftables/NFQUEUE logic is CPU-agnostic. |
| Python UI (`src/zapret_zen`) | Ready | `services/install_method.py` maps `arm`/`aarch64` to `aarch64`; asset names derive from the arch argument; `dev_components.py` picks the aarch64 Linux `tg-ws-proxy-rs` asset (Windows arm64 remains intentionally unsupported in that dev helper). |
| Python dependencies | **Conditional on build baseline** | `PySide6 6.12.1`: x86_64 wheel is `manylinux_2_34`, **aarch64 wheel is `manylinux_2_39`** (verified on PyPI). Arm64 builds therefore need Ubuntu 24.04 (glibc 2.39) or another glibc ≥ 2.39 host; x86_64 keeps Ubuntu 22.04 (glibc 2.35). `certifi`, `pypresence` are pure Python; `Pillow` and `maturin` publish aarch64 wheels. |
| PySide/Qt | Ready with baseline split | Native PySide6 aarch64 wheel + Nuitka `--enable-plugin=pyside6` on an aarch64 host; Qt plugins are collected natively. `package_linux.py` bundling uses native `ldd`; the system-library filter matches `ld-linux-aarch64.so.1`. |
| Native libraries and shared objects | Portable, must be built natively | No ELF binaries are tracked in git (`git ls-files` check). `nfqws2` and its `lib/*.so*` are produced on the build host; aarch64 needs aarch64 `libnetfilter_queue.so.1`, `libnfnetlink`, `libmnl`, LuaJIT, `libcap`, `zlib`. |
| Network-related components | Native | `nfqws2` uses kernel nftables/NFQUEUE, CPU-agnostic; Python `tg-ws-proxy` is pure Python; `tg-ws-proxy-rs` uses the official `aarch64-unknown-linux-musl` binary; Discord RPC/probes/HTTP clients use portable sockets. |
| DNS functionality | Architecture-neutral | `runtime/dns_manager.py` is the Windows PowerShell helper; Linux DNS-related host writes and presets are path/command based with no arch assumptions. |
| Routing and system integration | Architecture-neutral | Rust routing modules are pure logic; nftables/iptables argv generation is generic; no `/lib64`, x86 paths or ISA-specific syscalls; FHS paths chosen by the app are architecture-independent. |
| Service management | Architecture-neutral | Engine lifecycle goes through the Rust privileged helper (`nft`, NFQUEUE, `nfqws2` staging); no arch-specific systemd units or binary names. |
| Installation and uninstallation | Prepared | `install_linux.sh` now accepts `aarch64|arm64` → `aarch64`; `package_linux.py` maps `.deb` to `arm64` and `.rpm` to `aarch64`; tar/asset names use `${ARCH}`. AUR prebuilt packages remain x86_64-only until per-arch checksums are published (installer avoids routing aarch64 hosts to them). |
| Automatic startup | Architecture-neutral | XDG autostart `.desktop` resolves the installed wrapper or the current AppImage path at runtime; no hardcoded binary names. |
| Update mechanism | Already ARM64-aware | Rust/Python asset selection, `SHA256SUMS.txt` parsing, AppImage staging and package-install commands are architecture-neutral; aarch64 asset names are covered by tests. |
| Build and packaging infrastructure | Implemented for x86_64 + aarch64 | `build_linux_bundle.sh` normalizes `arm64`/`amd64`, enforces native-host builds, applies x86-only `target-cpu=x86-64`, and pins the aarch64 `tg-ws-proxy-rs` checksum. `package_linux.py` validates ELF `e_machine`, gates the x86 ISA check to x86_64, validates `.deb`/`.rpm` payloads against the staged tree, verifies AppImage libraries/Rust self-tests/headless startup, and has verified aarch64 AppImage tool/runtime pins. CI/release `build-linux-arm64` jobs, labels, `SHA256SUMS.txt` coverage and README/docs are wired (AUR remains x86_64-only). |
| Prebuilt engine/tool binaries in working tree | Host-only, gitignored | `runtime/zapret2-linux/bin/nfqws2`, `runtime/zapret2-linux/lib/*.so*`, `runtime/tg-ws-proxy-rs` are not tracked; every ARM64 bundle must be built on a native aarch64 host. |

Windows ARM64 does **not** imply Linux ARM64 readiness: the Windows engine
(`winws2` + WinDivert) and the Linux engine (`nfqws2` + nftables/NFQUEUE) are
separate binaries with separate packaging/tooling. Only the architectural
pattern is reusable (native per-arch runner → arch-tagged artifact → shared
packaging with arch-aware naming).

## 2. Windows ARM64 reference

Inspected in `.github/workflows/ci.yml`, `.github/workflows/release.yml`,
`scripts/build_nuitka.ps1`, `scripts/build_installer.ps1` /
`scripts/build_inno_installer.ps1`, `scripts/prepare_nuitka_release.py` and
`.github/scripts/label_release_assets.py`:

- dedicated native runner (`windows-11-arm`), not emulation;
- native toolchain/config per arch (`MSVC arch: arm64`, Nuitka native build);
- separate arch-tagged artifact (`nuitka-win-arm64`), combined only in the
  shared packaging step;
- arch-aware artifact names/labels and a universal installer that selects the
  x64 or arm64 payload;
- packaging helpers receive both arch sources explicitly (`--arm64-source`).

Reusable for Linux: native arch runner, arch-tagged artifact, shared packaging
scripts with explicit `--arch`, arch-specific labels. **Not** reusable on Linux:
WinDivert/winws2 engine handling, Windows installer plumbing, and Windows
service/autostart integration.

## 3. Dependencies requiring replacement or configuration

1. **PySide6 6.12.x**: x86_64 uses `manylinux_2_34` (Ubuntu 22.04 / glibc
   2.35); aarch64 uses `manylinux_2_39` (Ubuntu 24.04 / glibc 2.39). Configure
   the ARM64 build and AppImage `APPIMAGE_GLIBC_BASELINE` for glibc 2.39. Do
   not try to install the aarch64 wheel on an older glibc host.
2. **AppImage tooling**: verified upstream pins for both arches are now in
   `scripts/package_linux.py`:
   - `appimagetool` 1.9.1: x86_64 `ed4ce84f…`, aarch64 `f0837e74…`;
   - `type2-runtime` 20251108: `runtime-x86_64` `2fca8b44…`,
     `runtime-aarch64` `00cbdfcf…`.
   Both are native binaries for the matching build host; no emulation.
3. **`tg-ws-proxy-rs` v2.8.3**: aarch64 asset
   `tg-ws-proxy-aarch64-unknown-linux-musl.tar.gz` is now pinned in
   `build_linux_bundle.sh` by the extracted binary SHA-256
   `83bb9995…` (upstream archive digest `12c0d365…`). Verify the checksum on
   every release build; do not leave it empty.
4. **Native build toolchain / system packages on the ARM64 host**: Rust stable
   aarch64 host target, Python 3.11+, maturin, Nuitka, `gcc`/`make`/`git`,
   `pkg-config`, `libnetfilter-queue-dev`, `libnfnetlink-dev`, `libmnl-dev`,
   `libcap-dev`, `libluajit-5.1-dev`, `zlib1g-dev`, `libpcap-dev`,
   `python3-dev`, `patchelf`, `dpkg-dev` (`dpkg-deb`), `rpm` (`rpmbuild`),
   `squashfs-tools`, `desktop-file-utils`, `libarchive-tools`, plus the Qt/GTK/
   CUPS/Wayland runtime libraries installed by CI. Confirm every package exists
   for `arm64` on the chosen Ubuntu version.
5. **Bundled shared libraries**: produce `libnetfilter_queue.so.1` and its
   dependencies from the native aarch64 `ldd` run; never copy x86_64 `.so`
   files into an ARM64 bundle (`package_linux.py` now fails on ELF arch
   mismatch).
6. **AUR**: `zapret-zen-bin` / `zapret-zen-beta-bin` declare
   `arch=('x86_64')` and a single checksum. Either add `aarch64` with per-arch
   sources/checksums in `publish-aur`, or keep AUR explicitly x86_64-only (the
   installer currently avoids AUR for aarch64).

## 4. Components requiring architecture-specific handling

- `scripts/install_linux.sh` — arch detection (`x86_64`/`aarch64`) and AUR gate.
- `scripts/build_linux_bundle.sh` — arch normalization, x86-only RUSTFLAGS,
  symlink-free arch asset/checksum selection.
- `scripts/build_nfqws2.sh` — x86 baseline flags only on x86_64; generic `-Os`
  on aarch64 (never `-march=native`).
- `scripts/package_linux.py` — arch normalization, ELF `e_machine` validation,
  x86 ISA baseline gated to x86_64, per-arch AppImage tool/runtime pins and
  glibc baseline, `.deb` (`arm64`) / `.rpm` (`aarch64`) metadata, `ARCH` env
  passed to `appimagetool`.
- `.github/workflows/ci.yml` and `.github/workflows/release.yml` — add native
  arm64 jobs, parameterize Linux artifact paths/checks/labels; keep x86_64 jobs
  unchanged.
- `.github/scripts/label_release_assets.py` and
  `tests/test_release_metadata.py` — add aarch64 labels/order once assets are
  published.
- `packaging/aur/*/PKGBUILD` + release `publish-aur` — per-arch support or
  explicit x86_64 gate.
- `README.md` supported-platform/build tables — document Linux aarch64 and its
  glibc ≥ 2.39 baseline after the first release artifacts exist.
- No changes needed in `src/zapret_zen` or Rust domain logic for architecture
  detection/asset selection (already arch-generic; tests extended).

## 5. Build and runtime verification requirements

Build verification (on a native aarch64 Linux host/VM, e.g. Ubuntu 24.04 arm64):

- `rustc -vV` reports the `aarch64-unknown-linux-gnu` host target; run
  `cargo fmt --all --check`, `cargo clippy --workspace --all-targets -- -D warnings`,
  `cargo test --workspace` (with `PYO3_PYTHON=python3`).
- `maturin build --release` produces an aarch64 `zapret_zen_core` wheel; the
  PyO3 module imports under the arm64 Python.
- `bash scripts/build_nfqws2.sh` builds `nfqws2` natively and reports
  aarch64; `ldd` collects aarch64 shared libraries.
- Run `bash scripts/build_linux_bundle.sh` with `PACKAGE_FORMATS=all`; verify
  `readelf -h` (or `file`) reports AArch64 for `zapret-zen`,
  `zapret-zen-core`, `zapret_zen_core*.so`, `zapret-zen-privileged`,
  `nfqws2`, `tg-ws-proxy-rs`, Nuitka's bundled libraries and
  `runtime/zapret2-linux/lib/*.so*`. `package_linux.py` also enforces this.
- Verify produced assets: `zapret-zen-vX-linux-aarch64.tar.gz`,
  `zapret-zen-vX-linux-aarch64.deb` (`Architecture: arm64`),
  `zapret-zen-vX-linux-aarch64.rpm` (`BuildArch: aarch64`) and
  `Zapret-Zen-aarch64.AppImage` (native `--appimage-extract` succeeds);
  `.deb`/`.rpm` metadata and payload listings include the Rust core, helper and
  nfqws2; no x86 binaries or development files leak in.
- Check glibc symbol versions in the AppImage against the aarch64 baseline
  (2.39) and confirm no ELF references an older-than-supported libc target.

Runtime verification (arm64 hardware/VM):

- `zapret-zen-core --self-test` and `zapret-zen-privileged self-test` pass.
- `nfqws2 --version`/`--help` and a real nftables + NFQUEUE traffic smoke test
  succeed; strategy payloads/lua lists load on aarch64.
- Launch the GUI (`QT_QPA_PLATFORM=offscreen` for headless smoke), exercise
  dashboard/services/routing pages, autostart entry creation, `/etc/hosts`
  write, DNS-related actions, Telegram WS proxy startup and update check.
- Updater selects the `-linux-aarch64.*` assets (or
  `Zapret-Zen-aarch64.AppImage`) and verifies `SHA256SUMS.txt`; `install.sh
  --dry-run` and `--version` resolve the aarch64 asset; uninstall path works.
- Re-run the existing x86_64 build/tests to confirm compatibility is intact.

## 6. Implementation checklist

### Completed preparation changes (this branch)

- [x] Audit all 12 areas and classify Windows ARM64 reusable patterns.
- [x] `scripts/install_linux.sh`: detect `aarch64|arm64` → `aarch64`,
      update unsupported-arch message, keep AUR x86_64-gated until AUR lists
      aarch64.
- [x] `scripts/build_linux_bundle.sh`: normalize `amd64`/`arm64`, validate
      supported arches, keep x86-only `target-cpu=x86-64`, pin aarch64
      `tg-ws-proxy-rs` binary SHA-256.
- [x] `scripts/build_nfqws2.sh`: explicit arch detection; x86 flags only on
      x86_64; generic AArch64 build flags.
- [x] `scripts/package_linux.py`: normalize arch; validate ELF `e_machine` of
      bundle binaries and shared objects against `--arch`; skip x86 ISA
      verification on aarch64; per-arch AppImage tool/runtime URLs, SHA-256
      pins, glibc baseline (2.35 x86_64, 2.39 aarch64) and `ARCH` env.
- [x] Rust tests: aarch64 asset naming/matching/selection in
      `zen-core/src/install.rs`, `updates.rs`, `zen-py/src/lib.rs`.
- [x] Python tests: aarch64 asset selection in `test_install_method.py` and
      packaging/architecture checks in
      `test_linux_arm64_packaging.py`.

### Rust Core AArch64 implementation and verification (this stage)

- [x] Audited every locked Rust dependency (`Cargo.lock`, 70+ packages): all are
      pure Rust or explicitly support aarch64 (`libc`, `pyo3` `abi3-py311`,
      `rustix`/`linux-raw-sys`, `sha2`/`cpufeatures`; `flate2` uses the
      pure-Rust `miniz_oxide` backend; `simd-adler32` falls back to its portable
      implementation on non-x86). `windows-sys` is target-gated. No dependency
      replacement or ARM-specific crate patch was required.
- [x] Centralized host architecture detection in
      `zen_core::install::TargetArch::host()`/`host_or_x86_64()` and routed
      `zen-py` and `zen-supervisor` through it; added tests that verify
      `std::env::consts::ARCH` resolves to `Aarch64` on aarch64 builds.
- [x] Made dev helper discovery architecture-independent: Rust
      `zen-platform::linux::privileged` and Python
      `services/platform_compat.py` now search both `core-rs/target/{release,debug}`
      and `core-rs/target/<host-triple>/{release,debug}` (covering `--target`
      and cross-compiled layouts).
- [x] Added a native `core-linux-arm64` CI job (`runs-on: ubuntu-24.04-arm`)
      mirroring the Rust checks, building the PyO3 extension module and the
      `nfqws2` runtime pack natively.
- [x] Verified linking and runtime on aarch64 userland (Debian 12 / glibc 2.36
      toolchain in an arm64 container under QEMU user-mode emulation — **not**
      physical ARM64 hardware): release ELF `e_machine` AArch64 for
      `zapret-zen-core`, `zapret-zen-privileged` and `libzapret_zen_core.so`;
      `NEEDED` only `libc.so.6` and `libgcc_s.so.1` (no `libpython` for the
      extension module); `--self-test` and `privileged self-test` pass;
      sidecar JSON actions (`ping`, `core_version`, `load_startup_snapshot`,
      `app_update_context`) return `target_arch: "aarch64"`; PyO3 module imports
      under arm64 Python 3.11 and runs `detect_install_method_json` (reports
      `aarch64`), asset naming and SHA-256 on aarch64.

### Linux ARM64 system integration verification (Prompt 3)

Verified and covered with tests that the Linux system-integration layer is
native AArch64-compatible without changing x86_64 behaviour:

- [x] Network interfaces and DNS: `runtime/dns_manager.py` Linux backends
      (`resolvectl`, `nmcli`, `resolv.conf`) use interface/connection names and
      commands only; `test_dns_manager_linux.py`; no architecture assumptions.
- [x] Routing: Rust routing resolution/composition is pure logic; nftables and
      iptables argv generation contain no architecture-specific paths or
      syscalls.
- [x] System services: `zen-platform` systemd unit rendering and XDG autostart
      are path- and architecture-independent; `test_autostart_linux.py`.
- [x] Process management: `zen-platform` Unix process groups (`kill`, `pgrep`,
      `pkill`) and `/proc` usage are architecture-neutral.
- [x] Privileged operations: helper discovery checks both
      `core-rs/target/<release,debug>` and
      `core-rs/target/<host-triple>/<release,debug>` (aarch64 included); helper
      paths are validated as root-owned before `pkexec` (see Linuxbrew fix).
- [x] Installation and removal: `install_linux.sh` selects aarch64 assets and
      removes the per-user XDG autostart entry on uninstall; `.deb` (arm64) and
      `.rpm` (aarch64) metadata verified by `test_linux_arm64_packaging.py`.
- [x] Application updates: asset selection/`SHA256SUMS.txt` handling is
      architecture-derived (`TargetArch::host()`, `target_arch()`), covered by
      Rust/Python tests; Homebrew kegs are treated as package-manager managed
      instead of in-place self-updates.
- [x] Build/packaging scripts already normalize `arm64`/`aarch64`; x86-only
      CPU baseline flags remain gated to x86_64.

### Remaining before announcing Linux ARM64 releases

- [ ] First hosted run of `core-linux-arm64` (native `ubuntu-24.04-arm`, via the
      shared `core-linux.yml` workflow) and `build-linux-arm64` (via the shared
      `linux-build.yml` workflow). The hosted run executes the ARM64 checks and
      the `NativeArm64RuntimeTests` currently marked `UNVERIFIED` on x86_64.
- [x] Extract the duplicated Linux build/validation steps into the reusable
      `.github/workflows/linux-build.yml` (called by both `ci.yml` and
      `release.yml` for x86_64 and aarch64) and the Rust checks into
      `.github/workflows/core-linux.yml` (called by `core-linux` and
      `core-linux-arm64`).
- [x] Run the full Python test suite natively on both Linux build jobs
      (including `test_rust_core`, `test_privileged_helper` and
      `test_linux_arm64_regression`), plus `shellcheck`, `compileall` and the
      existing `cargo fmt`/`clippy`/`test` checks.
- [x] Add regression tests for autostart enable/disable, Linuxbrew/Homebrew
      installation paths, startup without unnecessary privilege escalation,
      architecture detection and Rust core initialization in
      `tests/test_linux_arm64_regression.py`; ARM64-runtime-only tests carry an
      explicit `UNVERIFIED` skip reason off aarch64.
- [x] Add `build-linux-arm64` release job (native arm64 runner, no emulation):
      build bundle with `PACKAGE_FORMATS=all` and
      `APPIMAGE_GLIBC_BASELINE=2.39`, verify ELF arch, upload
      `zapret-zen-linux-arm64` artifact with `aarch64` tar.gz/deb/rpm/AppImage.
      Added to both `ci.yml` and `release.yml`.
- [x] Parameterize Linux artifact verification/publish/attestation lists in
      `release.yml` and `ci.yml`; include aarch64 assets in `SHA256SUMS.txt`;
      update `label_release_assets.py` and `tests/test_release_metadata.py`;
      update README supported platforms and offsets/build docs.
- [x] Decide and implement AUR aarch64 support with per-arch checksums in
      `publish-aur`/PKGBUILDs, or document AUR as x86_64-only. Decision: AUR
      prebuilt/source packages stay x86_64-only for now; the installer already
      skips AUR on aarch64, and README/audit document this.
- [ ] Validate the full native arm64 build and runtime checklist on real
      aarch64 hardware/VM, including install, autostart, update, nftables/
      NFQUEUE traffic and x86_64 regression. The packaging pipeline was
      exercised in a native aarch64 Ubuntu 24.04 userland under QEMU
      user-mode emulation (not physical ARM64 hardware); see section 8.

## 7. Proposed implementation sequence

1. **Baseline & tooling audit** (this document), committed on the feature
   branch.
2. **Scripts and packaging preparation** (done on this branch): arch
   detection, normalized bundle names, native aarch64 tool pins, ELF arch
   checks, x86-only baseline gates.
3. **Rust/Python asset-rule tests** (done): aarch64 names/selection and
   packaging validation tests.
4. **CI**: add native aarch64 Linux test/build job.
5. **Release**: add native `build-linux-arm64` job, parameterize verification/
   upload/labels/SHA256SUMS, update AUR handling, README/docs.
6. **Verification**: build and package natively on an aarch64 host/VM; verify
   ELF arch of every bundled binary, helper/core self-tests, GUI launch smoke
   test, install/update/uninstall path on aarch64.
7. **PR**: open only after all stages and local verification are complete.

## 8. Linux build matrix (x86_64 and ARM64)

| Target | Release assets | Build host / CI runner | Runtime baseline | Package format metadata |
| --- | --- | --- | --- | --- |
| Linux x86_64 | `zapret-zen-v<version>-linux-x86_64.tar.gz`, `.deb`, `.rpm`; `Zapret-Zen-x86_64.AppImage` | Ubuntu 22.04 x86_64 (native), job `build-linux-x64` | glibc 2.35; x86-64 baseline ISA (no v2/v3) | `.deb`: `Architecture: amd64`; `.rpm`: `BuildArch: x86_64`, legacy v3 lead + cpio+gzip payload |
| Linux ARM64 (aarch64) | `zapret-zen-v<version>-linux-aarch64.tar.gz`, `.deb`, `.rpm`; `Zapret-Zen-aarch64.AppImage` | Ubuntu 24.04 ARM64 (native `ubuntu-24.04-arm`), job `build-linux-arm64` | glibc 2.39 (PySide6 6.12 aarch64 wheels are `manylinux_2_39`) | `.deb`: `Architecture: arm64`; `.rpm`: `BuildArch: aarch64`, legacy v3 lead + cpio+gzip payload |

Both architectures run the same `scripts/build_linux_bundle.sh` and
`scripts/package_linux.py` pipeline with native compilation on the matching
host (no cross-compilation, no emulation in CI). `package_linux.py` refuses to
label a package for an architecture different from the build host, validates
every bundled ELF (`e_machine`), checks the x86-64 ISA baseline only on x86_64,
and validates `.deb`/`.rpm` payloads against the staged tree (file set, content
hashes, permissions, architecture metadata and maintainer scripts). ARM64
packages built in an aarch64 Ubuntu 24.04 userland under QEMU user-mode
emulation were used for local verification; physical ARM64 hardware/hosted
runner validation remains as the final release gate.

The AppImage checks cover the embedded runtime ELF architecture, extraction,
all bundled ELF architectures, glibc symbol-version baseline (2.35 x86_64 /
2.39 aarch64), runtime library resolution with `ldd`, Rust sidecar/helper
self-tests, required resource paths, and a real headless startup smoke test
(`--diagnose-window` with `QT_QPA_PLATFORM=offscreen` and
`APPIMAGE_EXTRACT_AND_RUN=1`). CI repeats the extraction and startup check for
both architectures. In a QEMU user-mode container whose host `binfmt_misc`
magic does not match the AppImage `EI_PAD` bytes (`AI\x02`), the optional
`APPIMAGE_RUNNER=/path/to/qemu-aarch64-static` environment variable lets the
same verifier execute the AppImage runtime during local emulated validation;
native CI runners leave it unset.

AUR: `zapret-zen-bin`, `zapret-zen-beta-bin` and `zapret-zen-source` remain
x86_64-only until per-architecture AUR checksums are published; `install.sh`
does not route aarch64 hosts to AUR and installs the ARM64 `.deb`/`.rpm`/tar.gz
instead.

### Emulated ARM64 verification evidence (Prompt 4)

- Built the ARM64 bundle and all four artefacts in an Ubuntu 24.04 aarch64
  userland under QEMU user-mode emulation (no cross-compilation; the local
  container used `--lto=no` only to finish Nuitka under emulation). The
  committed build script and CI runners keep Nuitka's default LTO.
- Validated with `scripts/package_linux.py`: `.deb` (`Architecture: arm64`),
  `.rpm` (`ARCH: aarch64`, legacy v3 lead + cpio+gzip, all staged files/hashes/
  modes/ELF architectures and `%post`/`%preun` present), and AppImage (embedded
  runtime ELF `EM_AARCH64`, no foreign ELF, `ldd` resolution with AppDir
  libraries, Rust core/helper self-tests, required resources, and headless
  `--diagnose-window` startup via the AppImage runtime).
- `dpkg -i` / `dpkg -r` and `rpm -i` / `rpm -e` were exercised in the ARM64
  container: installed files, helper, polkit policy/rules, desktop entry and
  icons were present and removed afterwards; `desktop-file-validate` accepts
  the desktop entry.
- The installed `.deb`/`.rpm` startup check exposed a missing `import sys` in
  `src/zapret_zen/bootstrap.py` (NameError in `_is_system_install` on
  non-AppImage Linux). Fixed with a regression test in
  `tests/test_update_safety.py`; the fixed source starts headlessly on ARM64.
  Native-host rebuild and real ARM64 hardware/hosted runner verification remain
  the release gate.

## 9. CI/CD and automated ARM64 builds (Prompt 5)

### Workflow layout

| Workflow | Jobs | Runner | Purpose |
| --- | --- | --- | --- |
| `.github/workflows/core-linux.yml` (reusable) | `core` | input from caller | `cargo fmt --all --check`, `cargo clippy --workspace --all-targets -- -D warnings`, `cargo test --workspace`, PyO3 extension module build, native `nfqws2` runtime pack |
| `.github/workflows/linux-build.yml` (reusable) | `linux` | input from caller | Native bundle/packages build, shell/Python lint, full Python tests, package-content/architecture/ELF checks, AppImage extraction and headless startup smoke test, artifact upload (optionally CI pre-release) |
| `.github/workflows/ci.yml` | `core-linux`, `core-linux-arm64`, `build-linux-x64`, `build-linux-arm64` | `ubuntu-latest`, `ubuntu-24.04-arm`, `ubuntu-22.04`, `ubuntu-24.04-arm` | Branch/PR CI; x86_64 jobs preserved and reused by ARM64 |
| `.github/workflows/release.yml` | `build-linux-x64`, `build-linux-arm64` | `ubuntu-22.04`, `ubuntu-24.04-arm` | Tag/dispatch release builds feeding the `release` job and `SHA256SUMS.txt` |

Callers only pass the architecture, native runner label, GLIBC baseline, artifact
name and (for releases) version; build/verification steps live once in the
reusable workflows. There is no cross-compilation: each job runs on the
matching native runner, and `build_linux_bundle.sh`/`package_linux.py` reject a
mismatched host architecture.

Validation performed by `linux-build.yml` on every architecture:

- package contents: `.deb`, `.rpm` and tar.gz listings include the launcher,
  Rust sidecar, PyO3 module, privileged helper, `nfqws2`, `libnetfilter_queue`,
  `stun.bin`, `tg-ws-proxy-rs` and required resources; development/foreign
  platforms are rejected;
- architecture metadata: `.deb` `Architecture` (`amd64`/`arm64`) and `.rpm`
  `ARCH` (`x86_64`/`aarch64`), plus legacy cpio+gzip payload metadata;
- ELF `e_machine` of every bundled binary and shared module matches the target
  architecture (`x86-64` or `ARM aarch64`);
- AppImage extraction on the native host and real headless startup smoke test
  (`--diagnose-window`, offscreen, `APPIMAGE_EXTRACT_AND_RUN=1`);
- full Python test discovery including the regression suite below, and
  `shellcheck`/`compileall`; Rust formatting, clippy and tests run in
  `core-linux.yml`.

### Regression testing and ARM64 runtime status

`tests/test_linux_arm64_regression.py` covers:

- autostart enable/disable round-trip, stale-entry removal and no
  `pkexec`/`sudo` in the generated XDG entry;
- Linuxbrew/Homebrew Cellar parsing for `/home/linuxbrew/.linuxbrew`,
  `/opt/homebrew` and custom prefixes, stable `opt/`/`bin/` launcher selection,
  package-manager-managed install context on `aarch64` without elevation;
- startup without unnecessary privilege escalation: startup modules do not
  invoke `pkexec`/`sudo`, AppImage helper installation is lazy, an installed
  helper needs no subprocess, and a missing helper returns `False` without
  spawning a worker;
- architecture detection: host alias normalization (`amd64`/`arm64`), asset
  names and matching for all Linux package kinds, dev helper `aarch64` triple
  discovery, and packaging script normalization;
- Rust core initialization: PyO3 module import/bridge with host `target_arch`,
  and sidecar `--self-test` output.

Verification status:

| Scope | Status |
| --- | --- |
| Regression tests above on x86_64 Linux | Verified locally and in the x86_64 CI job |
| `NativeArm64RuntimeTests` (aarch64 sidecar/helper self-tests and built bundle ELF architecture) | **Unverified on non-ARM64 hosts**: skipped with `UNVERIFIED: requires native Linux ARM64 (aarch64) runtime...`; runs on the native `ubuntu-24.04-arm` CI runner |
| Hosted `ubuntu-24.04-arm` execution of `core-linux-arm64` / `build-linux-arm64` | Pending first hosted run; final release gate |
| Physical ARM64 hardware install/update/nftables/NFQUEUE traffic smoke test | Pending; see section 6 |

Local developer checks:

```bash
cd core-rs && cargo fmt --all --check && \
  cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace
bash -n scripts/install_linux.sh scripts/build_linux_bundle.sh scripts/build_nfqws2.sh
shellcheck -S warning scripts/install_linux.sh scripts/build_linux_bundle.sh scripts/build_nfqws2.sh
python -m compileall -q -f src tests scripts
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -p "test_*.py" -v
python -m unittest tests.test_linux_arm64_regression -v
```
