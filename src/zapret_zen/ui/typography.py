"""Centralized typography for Zapret-Zen.

All application text uses the bundled fonts:

* ``JetBrains Mono`` -- the primary interface font (body text, buttons,
  labels, settings, statuses, navigation, technical information).
* ``Space Grotesk`` -- headings, section titles and prominent labels.

Fonts are registered from ``ui_assets/fonts`` instead of relying on fonts
installed on the user's system.  Every widget/stylesheet obtains its font
families from this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

BODY_FONT_FAMILY = "JetBrains Mono"
HEADING_FONT_FAMILY = "Space Grotesk"

BODY_FONT_FILES: tuple[str, ...] = (
    "JetBrainsMono-Regular.ttf",
    "JetBrainsMono-Medium.ttf",
    "JetBrainsMono-Bold.ttf",
    "JetBrainsMono-Italic.ttf",
)
HEADING_FONT_FILES: tuple[str, ...] = (
    "SpaceGrotesk[wght].ttf",
)

BODY_FONT_STACK = f'"{BODY_FONT_FAMILY}", "DejaVu Sans Mono", "Liberation Mono", monospace'
HEADING_FONT_STACK = f'"{HEADING_FONT_FAMILY}", "{BODY_FONT_FAMILY}", sans-serif'

# Typography scale (point sizes) shared by widgets and stylesheets.
FONT_SIZE_BODY = 10
FONT_SIZE_SMALL = 9
FONT_SIZE_LABEL = 9
FONT_SIZE_SECTION = 11
FONT_SIZE_TITLE = 13
FONT_SIZE_HERO = 20
FONT_SIZE_MONO_STATUS = 10

# Letter spacing (Qt uses pixels here with AbsoluteSpacing).
LETTER_SPACING_STATUS = 0.6
LETTER_SPACING_HEADING = 0.2


@dataclass(frozen=True)
class FontFamilies:
    body: str
    heading: str

    @property
    def body_stack(self) -> str:
        return BODY_FONT_STACK if self.body == BODY_FONT_FAMILY else f'"{self.body}", "DejaVu Sans Mono", monospace'

    @property
    def heading_stack(self) -> str:
        if self.heading == HEADING_FONT_FAMILY:
            return HEADING_FONT_STACK
        return f'"{self.heading}", "{self.body}", sans-serif'


_LOADED_FAMILIES: dict[str, FontFamilies] = {}


def _register_family(files: tuple[str, ...], preferred: str, font_dir: Path, fallback: str) -> str:
    resolved = fallback
    found_preferred = False
    for file_name in files:
        path = font_dir / file_name
        if not path.is_file():
            continue
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id < 0:
            continue
        families = QFontDatabase.applicationFontFamilies(font_id)
        for family in families:
            family_text = str(family or "").strip()
            if not family_text:
                continue
            if family_text.casefold() == preferred.casefold():
                resolved = family_text
                found_preferred = True
                break
            # Variable fonts sometimes report "<Family> Light"; keep the base
            # family name requested by the stylesheet.
            if not found_preferred and family_text.casefold().startswith(preferred.casefold()):
                resolved = preferred
                found_preferred = True
        if found_preferred:
            # Keep registering remaining weights for the same family.
            continue
    return resolved


def load_bundled_fonts(ui_assets_dir: Path | str) -> FontFamilies:
    """Register bundled fonts and return resolved family names.

    Idempotent: repeated calls only re-register when the asset directory
    changes, and Qt tolerates the same font file being registered again.
    """
    font_dir = (Path(ui_assets_dir) / "fonts").resolve()
    key = str(font_dir)
    cached = _LOADED_FAMILIES.get(key)
    if cached is not None:
        return cached
    body = _register_family(BODY_FONT_FILES, BODY_FONT_FAMILY, font_dir, BODY_FONT_FAMILY)
    heading = _register_family(HEADING_FONT_FILES, HEADING_FONT_FAMILY, font_dir, HEADING_FONT_FAMILY)
    families = FontFamilies(body=body, heading=heading)
    _LOADED_FAMILIES[key] = families
    return families


def base_application_font(families: FontFamilies | None = None, point_size: int = FONT_SIZE_BODY) -> QFont:
    family = families.body if families is not None else BODY_FONT_FAMILY
    font = QFont(family, point_size)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return font


def heading_font(
    families: FontFamilies | None = None,
    point_size: int = FONT_SIZE_SECTION,
    weight: QFont.Weight = QFont.Weight.DemiBold,
) -> QFont:
    family = families.heading if families is not None else HEADING_FONT_FAMILY
    font = QFont(family, point_size)
    font.setWeight(weight)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return font


def apply_application_typography(app, ui_assets_dir: Path | str) -> FontFamilies:
    """Load bundled fonts and set the application-wide primary font."""
    families = load_bundled_fonts(ui_assets_dir)
    if app is not None:
        app.setFont(base_application_font(families))
    return families
