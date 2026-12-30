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
# Linux desktop icons are drawn nearly edge to edge. The existing artwork had
# ~10% transparent padding on every side (macOS safe area), which made the icon
# look smaller than its neighbours. Keep a small 4% margin and scale the
# original artwork uniformly on its canvas.
ARTWORK_FILL = 0.92


def _load_rgba(path: Path) -> Image.Image:
    image = Image.open(path).convert("RGBA")
    if image.width < 256 or image.height < 256:
        image = image.resize((256, 256), Image.Resampling.LANCZOS)
    return image


def _normalize_artwork(image: Image.Image, fill_ratio: float = ARTWORK_FILL) -> Image.Image:
    """Center the visible artwork and scale it to ``fill_ratio`` of the canvas.

    Only transparent margins are removed; pixel colors, proportions and the
    artwork itself are untouched.
    """
    rgba = image.convert("RGBA")
    bbox = rgba.getchannel("A").getbbox()
    if bbox is None:
        return rgba
    left, top, right, bottom = bbox
    box_w, box_h = right - left, bottom - top
    if box_w <= 0 or box_h <= 0:
        return rgba

    target = min(rgba.width, rgba.height) * fill_ratio
    current = max(box_w, box_h)
    centered_x = (rgba.width - box_w) / 2.0
    centered_y = (rgba.height - box_h) / 2.0
    if (
        abs(current - target) <= max(1.0, target * 0.005)
        and abs(left - centered_x) <= 1.0
        and abs(top - centered_y) <= 1.0
    ):
        return rgba

    scale = target / current
    new_w = max(1, int(round(box_w * scale)))
    new_h = max(1, int(round(box_h * scale)))
    artwork = rgba.crop(bbox).resize((new_w, new_h), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    canvas.paste(artwork, ((rgba.width - new_w) // 2, (rgba.height - new_h) // 2))
    return canvas


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    icons_dir = root / "ui_assets" / "icons"
    png_path = icons_dir / "app.png"
    large_path = icons_dir / "app_large.png"
    ico_path = icons_dir / "app.ico"
    icns_path = icons_dir / "app.icns"
    shell_png_path = icons_dir / "installer_runtime_icon.png"
    shell_ico_path = icons_dir / "app_shell.ico"
    svg_path = icons_dir / "app.svg"
    website_icon_path = root / "docs" / "website" / "assets" / "app-icon.png"

    if not png_path.is_file() and not large_path.is_file():
        raise RuntimeError(f"Failed to load PNG icon: {png_path}")

    high_res: Image.Image | None = None
    if large_path.is_file():
        original = _load_rgba(large_path)
        normalized = _normalize_artwork(original)
        if normalized.tobytes() != original.tobytes():
            normalized.save(large_path, format="PNG")
        high_res = normalized
        base = normalized.resize((512, 512), Image.Resampling.LANCZOS)
    else:
        base = _normalize_artwork(_load_rgba(png_path))

    base.save(png_path, format="PNG")
    if website_icon_path.parent.is_dir():
        base.save(website_icon_path, format="PNG")
    base.save(ico_path, format="ICO", sizes=ICO_SIZES)
    # macOS needs a multi-resolution .icns for the .app bundle and Dock icon.
    # Pillow writes PNG-backed ICNS entries (16..1024 px), which macOS 12+
    # accepts and which avoids requiring iconutil during local builds.
    base_1024 = (high_res or base).resize((1024, 1024), Image.Resampling.LANCZOS)
    base_1024.save(icns_path, format="ICNS")

    shell_source = shell_png_path if shell_png_path.exists() else png_path
    shell_base = _normalize_artwork(_load_rgba(shell_source)) if shell_source != png_path else base
    shell_base.save(shell_ico_path, format="ICO", sizes=ICO_SIZES)

    # Linux hicolor theme tree used by .deb/.rpm/AUR/AppImage packages.
    hicolor = icons_dir / "hicolor"
    size_source = high_res or base
    for size in HICOLOR_SIZES:
        target = hicolor / f"{size}x{size}" / "apps" / "zapret-zen.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        resized = size_source.resize((size, size), Image.Resampling.LANCZOS)
        resized.save(target, format="PNG")
    if svg_path.is_file():
        scalable = hicolor / "scalable" / "apps" / "zapret-zen.svg"
        scalable.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(svg_path, scalable)

    print(
        f"Synchronized app icons: runtime={ico_path} shell={shell_ico_path} macos={icns_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
