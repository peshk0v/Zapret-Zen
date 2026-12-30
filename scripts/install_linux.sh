#!/usr/bin/env bash
# Zapret-Zen Linux installer.
#
#   curl -fsSL https://github.com/peshk0v/Zapret-Zen/releases/latest/download/install.sh | bash
#   curl -fsSL .../install.sh | bash -s -- --beta
#
# The script detects the distribution, downloads the matching .deb/.rpm or the
# portable tar.gz, verifies SHA256SUMS.txt and installs the system-wide helper,
# polkit policy and desktop entry. It never stores a password.

set -euo pipefail

REPO="peshk0v/Zapret-Zen"
GITHUB="https://github.com/${REPO}"
API="https://api.github.com/repos/${REPO}"

CHANNEL="stable"
VERSION=""
EXPLICIT_VERSION=0
UNINSTALL=0
PURGE=0
DRY_RUN=0
APP_BRAND="Zapret-Zen by peshk0v"
INSTALL_NAME="zapret-zen"
INSTALL_DIR="/opt/zapret-zen"
LAUNCHER="zapret-zen"
DESKTOP_NAME="zapret-zen.desktop"
PROFILE_NAME=".zapret-zen"

TMP=""
SUDO=""

log() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

has() { command -v "$1" >/dev/null 2>&1; }

require_tools() {
    local tool
    for tool in curl tar sha256sum awk find; do
        has "$tool" || die "required tool not found: $tool"
    done
}

usage() {
    cat <<'EOF'
Zapret-Zen Linux installer

Usage:
  install.sh [options]

Options:
  --beta              install the latest beta (prerelease)
  --version VERSION   install a specific release tag or version (e.g. 3.1b5)
  --uninstall         remove Zapret-Zen, keep the user profile
  --purge             with --uninstall, also remove ~/.zapret-zen
  --dry-run           print what would be installed and exit
  -h, --help          show this help

The installer selects .deb for apt, .rpm for dnf/zypper, the AUR package on
Arch when yay/paru is available, and falls back to the portable tar.gz.
Release assets are verified against SHA256SUMS.txt before installation.
EOF
}

cleanup() {
    if [ -n "$TMP" ] && [ -d "$TMP" ]; then
        rm -rf "$TMP"
    fi
}
trap cleanup EXIT

parse_args() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --beta)
                CHANNEL="beta"
                ;;
            --version)
                [ "$#" -ge 2 ] || die "--version requires a value"
                VERSION="$2"
                EXPLICIT_VERSION=1
                shift
                ;;
            --version=*)
                VERSION="${1#*=}"
                EXPLICIT_VERSION=1
                ;;
            --uninstall)
                UNINSTALL=1
                ;;
            --purge)
                PURGE=1
                ;;
            --dry-run)
                DRY_RUN=1
                ;;
            -h|--help)
                usage
                exit 0
                ;;
            *)
                die "unknown option: $1 (see --help)"
                ;;
        esac
        shift
    done
}

setup_sudo() {
    if [ "$(id -u)" -eq 0 ]; then
        SUDO=""
    else
        has sudo || die "sudo is required (run as root or install sudo)"
        SUDO="sudo"
    fi
}

run_root() {
    if [ -n "$SUDO" ]; then
        "$SUDO" "$@"
    else
        "$@"
    fi
}

detect_arch() {
    case "$(uname -m)" in
        x86_64|amd64)
            ARCH="x86_64"
            ;;
        aarch64|arm64)
            ARCH="aarch64"
            ;;
        *)
            die "unsupported architecture: $(uname -m). Supported Linux architectures: x86_64, aarch64."
            ;;
    esac
}

resolve_tag() {
    if [ "$EXPLICIT_VERSION" -eq 1 ]; then
        [ -n "$VERSION" ] || die "--version requires a non-empty value"
        VERSION="${VERSION#v}"
        TAG="$VERSION"
        case "$VERSION" in
            *b[0-9]*) CHANNEL="beta" ;;
        esac
        return
    fi

    if [ "$CHANNEL" = "beta" ]; then
        local json="$TMP/releases.json"
        curl -fsSL --retry 3 --connect-timeout 15 \
            "$API/releases?per_page=30" -o "$json" \
            || die "cannot query GitHub releases (use --version <tag> as a fallback)"
        TAG="$(awk '
            /"draft":/ { draft = ($0 ~ /true/) }
            /"tag_name":/ {
                line = $0
                sub(/.*"tag_name": *"/, "", line)
                sub(/".*/, "", line)
                tag = line
            }
            /"prerelease": true/ {
                if (!draft && tag != "") { print tag; exit }
            }
        ' "$json")"
        [ -n "$TAG" ] || die "no beta release found (use --version <tag>)"
    else
        local url
        url="$(curl -fsSIL -o /dev/null -w '%{url_effective}' \
            "$GITHUB/releases/latest")" \
            || die "cannot resolve the latest stable release"
        TAG="${url##*/}"
        [ -n "$TAG" ] || die "cannot resolve the latest stable release tag"
    fi
    VERSION="${TAG#v}"
    case "$VERSION" in
        *b[0-9]*) CHANNEL="beta" ;;
    esac
}

set_channel_layout() {
    if [ "$CHANNEL" = "beta" ]; then
        APP_BRAND="Zapret-Zen Beta by peshk0v"
        INSTALL_NAME="zapret-zen-beta"
        INSTALL_DIR="/opt/zapret-zen-beta"
        LAUNCHER="zapret-zen-beta"
        DESKTOP_NAME="zapret-zen-beta.desktop"
        PROFILE_NAME=".zapret-zen-beta"
    else
        APP_BRAND="Zapret-Zen by peshk0v"
        INSTALL_NAME="zapret-zen"
        INSTALL_DIR="/opt/zapret-zen"
        LAUNCHER="zapret-zen"
        DESKTOP_NAME="zapret-zen.desktop"
        PROFILE_NAME=".zapret-zen"
    fi
}

asset_url() {
    printf '%s/releases/download/%s/%s' "$GITHUB" "$TAG" "$1"
}

asset_exists() {
    curl -fsIL --retry 2 --connect-timeout 15 "$(asset_url "$1")" >/dev/null 2>&1
}

choose_method() {
    local deb="zapret-zen-v${VERSION}-linux-${ARCH}.deb"
    local rpm="zapret-zen-v${VERSION}-linux-${ARCH}.rpm"
    local tar="zapret-zen-v${VERSION}-linux-${ARCH}.tar.gz"

    AUR_HELPER="$(command -v yay 2>/dev/null || command -v paru 2>/dev/null || true)"

    # The published AUR PKGBUILDs declare arch=('x86_64') and carry a single
    # checksum, so do not route aarch64 hosts to them until AUR lists aarch64.
    if [ "$ARCH" = "x86_64" ] && [ "$EXPLICIT_VERSION" -eq 0 ] && has pacman && [ -n "$AUR_HELPER" ] \
        && { [ "$(id -u)" -ne 0 ] || [ -n "${SUDO_USER:-}" ]; }; then
        PM="aur"
        ASSET=""
        return
    fi
    if has apt-get && asset_exists "$deb"; then
        PM="apt"
        ASSET="$deb"
        return
    fi
    if has dnf && asset_exists "$rpm"; then
        PM="dnf"
        ASSET="$rpm"
        return
    fi
    if has zypper && asset_exists "$rpm"; then
        PM="zypper"
        ASSET="$rpm"
        return
    fi
    if asset_exists "$tar"; then
        PM="tar"
        ASSET="$tar"
        return
    fi

    if [ "$CHANNEL" = "stable" ]; then
        die "release ${TAG} has no Linux packages yet. Linux builds start with 3.1; use --beta or --version <tag>."
    fi
    die "release ${TAG} has no Linux assets for ${ARCH}"
}

download_asset() {
    local file="$TMP/$ASSET"
    local sums="$TMP/SHA256SUMS.txt"
    local line

    log "Downloading $ASSET"
    curl -fL --retry 3 --connect-timeout 20 -o "$file" "$(asset_url "$ASSET")" \
        || die "cannot download $ASSET"

    curl -fL --retry 3 --connect-timeout 20 -o "$sums" "$(asset_url "SHA256SUMS.txt")" \
        || die "cannot download SHA256SUMS.txt"

    line="$(awk -v a="$ASSET" '$2 == a || $2 == "./" a { print; exit }' "$sums")"
    [ -n "$line" ] || die "SHA256SUMS.txt has no entry for $ASSET"

    printf '%s\n' "$line" > "$TMP/asset.sha256"
    ( cd "$TMP" && sha256sum -c asset.sha256 >/dev/null ) \
        || die "checksum mismatch for $ASSET"
    log "Checksum verified"
}

install_apt() {
    local file="$1"
    if ! run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "$file"; then
        warn "apt-get failed, retrying with dpkg"
        run_root dpkg -i "$file" || true
        run_root env DEBIAN_FRONTEND=noninteractive apt-get -f install -y
    fi
}

install_rpm() {
    local file="$1"
    case "$PM" in
        dnf)
            run_root dnf install -y --nogpgcheck "$file"
            ;;
        zypper)
            run_root zypper --non-interactive install --allow-unsigned-rpm "$file"
            ;;
        *)
            die "unsupported rpm package manager"
            ;;
    esac
}

install_aur() {
    local package="zapret-zen-bin"
    if [ "$CHANNEL" = "beta" ]; then
        package="zapret-zen-beta-bin"
    fi
    if [ "$(id -u)" -eq 0 ]; then
        [ -n "${SUDO_USER:-}" ] || die "run the AUR install as a regular user, not root"
        runuser -u "$SUDO_USER" -- "$AUR_HELPER" -S --noconfirm "$package"
    else
        "$AUR_HELPER" -S --noconfirm "$package"
    fi
}

install_tar() {
    local file="$1"
    local extract="$TMP/extract"
    local root

    mkdir -p "$extract"
    tar -xzf "$file" -C "$extract"
    root="$(find "$extract" -mindepth 1 -maxdepth 1 -type d -print -quit)"
    [ -n "$root" ] || die "unexpected archive layout"

    run_root rm -rf "$INSTALL_DIR"
    run_root install -d -m 0755 "$INSTALL_DIR"
    run_root cp -a "$root/." "$INSTALL_DIR/"
    # The archive preserves the builder's uid; a non-root helper in /opt would
    # be picked up by find_privileged_helper() and pkexec would either refuse
    # it or trust a user-writable binary.
    run_root chown -R root:root "$INSTALL_DIR"
    run_root chmod -R go-w "$INSTALL_DIR"
    run_root rm -rf "$INSTALL_DIR/libexec"

    run_root install -d -m 0755 /usr/libexec/zapret-zen
    [ -f "$root/libexec/zapret-zen-privileged" ] \
        || die "archive has no privileged helper"
    run_root install -m 0755 "$root/libexec/zapret-zen-privileged" \
        /usr/libexec/zapret-zen/zapret-zen-privileged

    if [ -f "$root/org.zapretzen.policy" ]; then
        run_root install -Dm644 "$root/org.zapretzen.policy" \
            /usr/share/polkit-1/actions/org.zapretzen.policy
    fi
    if [ -f "$root/49-zapret-zen.rules" ]; then
        run_root install -Dm644 "$root/49-zapret-zen.rules" \
            /usr/share/polkit-1/rules.d/49-zapret-zen.rules
    fi
    if [ -f "$root/$DESKTOP_NAME" ]; then
        run_root install -Dm644 "$root/$DESKTOP_NAME" \
            "/usr/share/applications/$DESKTOP_NAME"
    fi
    if [ -d "$root/ui_assets/icons/hicolor" ]; then
        for icon in "$root"/ui_assets/icons/hicolor/*/apps/*; do
            [ -f "$icon" ] || continue
            relative="${icon#"$root/ui_assets/icons/hicolor/"}"
            run_root install -Dm644 "$icon" "/usr/share/icons/hicolor/$relative"
        done
    elif [ -f "$root/ui_assets/icons/app.png" ]; then
        run_root install -Dm644 "$root/ui_assets/icons/app.png" \
            /usr/share/icons/hicolor/256x256/apps/zapret-zen.png
    fi

    cat > "$TMP/$LAUNCHER" <<EOF
#!/bin/sh
export ZAPRET_ZEN_PACKAGE_FORMAT=tar.gz
exec $INSTALL_DIR/zapret-zen "\$@"
EOF
    run_root install -m 0755 "$TMP/$LAUNCHER" "/usr/bin/$LAUNCHER"
    run_root install -d -m 0755 "/usr/share/$INSTALL_NAME"

    if [ -f "$root/LICENSE" ]; then
        run_root install -Dm644 "$root/LICENSE" "/usr/share/licenses/$INSTALL_NAME/LICENSE"
    fi
    if [ -f "$root/THIRD_PARTY_NOTICES.md" ]; then
        run_root install -Dm644 "$root/THIRD_PARTY_NOTICES.md" \
            "/usr/share/licenses/$INSTALL_NAME/THIRD_PARTY_NOTICES.md"
    fi
    if [ -d "$root/third-party-licenses" ]; then
        run_root mkdir -p "/usr/share/licenses/$INSTALL_NAME/third-party-licenses"
        run_root cp -a "$root/third-party-licenses/." \
            "/usr/share/licenses/$INSTALL_NAME/third-party-licenses/"
    fi

    if has update-desktop-database; then
        run_root update-desktop-database -q /usr/share/applications || true
    fi
    if has gtk-update-icon-cache; then
        run_root gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
    fi
}

install_package() {
    case "$PM" in
        aur)
            install_aur
            ;;
        apt)
            download_asset
            install_apt "$TMP/$ASSET"
            ;;
        dnf|zypper)
            download_asset
            install_rpm "$TMP/$ASSET"
            ;;
        tar)
            download_asset
            install_tar "$TMP/$ASSET"
            ;;
        *)
            die "internal error: unknown package manager"
            ;;
    esac
}

check_runtime_dependencies() {
    if ! has nft && ! has iptables; then
        warn "nftables/iptables not found; install nftables before starting the engine"
    fi
    if ! has pkexec; then
        warn "pkexec not found; install polkit so the privileged helper can start"
    fi
}

uninstall() {
    local removed=0
    local package

    for package in zapret-zen zapret-zen-beta; do
        if has dpkg && dpkg -s "$package" >/dev/null 2>&1; then
            if [ "$DRY_RUN" -eq 1 ]; then
                log "Would run: apt-get remove -y $package"
            else
                run_root env DEBIAN_FRONTEND=noninteractive apt-get remove -y "$package"
            fi
            removed=1
        fi
        if has rpm && rpm -q "$package" >/dev/null 2>&1; then
            if [ "$DRY_RUN" -eq 1 ]; then
                log "Would remove the $package rpm package"
            elif has zypper; then
                run_root zypper --non-interactive remove -y "$package"
            else
                run_root dnf remove -y "$package" || run_root rpm -e "$package"
            fi
            removed=1
        fi
    done
    if has pacman; then
        for package in zapret-zen-bin zapret-zen-beta-bin; do
            if pacman -Q "$package" >/dev/null 2>&1; then
                if [ "$DRY_RUN" -eq 1 ]; then
                    log "Would run: pacman -R --noconfirm $package"
                else
                    run_root pacman -R --noconfirm "$package"
                fi
                removed=1
            fi
        done
    fi

    if [ "$DRY_RUN" -eq 1 ]; then
        log "Would remove /opt/zapret-zen, /opt/zapret-zen-beta, /usr/libexec/zapret-zen, polkit files and both desktop entries"
    else
        run_root rm -rf /opt/zapret-zen /opt/zapret-zen-beta /usr/libexec/zapret-zen \
            /usr/share/zapret-zen /usr/share/zapret-zen-beta
        run_root rm -f /usr/bin/zapret-zen /usr/bin/zapret-zen-beta \
            /usr/share/applications/zapret-zen.desktop \
            /usr/share/applications/zapret-zen-beta.desktop \
            /usr/share/polkit-1/actions/org.zapretzen.policy \
            /usr/share/polkit-1/rules.d/49-zapret-zen.rules
        run_root sh -c 'rm -f /usr/share/icons/hicolor/*/apps/zapret-zen.png /usr/share/icons/hicolor/*/apps/zapret-zen.svg'
        if has nft; then
            run_root nft delete table inet zapret_zen 2>/dev/null || true
            run_root nft delete table inet zapret_zen_quic 2>/dev/null || true
        fi
    fi

    local user="${SUDO_USER:-${USER:-}}"
    local home=""
    if [ -n "$user" ] && has getent; then
        home="$(getent passwd "$user" | cut -d: -f6)"
    elif [ -n "${HOME:-}" ]; then
        home="$HOME"
    fi

    # Remove the per-user XDG autostart entry so the next login does not try
    # to launch a removed installation. The user profile under ~/.zapret-zen
    # is kept unless --purge was requested.
    if [ -n "$home" ]; then
        local autostart_dir="${XDG_CONFIG_HOME:-$home/.config}/autostart"
        local autostart_entry
        for autostart_entry in \
            "$autostart_dir/zapret-zen.desktop" \
            "$autostart_dir/zapret-zen-beta.desktop"; do
            if [ -f "$autostart_entry" ]; then
                if [ "$DRY_RUN" -eq 1 ]; then
                    log "Would remove $autostart_entry"
                else
                    rm -f "$autostart_entry"
                fi
            fi
        done
    fi

    if [ "$PURGE" -eq 1 ]; then
        for PROFILE_NAME in .zapret-zen .zapret-zen-beta; do
            if [ -n "$home" ] && [ -d "$home/$PROFILE_NAME" ]; then
                if [ "$DRY_RUN" -eq 1 ]; then
                    log "Would remove $home/$PROFILE_NAME"
                else
                    rm -rf -- "${home:?}/${PROFILE_NAME:?}"
                fi
            fi
        done
    fi

    if [ "$removed" -eq 0 ]; then
        log "No package-manager installation found; local files were removed."
    fi
    log "Uninstall complete"
}

main() {
    parse_args "$@"
    TMP="$(mktemp -d "${TMPDIR:-/tmp}/zapret-zen-install.XXXXXX")"

    if [ "$UNINSTALL" -eq 1 ]; then
        setup_sudo
        uninstall
        return
    fi

    [ "$(uname -s)" = "Linux" ] || die "this installer supports Linux only"
    require_tools
    detect_arch
    resolve_tag
    set_channel_layout
    choose_method

    if [ "$DRY_RUN" -eq 1 ]; then
        log "Release:  $TAG"
        log "Channel:  $CHANNEL"
        log "Arch:     $ARCH"
        log "Method:   $PM"
        if [ -n "$ASSET" ]; then
            log "Asset:    $ASSET"
        fi
        if [ "$PM" = "aur" ]; then
            if [ "$CHANNEL" = "beta" ]; then
                log "AUR package: zapret-zen-beta-bin"
            else
                log "AUR package: zapret-zen-bin"
            fi
        fi
        return
    fi

    setup_sudo
    install_package
    check_runtime_dependencies

    log ""
    log "${APP_BRAND} ${VERSION} installed."
    log "Run '$LAUNCHER' or use the application menu."
    log "The first privileged start asks for polkit authentication."
}

main "$@"
