#!/usr/bin/env bash
# Build, sign and package Zapret-Zen as a native macOS .app bundle.
#
# Requirements: macOS 12+ host matching ARCH, Python 3.11+ with project
# dependencies (+ dev extras: Nuitka, Pillow), Rust/cargo, maturin, and
# curl/ditto/hdiutil (all present on macOS). Produces one native app per
# architecture; refuse cross-built or foreign-architecture bundles.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
OUTPUT_DIR="${OUTPUT_DIR:-$ROOT/dist_macos}"
RELEASE_DIR="${RELEASE_DIR:-$ROOT/release}"
ARCH="${ARCH:-$(uname -m)}"
VERSION="${VERSION:-}"
SIGN_MODE="${SIGN_MODE:-auto}"
NOTARIZE="${NOTARIZE:-auto}"
PACKAGE_FORMATS="${PACKAGE_FORMATS:-all}"
BUILD_CHANNEL="${BUILD_CHANNEL:-development}"

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

normalize_arch() {
  case "$1" in
    arm64|aarch64) echo "arm64" ;;
    x86_64|amd64) echo "x86_64" ;;
    *) return 1 ;;
  esac
}

[[ "$(uname -s)" == "Darwin" ]] || die "macOS builds must run on macOS (got $(uname -s))"
ARCH="$(normalize_arch "$ARCH")" || die "unsupported macOS architecture: $ARCH (supported: arm64, x86_64)"
HOST_ARCH="$(normalize_arch "$(uname -m)")" || die "unsupported host architecture: $(uname -m)"
[[ "$ARCH" == "$HOST_ARCH" ]] || die "native builds only: ARCH=$ARCH does not match host $HOST_ARCH"
export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-12.0}"
if [[ "$ARCH" == "x86_64" ]]; then
  export RUSTFLAGS="${RUSTFLAGS:+$RUSTFLAGS }-C target-cpu=x86-64"
fi

TG_WS_PROXY_RS_VERSION="${TG_WS_PROXY_RS_VERSION:-v2.8.3}"
case "$ARCH" in
  arm64)
    TG_RS_ASSET="tg-ws-proxy-aarch64-apple-darwin.tar.gz"
    TG_RS_ARCHIVE_SHA256="c17799380c52122b13674069202b61c07910f283472eb8ba5e9a77f54496e8cd"
    TG_RS_BINARY_SHA256="4765dd9cf3481ff9ea5a50ba8288f72f0ca5cfabab02f5cb36cf41b676b952a6"
    ;;
  x86_64)
    TG_RS_ASSET="tg-ws-proxy-x86_64-apple-darwin.tar.gz"
    TG_RS_ARCHIVE_SHA256="a52ab00581cc9c7dbb671eeec4a3e7276bf886597799f4c202d9cf9991946559"
    TG_RS_BINARY_SHA256="1c254903ca24854e650ccd069e5e7a47fb9df6f050efe8e7225f3060ceadba07"
    ;;
esac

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
else
  VERSION="$VERSION" "$PYTHON" - <<'PY'
import os, re
from pathlib import Path
version = os.environ["VERSION"]
init = Path("src/zapret_zen/__init__.py")
init.write_text(
    re.sub(r'(__version__\s*=\s*")[^"]*(")', lambda m: m.group(1) + version + m.group(2), init.read_text(encoding="utf-8")),
    encoding="utf-8",
)
project = Path("pyproject.toml")
project.write_text(
    re.sub(r'(?m)^version\s*=\s*".*?"', f'version = "{version}"', project.read_text(encoding="utf-8")),
    encoding="utf-8",
)
PY
fi
NUITKA_VERSION="$("$PYTHON" - "$VERSION" <<'PY'
import re
import sys
parts = (re.findall(r"[0-9]+", sys.argv[1]) + ["0", "0", "0", "0"])[:4]
print(".".join(parts))
PY
)"
BUILD_CHANNEL="$("$PYTHON" scripts/set_build_channel.py --channel "$BUILD_CHANNEL" --arch "$ARCH" | sed -n 's/.*channel \([^ ]*\) in.*/\1/p')"
[[ -n "$BUILD_CHANNEL" ]] || die "failed to embed build channel metadata"
BRAND_INFO="$("$PYTHON" - "$BUILD_CHANNEL" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path("src").resolve()))
from zapret_zen import branding
channel = branding.normalize_channel(sys.argv[1])
print("|".join([
    branding.application_name(channel),
    branding.short_application_name(channel),
    branding.macos_bundle_id(channel),
    branding.macos_app_bundle_name(channel),
]))
PY
)"
IFS='|' read -r BRAND_NAME SHORT_NAME BUNDLE_ID APP_BUNDLE_NAME <<<"$BRAND_INFO"
[[ -n "$BRAND_NAME" && -n "$APP_BUNDLE_NAME" ]] || die "failed to resolve branding for channel $BUILD_CHANNEL"
log "$BRAND_NAME $VERSION (Nuitka file version $NUITKA_VERSION), macOS $ARCH, channel $BUILD_CHANNEL"

# --- dependencies -----------------------------------------------------------
for tool in cargo rustc maturin curl ditto hdiutil; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done
"$PYTHON" -c "import PySide6" >/dev/null 2>&1 || die "PySide6 is not importable by $PYTHON (pip install -e .)"
"$PYTHON" -c "import PIL" >/dev/null 2>&1 || die "Pillow is required to generate app.icns (pip install -e .[dev])"
"$PYTHON" -m nuitka --version >/dev/null 2>&1 || die "Nuitka is not installed (pip install -e .[dev])"

mkdir -p "$OUTPUT_DIR" "$RELEASE_DIR"

# --- sync icon (including .icns) -------------------------------------------
log "synchronizing application icons"
"$PYTHON" scripts/sync_app_icon.py
[[ -f ui_assets/icons/app.icns ]] || die "ui_assets/icons/app.icns was not generated"

# --- Rust PyO3 extension ----------------------------------------------------
log "building zapret_zen_core (maturin) for $ARCH"
rm -rf "$OUTPUT_DIR/wheels"
mkdir -p "$OUTPUT_DIR/wheels"
maturin build --release \
  --manifest-path core-rs/crates/zen-py/Cargo.toml \
  --out "$OUTPUT_DIR/wheels"
"$PYTHON" -m pip install --force-reinstall --no-deps "$OUTPUT_DIR"/wheels/*.whl >/dev/null
NATIVE_MODULE="$("$PYTHON" - <<'PY'
import importlib.machinery
import pathlib
import zapret_zen_core

module = pathlib.Path(zapret_zen_core.__file__).resolve()
candidates = []
if module.suffix in {".so", ".pyd", ".dylib"}:
    candidates.append(module)
else:
    # Modern maturin wheels install the extension as
    # ``zapret_zen_core/__init__.py`` next to a compiled ``*.so``/``*.pyd``.
    suffixes = (*importlib.machinery.EXTENSION_SUFFIXES, ".so", ".pyd")
    for suffix in suffixes:
        candidates.extend(sorted(module.parent.glob(f"*{suffix}")))
if not candidates:
    raise SystemExit(f"no compiled extension found for zapret_zen_core ({module})")
print(candidates[0])
PY
)"
[[ -f "$NATIVE_MODULE" ]] || die "built zapret_zen_core module not found: $NATIVE_MODULE"

# --- Rust sidecar -----------------------------------------------------------
log "building zapret-zen-core sidecar"
cargo build --release -p zen-core-cli --manifest-path core-rs/Cargo.toml
SIDECAR="$ROOT/core-rs/target/release/zapret-zen-core"
[[ -x "$SIDECAR" ]] || die "sidecar was not built: $SIDECAR"
"$SIDECAR" --self-test >/dev/null || die "bundled Rust sidecar failed --self-test"

# --- macOS capture engine (utunws2) -----------------------------------------
log "building macOS zapret2 capture engine (utunws2) for $ARCH"
ENGINE_RUNTIME_DIR="$OUTPUT_DIR/runtime/zapret2-macos"
OUTPUT_DIR="$ENGINE_RUNTIME_DIR" ARCH="$ARCH" \
  bash scripts/build_macos_utunws2.sh
UTUNWS2_BIN="$ENGINE_RUNTIME_DIR/bin/utunws2"
[[ -x "$UTUNWS2_BIN" ]] || die "utunws2 was not built: $UTUNWS2_BIN"

# --- tg-ws-proxy-rs ---------------------------------------------------------
sha256_file() {
  shasum -a 256 "$1" | awk '{print $1}'
}
TG_RS_BINARY="$OUTPUT_DIR/tg-ws-proxy-rs-$ARCH"
if [[ -f "$TG_RS_BINARY" && "$(sha256_file "$TG_RS_BINARY")" == "$TG_RS_BINARY_SHA256" ]]; then
  log "using cached tg-ws-proxy-rs $TG_WS_PROXY_RS_VERSION ($ARCH)"
else
  log "downloading tg-ws-proxy-rs $TG_WS_PROXY_RS_VERSION ($ARCH)"
  TG_RS_TMP="$(mktemp -d)"
  trap 'rm -rf "${TG_RS_TMP:-}"' EXIT
  curl -fsSL --retry 3 -o "$TG_RS_TMP/tgrs.tar.gz" \
    "https://github.com/valnesfjord/tg-ws-proxy-rs/releases/download/$TG_WS_PROXY_RS_VERSION/$TG_RS_ASSET"
  actual_archive="$(sha256_file "$TG_RS_TMP/tgrs.tar.gz")"
  [[ "$actual_archive" == "$TG_RS_ARCHIVE_SHA256" ]] || die "tg-ws-proxy-rs archive checksum mismatch: $actual_archive"
  tar -xzf "$TG_RS_TMP/tgrs.tar.gz" -C "$TG_RS_TMP"
  tg_candidate="$(find "$TG_RS_TMP" -type f -name tg-ws-proxy | head -n 1)"
  [[ -n "$tg_candidate" ]] || die "tg-ws-proxy binary not found in downloaded archive"
  actual_binary="$(sha256_file "$tg_candidate")"
  [[ "$actual_binary" == "$TG_RS_BINARY_SHA256" ]] || die "tg-ws-proxy-rs binary checksum mismatch: $actual_binary"
  install -m 0755 "$tg_candidate" "$TG_RS_BINARY"
  rm -rf "$TG_RS_TMP"
  trap - EXIT
fi

# --- Nuitka app bundle ------------------------------------------------------
log "building Nuitka macOS app bundle"
for old_artifact in "$OUTPUT_DIR"/*.app "$OUTPUT_DIR"/*.build; do
  if [[ -e "$old_artifact" ]]; then
    rm -rf "$old_artifact"
  fi
done
NUITKA_ARGS=(
  --standalone
  --macos-create-app-bundle
  --assume-yes-for-downloads
  --no-deployment-flag=self-execution
  --enable-plugin=pyside6
  --include-qt-plugins=platforms
  --include-module=zapret_zen_core
  --include-package=certifi
  --include-package-data=certifi
  --include-package=pypresence
  --include-data-dir=src/zapret_zen/translations=zapret_zen/translations
  --nofollow-import-to=tkinter
  --macos-app-console-mode=disable
  --macos-app-icon=ui_assets/icons/app.icns
  --macos-app-name="$SHORT_NAME"
  --macos-signed-app-name="$BUNDLE_ID"
  --macos-app-version="$NUITKA_VERSION"
  --macos-app-macos-min-version="$MACOSX_DEPLOYMENT_TARGET"
  --macos-app-category-type=public.app-category.utilities
  --macos-app-mode=gui
  --macos-sign-identity=ad-hoc
  --company-name=peshk0v
  --product-name="$BRAND_NAME"
  --file-version="$NUITKA_VERSION"
  --product-version="$NUITKA_VERSION"
  --output-dir="$OUTPUT_DIR"
  --output-filename=zapret-zen
  --report="$OUTPUT_DIR/nuitka-report.xml"
  src/zapret_zen/main.py
)
if "$PYTHON" -c "import objc, AppKit" >/dev/null 2>&1; then
  log "PyObjC/AppKit found: bundling optional Intel Touch Bar support"
  NUITKA_ARGS+=(--include-package=objc --include-package=AppKit --include-package=Foundation)
else
  log "PyObjC/AppKit not installed: Touch Bar integration will stay disabled"
fi
"$PYTHON" -m nuitka "${NUITKA_ARGS[@]}"

APP_SOURCE=""
for candidate_app in "$OUTPUT_DIR"/*.app; do
  if [[ -d "$candidate_app" ]]; then
    APP_SOURCE="$candidate_app"
    break
  fi
done
[[ -n "$APP_SOURCE" ]] || die "Nuitka did not produce a .app bundle"
APP="$OUTPUT_DIR/$APP_BUNDLE_NAME"
rm -rf "$APP"
mv "$APP_SOURCE" "$APP"
[[ -x "$APP/Contents/MacOS/zapret-zen" ]] || die "Nuitka bundle is missing Contents/MacOS/zapret-zen"

# --- stage resources, metadata and native binaries -------------------------
log "staging resources, Info.plist and native binaries"
"$PYTHON" scripts/package_macos.py stage \
  --app "$APP" \
  --version "$VERSION" \
  --arch "$ARCH" \
  --sidecar "$SIDECAR" \
  --native-module "$NATIVE_MODULE" \
  --tg-ws-proxy-rs "$TG_RS_BINARY" \
  --utunws2 "$UTUNWS2_BIN" \
  --channel "$BUILD_CHANNEL" \
  --executable zapret-zen

# --- normalize bundled dylib references -------------------------------------
log "normalizing bundled Mach-O dependencies"
"$PYTHON" scripts/package_macos.py normalize-deps --app "$APP"

# --- sign / notarize --------------------------------------------------------
log "signing ($SIGN_MODE) and notarization ($NOTARIZE)"
"$PYTHON" scripts/sign_macos_app.py \
  --app "$APP" \
  --arch "$ARCH" \
  --mode "$SIGN_MODE" \
  --notarize "$NOTARIZE" \
  --status "$OUTPUT_DIR/signing-status.json" \
  --work-dir "$OUTPUT_DIR/signing-work"

# --- package ZIP/DMG --------------------------------------------------------
if [[ "$PACKAGE_FORMATS" != "none" ]]; then
  log "packaging distribution artifacts ($PACKAGE_FORMATS)"
  "$PYTHON" scripts/package_macos.py package \
    --app "$APP" \
    --version "$VERSION" \
    --arch "$ARCH" \
    --out "$RELEASE_DIR" \
    --formats "$PACKAGE_FORMATS" \
    --channel "$BUILD_CHANNEL"
fi

# --- validate application bundle -------------------------------------------
log "validating app bundle"
VALIDATE_ARGS=(
  --app "$APP"
  --arch "$ARCH"
  --version "$VERSION"
  --channel "$BUILD_CHANNEL"
  --report "$OUTPUT_DIR/validation-report.json"
  --strict-native-tools
)
if [[ "$NOTARIZE" == "required" || "${REQUIRE_NOTARIZED:-0}" == "1" ]]; then
  VALIDATE_ARGS+=(--require-notarized)
fi
"$PYTHON" scripts/validate_macos_bundle.py "${VALIDATE_ARGS[@]}"

printf '%s\n' "$APP" > "$OUTPUT_DIR/app-path.txt"
log "done: $APP"
if [[ "$PACKAGE_FORMATS" != "none" ]]; then
  for artifact in "$RELEASE_DIR"/zapret-zen-v"${VERSION}"-macos-"${ARCH}".*; do
    if [[ -f "$artifact" ]]; then
      printf '  %s\n' "$artifact"
    fi
  done
fi
