#!/usr/bin/env bash
# Build a standalone Linux bundle with Nuitka + maturin and package it as
# tar.gz/deb/rpm/AppImage. Intended for CI (Ubuntu) and local Fedora 43 /
# Distrobox builds.
#
# Required: python3 >= 3.11 with project deps, rust/cargo, maturin, nuitka.
# Optional: nfqws2 source build (scripts/build_nfqws2.sh), dpkg-deb, rpmbuild,
# mksquashfs (squashfs-tools) and appimagetool (auto-downloaded by
# scripts/package_linux.py when missing).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
OUTPUT_DIR="${OUTPUT_DIR:-$ROOT/dist_linux}"
RELEASE_DIR="${RELEASE_DIR:-$ROOT/release}"
ARCH="${ARCH:-$(uname -m)}"
VERSION="${VERSION:-}"
SKIP_NFQWS2="${SKIP_NFQWS2:-0}"
PACKAGE_FORMATS="${PACKAGE_FORMATS:-all}"

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }

cd "$ROOT"

if [[ -z "$VERSION" ]]; then
  VERSION="$("$PYTHON" - <<'PY'
import re
from pathlib import Path
text = Path("src/zapret_zen/__init__.py").read_text(encoding="utf-8")
match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
print(match.group(1) if match else "0.0.0")
PY
)"
fi
NUITKA_VERSION="$("$PYTHON" - "$VERSION" <<'PY'
import re
import sys
parts = (re.findall(r"[0-9]+", sys.argv[1]) + ["0", "0", "0", "0"])[:4]
print(".".join(parts))
PY
)"
log "Zapret-Zen $VERSION (Nuitka file version $NUITKA_VERSION), arch $ARCH"

# --- dependencies -----------------------------------------------------------
if ! "$PYTHON" -c "import PySide6" >/dev/null 2>&1; then
  echo "error: PySide6 is not importable by $PYTHON; install project deps (pip install -e .)" >&2
  exit 1
fi
if ! command -v cargo >/dev/null 2>&1; then
  echo "error: cargo is required" >&2
  exit 1
fi
if ! "$PYTHON" -m nuitka --version >/dev/null 2>&1; then
  echo "error: Nuitka is not installed (pip install nuitka)" >&2
  exit 1
fi
if ! command -v maturin >/dev/null 2>&1; then
  echo "error: maturin is required (pip install maturin / pacman -S maturin)" >&2
  exit 1
fi

mkdir -p "$OUTPUT_DIR" "$RELEASE_DIR"

# --- nfqws2 engine ----------------------------------------------------------
if [[ ! -x runtime/zapret2-linux/bin/nfqws2 ]]; then
  if [[ "$SKIP_NFQWS2" == "1" ]]; then
    warn "runtime/zapret2-linux/bin/nfqws2 missing; bundle will not start zapret"
  else
    log "building nfqws2 (scripts/build_nfqws2.sh)"
    ZAPRET2_REF="${ZAPRET2_REF:-v1.0.9}" bash scripts/build_nfqws2.sh
  fi
fi

# --- strategy blobs ---------------------------------------------------------
# The Windows strategies load payload blobs by name (blobs.lua). They are
# platform-neutral, so ship them inside the Linux pack's bin/ as well.
if [[ -d runtime/zapret-discord-youtube/bin ]]; then
  log "copying strategy blobs into the Linux pack"
  for blob in runtime/zapret-discord-youtube/bin/*.bin; do
    [[ -f "$blob" ]] || continue
    cp -f "$blob" runtime/zapret2-linux/bin/
  done
  chmod 0644 runtime/zapret2-linux/bin/*.bin 2>/dev/null || true
fi

# --- strategies ------------------------------------------------------------
# Strategies live in the repository root `strategies/`, not inside the engine
# pack: the pack keeps bin/lua/lists, the scripts and per-source lua stay
# together under strategies/<source>/.
if [[ ! -d strategies ]]; then
  warn "strategies/ is missing; the bundle will ship no strategies"
fi

# --- bundle nfqws2 runtime libraries ---------------------------------------
# The portable tar.gz cannot rely on distro packages; deb/rpm/AUR also carry
# the pack, so keep one layout everywhere.
NFQWS2_BIN="runtime/zapret2-linux/bin/nfqws2"
if [[ -x "$NFQWS2_BIN" ]] && command -v ldd >/dev/null 2>&1; then
  mkdir -p runtime/zapret2-linux/lib
  while IFS= read -r lib; do
    [[ -n "$lib" ]] || continue
    base="$(basename "$lib")"
    case "$base" in
      libc.so*|libm.so*|libpthread.so*|libdl.so*|librt.so*|libgcc_s.so*|ld-linux*) continue ;;
    esac
    cp -Lf "$lib" "runtime/zapret2-linux/lib/$base"
    chmod 0644 "runtime/zapret2-linux/lib/$base"
  done < <(ldd "$NFQWS2_BIN" | awk '$2 == "=>" && $3 ~ /^\// {print $3}')
  log "bundled nfqws2 libraries: $(ls runtime/zapret2-linux/lib 2>/dev/null | tr '\n' ' ')"
fi
if [[ -x "$NFQWS2_BIN" && ! -f runtime/zapret2-linux/lib/libnetfilter_queue.so.1 ]]; then
  echo "error: libnetfilter_queue.so.1 was not bundled; nfqws2 cannot start on a clean system" >&2
  echo "hint: install libnetfilter-queue1 (deb) / libnetfilter_queue (Arch) on the build host" >&2
  exit 1
fi

# --- tg-ws-proxy-rs ---------------------------------------------------------
TG_WS_PROXY_RS_VERSION="${TG_WS_PROXY_RS_VERSION:-v2.8.3}"
case "$ARCH" in
  x86_64|amd64) TG_RS_ASSET="tg-ws-proxy-x86_64-unknown-linux-musl.tar.gz" ;;
  aarch64|arm64) TG_RS_ASSET="tg-ws-proxy-aarch64-unknown-linux-musl.tar.gz" ;;
  *) TG_RS_ASSET="" ;;
esac
if [[ ! -x runtime/tg-ws-proxy-rs ]]; then
  if [[ -n "$TG_RS_ASSET" ]]; then
    log "downloading tg-ws-proxy-rs $TG_WS_PROXY_RS_VERSION"
    TG_RS_TMP="$(mktemp -d)"
    if curl -fsSL -o "$TG_RS_TMP/tgrs.tar.gz" \
      "https://github.com/valnesfjord/tg-ws-proxy-rs/releases/download/$TG_WS_PROXY_RS_VERSION/$TG_RS_ASSET"; then
      tar -xzf "$TG_RS_TMP/tgrs.tar.gz" -C "$TG_RS_TMP"
      install -m 0755 "$TG_RS_TMP/tg-ws-proxy" runtime/tg-ws-proxy-rs
    else
      warn "could not download tg-ws-proxy-rs; TG proxy will use the Python fallback"
    fi
    rm -rf "$TG_RS_TMP"
  else
    warn "no tg-ws-proxy-rs asset for $ARCH; TG proxy will use the Python fallback"
  fi
fi

# --- Rust extension + sidecar ----------------------------------------------
log "building zapret_zen_core (maturin)"
rm -rf "$OUTPUT_DIR/wheels"
mkdir -p "$OUTPUT_DIR/wheels"
maturin build --release \
  --manifest-path core-rs/crates/zen-py/Cargo.toml \
  --out "$OUTPUT_DIR/wheels"
"$PYTHON" -m pip install --force-reinstall --no-deps "$OUTPUT_DIR"/wheels/*.whl >/dev/null
"$PYTHON" -c "import zapret_zen_core; print('zapret_zen_core', zapret_zen_core.__version__)"

log "building zapret-zen-core sidecar"
cargo build --release -p zen-core-cli --manifest-path core-rs/Cargo.toml
SIDECAR="$ROOT/core-rs/target/release/zapret-zen-core"
[[ -x "$SIDECAR" ]] || { echo "error: sidecar not built: $SIDECAR" >&2; exit 1; }

log "building zapret-zen-privileged helper"
cargo build --release -p zen-privileged --manifest-path core-rs/Cargo.toml
HELPER="$ROOT/core-rs/target/release/zapret-zen-privileged"
[[ -x "$HELPER" ]] || { echo "error: helper not built: $HELPER" >&2; exit 1; }

# --- Nuitka ----------------------------------------------------------------
log "building Nuitka standalone bundle"
# Remove every previous Nuitka tree: selecting the newest *.dist below must
# never pick up a stale bundle from an earlier run.
rm -rf "$OUTPUT_DIR"/*.dist
NUITKA_ARGS=(
  --standalone
  --assume-yes-for-downloads
  --no-deployment-flag=self-execution
  --enable-plugin=pyside6
  --include-module=zapret_zen_core
  --include-package=cryptography
  --include-package=certifi
  --include-package-data=certifi
  --include-package=httpx
  --include-package=httpcore
  --include-package=h11
  --include-package=h2
  --include-package=hpack
  --include-package=hyperframe
  --include-package=anyio
  --include-package=sniffio
  --include-package=idna
  --include-package=pypresence
  --include-data-dir=runtime=runtime
  --include-data-dir=ui_assets=ui_assets
  --include-data-dir=sample_data=sample_data
  --include-data-dir=themes=themes
  --include-data-dir=src/zapret_zen/translations=zapret_zen/translations
  --nofollow-import-to=tkinter
  --linux-icon=ui_assets/icons/app.png
  --company-name=peshk0v
  --product-name=Zapret-Zen
  --file-version="$NUITKA_VERSION"
  --product-version="$NUITKA_VERSION"
  --output-dir="$OUTPUT_DIR"
  --output-filename=zapret-zen
  --report="$OUTPUT_DIR/nuitka-report.xml"
  src/zapret_zen/main.py
)
"$PYTHON" -m nuitka "${NUITKA_ARGS[@]}"

DIST="$(find "$OUTPUT_DIR" -maxdepth 1 -type d -name '*.dist' -printf '%T@ %p\n' | sort -n | tail -1 | cut -d' ' -f2-)"
[[ -n "$DIST" && -d "$DIST" ]] || { echo "error: Nuitka .dist not found" >&2; exit 1; }
if [[ "$DIST" != "$OUTPUT_DIR/zapret-zen.dist" ]]; then
  rm -rf "$OUTPUT_DIR/zapret-zen.dist"
  mv "$DIST" "$OUTPUT_DIR/zapret-zen.dist"
  DIST="$OUTPUT_DIR/zapret-zen.dist"
fi

# --- post-build payload -----------------------------------------------------
log "copying sidecar, native module and helper into bundle"
install -m 0755 "$SIDECAR" "$DIST/zapret-zen-core"
mkdir -p "$DIST/libexec"
install -m 0755 "$HELPER" "$DIST/libexec/zapret-zen-privileged"
install -m 0644 packaging/linux/org.zapretzen.policy "$DIST/org.zapretzen.policy"
install -m 0644 packaging/linux/49-zapret-zen.rules "$DIST/49-zapret-zen.rules"
install -m 0644 packaging/linux/zapret-zen.desktop "$DIST/zapret-zen.desktop"
[[ -x "$DIST/zapret-zen-core" ]] || {
  echo "error: Rust core sidecar missing from the bundle: $DIST/zapret-zen-core" >&2
  exit 1
}
[[ -x "$DIST/libexec/zapret-zen-privileged" ]] || {
  echo "error: privileged helper missing from the bundle: $DIST/libexec/zapret-zen-privileged" >&2
  exit 1
}
# The sidecar must actually run on the build host: a placeholder or an
# executable built for another architecture must fail the release build.
if ! "$DIST/zapret-zen-core" --self-test >/dev/null 2>&1; then
  echo "error: bundled Rust core failed its self-test: $DIST/zapret-zen-core" >&2
  exit 1
fi

# Nuitka's --include-data-dir cannot be trusted for the runtime pack:
#
# * identical payloads are collapsed by its data composer, so the strategy
#   blobs copied into runtime/zapret2-linux/bin (byte-for-byte twins of the
#   Windows pack) never reached the bundle even though Nuitka counted them;
# * a nested tree that carries its own .gitignore (runtime/tg-ws-proxy) is
#   skipped entirely;
# * the executable bit of nfqws2 is not preserved.
#
# Sync the pack from the build tree instead and restore the modes nfqws2 needs
# after it drops privileges.
log "copying the runtime pack and strategies into the bundle"
mkdir -p "$DIST/runtime"
cp -a runtime/. "$DIST/runtime/"
if [[ -d strategies ]]; then
  cp -a strategies "$DIST/strategies"
fi
if [[ -d "$DIST/runtime/zapret2-linux/bin" ]]; then
  find "$DIST/runtime/zapret2-linux/bin" -type f ! -name nfqws2 -exec chmod 0644 {} +
  nfqws2_bin="$DIST/runtime/zapret2-linux/bin/nfqws2"
  if [[ -f "$nfqws2_bin" ]]; then
    chmod 0755 "$nfqws2_bin"
  fi
fi
tg_rs_bin="$DIST/runtime/tg-ws-proxy-rs"
if [[ -f "$tg_rs_bin" ]]; then
  chmod 0755 "$tg_rs_bin"
fi

# Every file of the pack must be present: the engine needs general.bat, the
# lua desync library, the hostlists and the payload blobs, and all of them are
# duplicated by the Windows pack, which is what made Nuitka drop them.
runtime_files="$(find runtime -type f | wc -l)"
bundle_runtime_files="$(find "$DIST/runtime" -type f | wc -l)"
if (( bundle_runtime_files < runtime_files )); then
  echo "error: bundle runtime is incomplete: $bundle_runtime_files of $runtime_files files" >&2
  exit 1
fi

if [[ -x "$DIST/runtime/zapret2-linux/bin/nfqws2" && ! -f "$DIST/runtime/zapret2-linux/lib/libnetfilter_queue.so.1" ]]; then
  echo "error: bundle is missing runtime/zapret2-linux/lib/libnetfilter_queue.so.1" >&2
  exit 1
fi
if [[ -x "$DIST/runtime/zapret2-linux/bin/nfqws2" && ! -f "$DIST/runtime/zapret2-linux/bin/stun.bin" ]]; then
  echo "error: bundle is missing strategy blobs in runtime/zapret2-linux/bin" >&2
  ls -la "$DIST/runtime/zapret2-linux/bin" >&2 || true
  exit 1
fi

SITE_DIR="$("$PYTHON" - <<'PY'
import pathlib, zapret_zen_core
print(pathlib.Path(zapret_zen_core.__file__).resolve().parent)
PY
)"
shopt -s nullglob
native_modules=("$SITE_DIR"/zapret_zen_core*.so)
for module in "${native_modules[@]}"; do
  install -m 0755 "$module" "$DIST/$(basename "$module")"
done
shopt -u nullglob
if (( ${#native_modules[@]} == 0 )); then
  echo "error: Rust PyO3 module zapret_zen_core*.so was not built" >&2
  exit 1
fi
if ! find "$DIST" -maxdepth 1 -name 'zapret_zen_core*.so' -type f | grep -q .; then
  echo "error: Rust PyO3 module missing from the bundle: $DIST" >&2
  exit 1
fi

[[ -x "$DIST/zapret-zen" ]] || {
  echo "error: bundle executable missing: $DIST/zapret-zen" >&2
  find "$OUTPUT_DIR" -maxdepth 2 -printf '%M %p\n' >&2 || true
  exit 1
}
printf '%s\n' "$DIST" > "$OUTPUT_DIR/bundle-path.txt"
echo "bundle: $DIST"

# --- packages ---------------------------------------------------------------
log "packaging ($PACKAGE_FORMATS)"
"$PYTHON" scripts/package_linux.py "$PACKAGE_FORMATS" \
  --bundle "$DIST" \
  --version "$VERSION" \
  --arch "$ARCH" \
  --out "$RELEASE_DIR"

if [[ "$PACKAGE_FORMATS" == "all" && "${ALLOW_MISSING_PACKAGERS:-0}" != "1" ]]; then
  for suffix in tar.gz deb rpm; do
    pkg="$RELEASE_DIR/zapret-zen-v$VERSION-linux-$ARCH.$suffix"
    [[ -f "$pkg" ]] || {
      echo "error: missing package: $pkg" >&2
      exit 1
    }
  done
  appimage="$RELEASE_DIR/Zapret-Zen-$ARCH.AppImage"
  [[ -x "$appimage" ]] || {
    echo "error: missing or non-executable AppImage: $appimage" >&2
    exit 1
  }
fi

log "done"
find "$RELEASE_DIR" -maxdepth 1 -type f \
  \( -name 'zapret-zen-*.tar.gz' -o -name 'zapret-zen-*.deb' -o -name 'zapret-zen-*.rpm' -o -name 'Zapret-Zen-*.AppImage' \) \
  -printf '  %p\n' | sort
