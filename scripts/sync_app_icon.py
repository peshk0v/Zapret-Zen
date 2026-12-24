from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image


ICO_SIZES = [
    (16, 16),
    (20, 20),
    (24, 24),
    (32, 32),
    (40, 40),
    (48, 48),
    (64, 64),
    (96, 96),
    (128, 128),
    (256, 256),
]
HICOLOR_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)


def _load_rgba(path: Path) -> Image.Image:
    image = Image.open(path).convert("RGBA")
    if image.width < 256 or image.height < 256:
        image = image.resize((256, 256), Image.Resampling.LANCZOS)
    return image


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    icons_dir = root / "ui_assets" / "icons"
    png_path = icons_dir / "app.png"
    ico_path = icons_dir / "app.ico"
    shell_png_path = icons_dir / "installer_runtime_icon.png"
    shell_ico_path = icons_dir / "app_shell.ico"
    svg_path = icons_dir / "app.svg"

    if not png_path.is_file():
        raise RuntimeError(f"Failed to load PNG icon: {png_path}")
    base = _load_rgba(png_path)
    base.save(str(ico_path), format="ICO", sizes=ICO_SIZES)

    shell_source = shell_png_path if shell_png_path.exists() else png_path
    shell_base = _load_rgba(shell_source)
    shell_base.save(str(shell_ico_path), format="ICO", sizes=ICO_SIZES)

    # Linux hicolor theme tree used by .deb/.rpm/AUR/AppImage packages.
    hicolor = icons_dir / "hicolor"
    for size in HICOLOR_SIZES:
        target = hicolor / f"{size}x{size}" / "apps" / "zapret-zen.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        resized = base.resize((size, size), Image.Resampling.LANCZOS)
        resized.save(target, format="PNG")
    if svg_path.is_file():
        scalable = hicolor / "scalable" / "apps" / "zapret-zen.svg"
        scalable.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(svg_path, scalable)

    print(f"Synchronized app icons: runtime={ico_path} shell={shell_ico_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
