#!/usr/bin/env python3
"""Упаковка Linux-бандла Zapret-Zen в tar.gz, .deb и .rpm.

Пример:

    python scripts/package_linux.py all \
        --bundle dist_linux/zapret-zen.dist \
        --version 3.0.1 --arch x86_64 --out release

Скрипт не требует Python-зависимостей проекта: только стандартную библиотеку,
``tar`` и системные ``dpkg-deb``/``rpmbuild`` для соответствующих форматов.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging" / "linux"
HELPER_BINARY = ROOT / "core-rs" / "target" / "release" / "zapret-zen-privileged"
APP_NAME = "zapret-zen"
MAINTAINER = os.environ.get(
    "MAINTAINER", "peshk0v <peshk0v@users.noreply.github.com>"
)
HOMEPAGE = "https://github.com/peshk0v/Zapret-Zen"
DESCRIPTION = (
    "Desktop manager for zapret2/nfqws2 DPI bypass strategies, "
    "Telegram WS proxy and runtime updates."
)

DEB_DEPENDS = ", ".join(
    [
        "python3",
        "procps",
        "libc6",
        "libstdc++6",
        "libgl1",
        "libegl1",
        "libxkbcommon0",
        "libxkbcommon-x11-0",
        "libfontconfig1",
        "libfreetype6",
        "libdbus-1-3",
        "libxcb-cursor0",
        "libxcb-icccm4",
        "libxcb-keysyms1",
        "libxcb-shape0",
        "libxcb-randr0",
        "libxcb-render-util0",
        "libxcb-xinerama0",
        "libxcb-xfixes0",
        "libsm6",
        "libice6",
        "libglib2.0-0",
        "nftables",
        "polkitd | policykit-1",
        "libluajit-5.1-2",
        "libnetfilter-queue1",
        "libnfnetlink0",
        "libmnl0",
        "libcap2",
        "zlib1g",
    ]
)

RPM_REQUIRES = " ".join(
    [
        "python3",
        "procps-ng",
        "glibc",
        "libstdc++",
        "mesa-libGL",
        "libxkbcommon",
        "libxkbcommon-x11",
        "fontconfig",
        "freetype",
        "dbus-libs",
        "nftables",
        "polkit",
        "luajit",
        "libnetfilter_queue",
        "libnfnetlink",
        "libmnl",
        "libcap",
        "zlib",
    ]
)


def artifact_name(version: str, arch: str, suffix: str) -> str:
    """Release asset name: version and architecture, so assets never collide."""
    return f"{APP_NAME}-v{version}-linux-{arch}.{suffix}"


def read_version() -> str:
    init = ROOT / "src" / "zapret_zen" / "__init__.py"
    try:
        match = re.search(r'__version__\s*=\s*"([^"]+)"', init.read_text(encoding="utf-8"))
        if match:
            return match.group(1)
    except OSError:
        pass
    return "0.0.0"


def normalize_deb_version(version: str) -> str:
    value = re.sub(r"[^0-9A-Za-z.+~]", ".", version).strip(".")
    return value or "0.0.0"


def normalize_rpm_version(version: str) -> str:
    value = re.sub(r"[^0-9A-Za-z.+~]", ".", version).strip(".")
    return value or "0.0.0"


def run(command: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise SystemExit(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def ensure_bundle(bundle: Path) -> None:
    if not bundle.is_dir():
        raise SystemExit(f"bundle directory not found: {bundle}")
    executable = bundle / APP_NAME
    if not executable.is_file():
        raise SystemExit(f"bundle has no {APP_NAME} executable: {bundle}")
    executable.chmod(0o755)


def copy_tree(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)


def _copy_license_texts(target: Path) -> None:
    """Canonical licence texts travel with every artefact."""
    licenses = ROOT / "third-party-licenses"
    if not licenses.is_dir():
        return
    destination = target / "third-party-licenses"
    if destination.exists():
        shutil.rmtree(destination, ignore_errors=True)
    shutil.copytree(licenses, destination)


def stage_payload(bundle: Path, stage: Path, version: str, package_format: str = "") -> Path:
    """Собрать FHS-раскладку пакета в ``stage`` и вернуть корень."""
    ensure_bundle(bundle)
    appdir = stage / "usr" / "lib" / APP_NAME
    copy_tree(bundle, appdir)

    # Nuitka standalone: бинарник и lib/ лежат вместе. Запускаем его напрямую,
    # чтобы sys.executable указывал на каталог с runtime/ и lib/.
    wrapper = stage / "usr" / "bin" / APP_NAME
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    env_lines = ""
    if package_format in {"deb", "rpm"}:
        env_lines = (
            f"export ZAPRET_ZEN_PACKAGE_FORMAT={package_format}\n"
        )
    wrapper.write_text(
        "#!/bin/sh\n"
        f"{env_lines}"
        f'exec /usr/lib/{APP_NAME}/{APP_NAME} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)

    if package_format in {"deb", "rpm"}:
        marker_dir = stage / "usr" / "share" / APP_NAME
        marker_dir.mkdir(parents=True, exist_ok=True)
        (marker_dir / f".{package_format}-install").write_text(
            f"format={package_format}\nversion={version}\n",
            encoding="utf-8",
        )

    desktop = stage / "usr" / "share" / "applications" / f"{APP_NAME}.desktop"
    desktop.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PACKAGING / f"{APP_NAME}.desktop", desktop)

    hicolor_source = bundle / "ui_assets" / "icons" / "hicolor"
    if not hicolor_source.is_dir():
        hicolor_source = ROOT / "ui_assets" / "icons" / "hicolor"
    hicolor_target = stage / "usr" / "share" / "icons" / "hicolor"
    if hicolor_source.is_dir():
        copy_tree(hicolor_source, hicolor_target)
    else:
        icon_source = bundle / "ui_assets" / "icons" / "app.png"
        if not icon_source.is_file():
            icon_source = ROOT / "ui_assets" / "icons" / "app.png"
        icon = hicolor_target / "256x256" / "apps" / f"{APP_NAME}.png"
        icon.parent.mkdir(parents=True, exist_ok=True)
        if icon_source.is_file():
            shutil.copy2(icon_source, icon)

    helper = stage / "usr" / "libexec" / APP_NAME / f"{APP_NAME}-privileged"
    helper.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_helper_binary(bundle), helper)
    helper.chmod(0o755)

    policy = stage / "usr" / "share" / "polkit-1" / "actions" / "org.zapretzen.policy"
    policy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PACKAGING / "org.zapretzen.policy", policy)

    # Admin-group users start the helper without a repeated password prompt;
    # other users still authenticate through the policy above.
    rules = stage / "usr" / "share" / "polkit-1" / "rules.d" / "49-zapret-zen.rules"
    rules.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PACKAGING / "49-zapret-zen.rules", rules)

    cache = stage / "var" / "cache" / "zapret-zen"
    cache.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o755)

    license_dir = stage / "usr" / "share" / "licenses" / APP_NAME
    license_dir.mkdir(parents=True, exist_ok=True)
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, license_dir / name)
    _copy_license_texts(license_dir)

    doc_dir = stage / "usr" / "share" / "doc" / APP_NAME
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "README").write_text(
        f"Zapret-Zen {version}\n\n"
        f"{DESCRIPTION}\n\n"
        "Run `zapret-zen` from the application menu or terminal. The first start\n"
        "asks for polkit authentication to configure nftables and launch nfqws2.\n",
        encoding="utf-8",
    )
    return stage


def _helper_binary(bundle: Path) -> Path:
    """The Rust privileged helper, built by ``build_linux_bundle.sh``."""
    packaged = bundle / "libexec" / f"{APP_NAME}-privileged"
    if packaged.is_file():
        return packaged
    if HELPER_BINARY.is_file():
        return HELPER_BINARY
    raise SystemExit(
        "zapret-zen-privileged is missing: run "
        "`cargo build --release -p zen-privileged --manifest-path core-rs/Cargo.toml` "
        "or build the bundle first"
    )


def build_tar(bundle: Path, version: str, arch: str, out: Path) -> Path:
    ensure_bundle(bundle)
    out.mkdir(parents=True, exist_ok=True)
    folder = f"{APP_NAME}-{version}-linux-{arch}"
    with tempfile.TemporaryDirectory(prefix="zapret-zen-tar-") as temp:
        release_root = Path(temp) / folder
        copy_tree(bundle, release_root)
        # Портативный архив несёт helper рядом с приложением.
        helper_dir = release_root / "libexec"
        helper_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_helper_binary(bundle), helper_dir / f"{APP_NAME}-privileged")
        (helper_dir / f"{APP_NAME}-privileged").chmod(0o755)
        shutil.copy2(PACKAGING / f"{APP_NAME}.desktop", release_root / f"{APP_NAME}.desktop")
        shutil.copy2(PACKAGING / "org.zapretzen.policy", release_root / "org.zapretzen.policy")
        shutil.copy2(PACKAGING / "49-zapret-zen.rules", release_root / "49-zapret-zen.rules")
        # Архив — единственный источник для AUR (-bin) и для ручной установки,
        # поэтому документы лицензии должны ехать внутри.
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            source = ROOT / name
            if source.is_file():
                shutil.copy2(source, release_root / name)
        _copy_license_texts(release_root)
        target = out / artifact_name(version, arch, "tar.gz")
        run(["tar", "-czf", str(target), "-C", temp, folder])
    return target


def build_deb(bundle: Path, version: str, arch: str, out: Path) -> Path:
    if shutil.which("dpkg-deb") is None:
        raise SystemExit("dpkg-deb is not installed; skipping .deb (install dpkg)")
    out.mkdir(parents=True, exist_ok=True)
    deb_arch = {"x86_64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(arch, arch)
    with tempfile.TemporaryDirectory(prefix="zapret-zen-deb-") as temp:
        stage = Path(temp) / "stage"
        stage_payload(bundle, stage, version, package_format="deb")
        debian = stage / "DEBIAN"
        debian.mkdir(parents=True, exist_ok=True)
        installed_size = sum(
            item.stat().st_size for item in stage.rglob("*") if item.is_file()
        ) // 1024
        (debian / "control").write_text(
            "\n".join(
                [
                    f"Package: {APP_NAME}",
                    f"Version: {normalize_deb_version(version)}",
                    "Section: net",
                    "Priority: optional",
                    f"Architecture: {deb_arch}",
                    f"Depends: {DEB_DEPENDS}",
                    f"Maintainer: {MAINTAINER}",
                    f"Homepage: {HOMEPAGE}",
                    f"Installed-Size: {installed_size}",
                    f"Description: {DESCRIPTION}",
                    " Zapret-Zen provides a PySide6 desktop UI for zapret2/nfqws2,",
                    " Telegram WS proxy and runtime updates. Privileged operations",
                    " (nftables and nfqws2) are performed through a polkit helper.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        (debian / "postinst").write_text(
            "#!/bin/sh\n"
            "set -e\n"
            "install -d -m 0755 /var/cache/zapret-zen\n"
            "if command -v update-desktop-database >/dev/null 2>&1; then\n"
            "  update-desktop-database -q /usr/share/applications || true\n"
            "fi\n"
            "if command -v gtk-update-icon-cache >/dev/null 2>&1; then\n"
            "  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        (debian / "prerm").write_text(
            "#!/bin/sh\n"
            "set -e\n"
            "if command -v nft >/dev/null 2>&1; then\n"
            "  nft delete table inet zapret_zen 2>/dev/null || true\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        (debian / "postrm").write_text(
            "#!/bin/sh\n"
            "set -e\n"
            "if command -v update-desktop-database >/dev/null 2>&1; then\n"
            "  update-desktop-database -q /usr/share/applications || true\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        for script in ("postinst", "prerm", "postrm"):
            (debian / script).chmod(0o755)
        target = out / artifact_name(version, arch, "deb")
        run(["dpkg-deb", "--build", "--root-owner-group", str(stage), str(target)])
    return target


def _rpm_quote(path: str) -> str:
    # %files не любит пробелы: экранируем обратным слэшем, а % — как макрос.
    return path.replace("\\", "\\\\").replace("%", "%%").replace(" ", "\\ ")


_RPM_OWNED_DIRS = (
    "/usr/lib/zapret-zen",
    "/usr/share/zapret-zen",
    "/usr/libexec/zapret-zen",
    "/usr/share/doc/zapret-zen",
    "/usr/share/licenses/zapret-zen",
    "/var/cache/zapret-zen",
)


def _rpm_files(stage: Path) -> list[str]:
    lines: list[str] = []
    for path in sorted(stage.rglob("*")):
        relative = "/" + str(path.relative_to(stage))
        if path.is_dir():
            # Стандартные /usr, /usr/bin, /usr/share принадлежат filesystem;
            # перечисляем только каталоги, которые реально создаёт пакет.
            if relative == "/var/cache/zapret-zen" or relative.startswith(_RPM_OWNED_DIRS):
                lines.append(f"%dir {_rpm_quote(relative)}")
        else:
            mode = oct(path.stat().st_mode & 0o777)[2:].zfill(4)
            lines.append(f"%attr({mode},root,root) {_rpm_quote(relative)}")
    return lines


def build_rpm(bundle: Path, version: str, arch: str, out: Path) -> Path:
    if shutil.which("rpmbuild") is None:
        raise SystemExit("rpmbuild is not installed; skipping .rpm (install rpm/rpm-build)")
    out.mkdir(parents=True, exist_ok=True)
    rpm_arch = {"x86_64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(arch, arch)
    with tempfile.TemporaryDirectory(prefix="zapret-zen-rpm-") as temp:
        temp_root = Path(temp)
        stage = temp_root / "stage"
        stage_payload(bundle, stage, version, package_format="rpm")
        topdir = temp_root / "rpmbuild"
        for name in ("BUILD", "BUILDROOT", "RPMS", "SOURCES", "SPECS", "SRPMS"):
            (topdir / name).mkdir(parents=True, exist_ok=True)
        spec = topdir / "SPECS" / f"{APP_NAME}.spec"
        files = "\n".join(_rpm_files(stage))
        spec.write_text(
            "\n".join(
                [
                    f"%global _topdir {topdir}",
                    f"%global __os_install_post %{{nil}}",
                    f"Name: {APP_NAME}",
                    f"Version: {normalize_rpm_version(version)}",
                    "Release: 1",
                    "Summary: Desktop manager for zapret2/nfqws2 DPI bypass",
                    f"License: MIT",
                    f"URL: {HOMEPAGE}",
                    f"BuildArch: {rpm_arch}",
                    f"Requires: {RPM_REQUIRES}",
                    "",
                    "%description",
                    DESCRIPTION,
                    "",
                    "%prep",
                    "",
                    "%build",
                    "",
                    "%install",
                    "rm -rf %{buildroot}",
                    "mkdir -p %{buildroot}",
                    f"cp -a {stage}/. %{{buildroot}}/",
                    "",
                    "%post",
                    "install -d -m 0755 /var/cache/zapret-zen",
                    "if command -v update-desktop-database >/dev/null 2>&1; then",
                    "  update-desktop-database -q /usr/share/applications || true",
                    "fi",
                    "if command -v gtk-update-icon-cache >/dev/null 2>&1; then",
                    "  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true",
                    "fi",
                    "",
                    "%preun",
                    "if command -v nft >/dev/null 2>&1; then",
                    "  nft delete table inet zapret_zen 2>/dev/null || true",
                    "fi",
                    "",
                    "%files",
                    files,
                    "",
                ]
            ),
            encoding="utf-8",
        )
        run(
            [
                "rpmbuild",
                "-bb",
                "--define",
                f"_topdir {topdir}",
                "--define",
                "_build_id_links none",
                str(spec),
            ]
        )
        produced = list((topdir / "RPMS" / rpm_arch).glob("*.rpm"))
        if not produced:
            raise SystemExit("rpmbuild produced no package")
        target = out / artifact_name(version, arch, "rpm")
        shutil.copy2(produced[0], target)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("format", choices=["tar", "deb", "rpm", "all"])
    parser.add_argument("--bundle", type=Path, required=True, help="Nuitka .dist directory")
    parser.add_argument("--version", default="")
    parser.add_argument("--arch", default="x86_64")
    parser.add_argument("--out", type=Path, default=ROOT / "release")
    args = parser.parse_args(argv)

    bundle = args.bundle.resolve()
    version = args.version or read_version()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    builders = {
        "tar": build_tar,
        "deb": build_deb,
        "rpm": build_rpm,
    }
    formats = list(builders) if args.format == "all" else [args.format]
    produced: list[Path] = []
    errors: list[str] = []
    for fmt in formats:
        try:
            produced.append(builders[fmt](bundle, version, args.arch, out))
        except SystemExit as error:
            errors.append(f"{fmt}: {error}")
    for path in produced:
        print(path)
    for error in errors:
        print(f"warning: {error}", file=sys.stderr)
    return 1 if errors and not produced else 0


if __name__ == "__main__":
    raise SystemExit(main())
