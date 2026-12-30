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
case "$ARCH" in
  x86_64|amd64)
    ARCH="x86_64"
    ;;
  aarch64|arm64)
    ARCH="aarch64"
    ;;
  *)
    echo "error: unsupported architecture: $ARCH (supported: x86_64, aarch64)" >&2
    exit 1
    ;;
esac
# Every binary in the bundle (Nuitka, Rust core, nfqws2, tg-ws-proxy-rs) is
# compiled for the build host. Refuse to relabel a host bundle as another
# architecture; ARM64 packages must be built on a native aarch64 host/runner.
case "$(uname -m)" in
  x86_64|amd64) HOST_ARCH="x86_64" ;;
  aarch64|arm64) HOST_ARCH="aarch64" ;;
  *) HOST_ARCH="$(uname -m)" ;;
esac
if [[ "$ARCH" != "$HOST_ARCH" ]]; then
  echo "error: native builds only: ARCH=$ARCH does not match host $HOST_ARCH" >&2
  exit 1
fi
if [[ "$ARCH" == "x86_64" ]]; then
  # Release binaries must run on baseline x86-64 CPUs (no AVX2 required).
  export RUSTFLAGS="${RUSTFLAGS:+$RUSTFLAGS }-C target-cpu=x86-64"
fi
VERSION="${VERSION:-}"
SKIP_NFQWS2="${SKIP_NFQWS2:-0}"
PACKAGE_FORMATS="${PACKAGE_FORMATS:-all}"
BUILD_CHANNEL="${BUILD_CHANNEL:-development}"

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
BUILD_CHANNEL="$("$PYTHON" scripts/set_build_channel.py --channel "$BUILD_CHANNEL" --arch "$ARCH" | sed -n 's/.*channel \([^ ]*\) in.*/\1/p')"
[[ -n "$BUILD_CHANNEL" ]] || { echo "error: failed to embed build channel metadata" >&2; exit 1; }
BRAND_INFO="$("$PYTHON" - "$BUILD_CHANNEL" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path("src").resolve()))
from zapret_zen import branding
channel = branding.normalize_channel(sys.argv[1])
print("|".join([
    branding.application_name(channel),
    branding.linux_desktop_id(channel),
]))
PY
)"
IFS='|' read -r BRAND_NAME DESKTOP_ID <<<"$BRAND_INFO"
[[ -n "$BRAND_NAME" && -n "$DESKTOP_ID" ]] || { echo "error: failed to resolve branding for channel $BUILD_CHANNEL" >&2; exit 1; }
log "$BRAND_NAME $VERSION (Nuitka file version $NUITKA_VERSION), arch $ARCH, channel $BUILD_CHANNEL"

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
  x86_64)
    TG_RS_ASSET="tg-ws-proxy-x86_64-unknown-linux-musl.tar.gz"
    # SHA-256 of the extracted tg-ws-proxy binary from the official v2.8.3 release asset.
    TG_RS_SHA256="d50560c2f4b6d44752e577ebde37ef528071a17f9ac637bda80c8d7cd704b47d"
    ;;
  aarch64)
    TG_RS_ASSET="tg-ws-proxy-aarch64-unknown-linux-musl.tar.gz"
    # SHA-256 of the extracted tg-ws-proxy binary from the official v2.8.3 release asset.
    TG_RS_SHA256="83bb999558412a1437a89835a335573cd3f772d0f9ec9c1f1900d76dc4292ba7"
    ;;
  *)
    TG_RS_ASSET=""
    TG_RS_SHA256=""
    ;;
esac
if [[ ! -x runtime/tg-ws-proxy-rs ]]; then
  [[ -n "$TG_RS_ASSET" ]] || {
    echo "error: no tg-ws-proxy-rs asset for $ARCH" >&2
    exit 1
  }
  log "downloading tg-ws-proxy-rs $TG_WS_PROXY_RS_VERSION"
  TG_RS_TMP="$(mktemp -d)"
  if ! curl -fsSL -o "$TG_RS_TMP/tgrs.tar.gz" \
    "https://github.com/valnesfjord/tg-ws-proxy-rs/releases/download/$TG_WS_PROXY_RS_VERSION/$TG_RS_ASSET"; then
    rm -rf "$TG_RS_TMP"
    echo "error: could not download tg-ws-proxy-rs $TG_WS_PROXY_RS_VERSION" >&2
    exit 1
  fi
  if ! tar -xzf "$TG_RS_TMP/tgrs.tar.gz" -C "$TG_RS_TMP" || [[ ! -f "$TG_RS_TMP/tg-ws-proxy" ]]; then
    rm -rf "$TG_RS_TMP"
    echo "error: invalid tg-ws-proxy-rs archive" >&2
    exit 1
  fi
  if [[ -n "$TG_RS_SHA256" ]]; then
    actual_sha="$(sha256sum "$TG_RS_TMP/tg-ws-proxy" | awk '{print $1}')"
    if [[ "$actual_sha" != "$TG_RS_SHA256" ]]; then
      rm -rf "$TG_RS_TMP"
      echo "error: tg-ws-proxy-rs checksum mismatch: expected $TG_RS_SHA256, got $actual_sha" >&2
      exit 1
    fi
  fi
  install -m 0755 "$TG_RS_TMP/tg-ws-proxy" runtime/tg-ws-proxy-rs
  rm -rf "$TG_RS_TMP"
fi
[[ -x runtime/tg-ws-proxy-rs ]] || {
  echo "error: runtime/tg-ws-proxy-rs is missing" >&2
  exit 1
}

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
  --include-package=certifi
  --include-package-data=certifi
  --include-package=pypresence
  --include-data-dir=ui_assets=ui_assets
  --include-data-dir=sample_data=sample_data
  --include-data-dir=themes=themes
  --include-data-dir=src/zapret_zen/translations=zapret_zen/translations
  --nofollow-import-to=tkinter
  --linux-icon=ui_assets/icons/app.png
  --company-name=peshk0v
  --product-name="$BRAND_NAME"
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
install -m 0644 "packaging/linux/$DESKTOP_ID.desktop" "$DIST/$DESKTOP_ID.desktop"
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

# Nuitka's --include-data-dir cannot be trusted for the runtime pack: its
# data composer collapses identical payloads and does not preserve executable
# bits. Copy the Linux payload explicitly and leave out the Windows engine
# pack, foreign-platform strategies, caches, docs and tests.
log "copying the Linux runtime pack and strategies into the bundle"
mkdir -p "$DIST/runtime"
for entry in dns_manager.py tg-ws-proxy-rs tg-ws-proxy zapret2-linux; do
  [[ -e "runtime/$entry" ]] || {
    echo "error: runtime/$entry is missing from the build tree" >&2
    exit 1
  }
  cp -a "runtime/$entry" "$DIST/runtime/"
done
find "$DIST/runtime" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find "$DIST/runtime" -type f \( -name '*.pyc' -o -name '*.pyo' -o -name '.gitkeep' \) -delete 2>/dev/null || true

mkdir -p "$DIST/strategies"
for entry in zapret2-linux netzapret-linux; do
  [[ -d "strategies/$entry" ]] || {
    echo "error: strategies/$entry is missing from the build tree" >&2
    exit 1
  }
  cp -a "strategies/$entry" "$DIST/strategies/"
done
find "$DIST/strategies" -type f -name '.gitkeep' -delete 2>/dev/null || true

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

required_entries=(
  runtime/tg-ws-proxy-rs
  runtime/dns_manager.py
  runtime/tg-ws-proxy/.github/cfproxy-domains.txt
  runtime/tg-ws-proxy/proxy/__init__.py
  runtime/zapret2-linux/bin/nfqws2
  runtime/zapret2-linux/lib/libnetfilter_queue.so.1
  runtime/zapret2-linux/bin/stun.bin
  strategies/zapret2-linux
  strategies/netzapret-linux
  zapret_zen/translations/ru.json
  themes/dark.json
  sample_data/default_mods
)
for rel in "${required_entries[@]}"; do
  [[ -e "$DIST/$rel" ]] || {
    echo "error: bundle is missing required runtime resource: $rel" >&2
    exit 1
  }
done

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
if [[ -z "$(find "$DIST" -maxdepth 1 -name 'zapret_zen_core*.so' -type f -print -quit)" ]]; then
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
  --channel "$BUILD_CHANNEL" \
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
