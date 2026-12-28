"""Catalogue of third-party dependencies used by Zapret-Zen.

This data powers the About tab in Advanced Mode. Versions and licenses were
verified against ``pyproject.toml``, installed package metadata
(``importlib.metadata``), ``core-rs/Cargo.lock`` / ``cargo metadata`` and the
upstream LICENSE files. Entries whose licensing could not be verified are
marked explicitly; their license information is not invented.
"""

from __future__ import annotations

import importlib.metadata
from dataclasses import dataclass

from zapret_zen import __version__

APP_NAME = "Zapret-Zen"
APP_DESCRIPTION_RU = (
    "Настольный менеджер стратегий обхода DPI (zapret2 / nfqws2) для Windows и Linux: "
    "дашборд, каталог сервисов, менеджер модов и расширенные настройки."
)
APP_DESCRIPTION_EN = (
    "Desktop manager for zapret2 / nfqws2 DPI-bypass strategies on Windows and Linux: "
    "dashboard, services catalogue, Mods Manager and advanced settings."
)
PROJECT_URL = "https://github.com/peshk0v/Zapret-Zen"
PROJECT_LINKS: tuple[tuple[str, str, str], ...] = (
    ("Репозиторий GitHub", "GitHub repository", "https://github.com/peshk0v/Zapret-Zen"),
    ("Сообщения об ошибках", "Issue tracker", "https://github.com/peshk0v/Zapret-Zen/issues"),
    ("Релизы", "Releases", "https://github.com/peshk0v/Zapret-Zen/releases"),
    ("Документация проекта", "Project documentation", "https://github.com/peshk0v/Zapret-Zen#readme"),
)

SOLAR_ICONS_NAME = "Solar Icons"
SOLAR_ICONS_URL = "https://icons.d2studio.dev/"
SOLAR_LICENSE_NAME = "Creative Commons Attribution 4.0 International (CC BY 4.0)"
SOLAR_LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
SOLAR_AUTHOR = "480 Design (Damir Tuarshe)"
SOLAR_ATTRIBUTION_RU = (
    "Иконки интерфейса: Solar Icons (стиль Bold Duotone) © 480 Design, "
    "https://icons.d2studio.dev/, лицензия CC BY 4.0 — "
    "https://creativecommons.org/licenses/by/4.0/. "
    "Изменения: цвета иконок адаптированы под тему приложения; "
    "форма и стиль Bold Duotone сохранены."
)
SOLAR_ATTRIBUTION_EN = (
    "Interface icons: Solar Icons (Bold Duotone style) © 480 Design, "
    "https://icons.d2studio.dev/, licensed under CC BY 4.0 — "
    "https://creativecommons.org/licenses/by/4.0/. "
    "Changes: icon colours were adapted to the application theme; "
    "the Bold Duotone shapes were preserved."
)


@dataclass(frozen=True, slots=True)
class DependencyInfo:
    name: str
    version: str
    license: str
    authors: str
    url: str
    note_ru: str = ""
    note_en: str = ""
    dist_name: str = ""

    def version_text(self) -> str:
        """Return the installed version for Python packages, fallback to catalog."""
        if self.dist_name:
            try:
                return importlib.metadata.version(self.dist_name)
            except Exception:
                pass
        return self.version

    def note(self, language: str) -> str:
        if language == "ru":
            return self.note_ru or self.note_en
        return self.note_en or self.note_ru


PYTHON_DEPENDENCIES: tuple[DependencyInfo, ...] = (
    DependencyInfo(
        "PySide6", "6.12.1", "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
        "Qt for Python Team (The Qt Company)", "https://pyside.org/",
        "Используется по LGPL-3.0: динамическая линковка, текст лицензии включён в поставку.",
        "Used under LGPL-3.0: dynamically linked; the license text is included in the distribution.",
        "PySide6",
    ),
    DependencyInfo(
        "shiboken6", "6.12.1", "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
        "Qt for Python Team (The Qt Company)",
        "https://code.qt.io/cgit/pyside/pyside-setup.git/",
        "Генератор привязок Qt для Python (транзитивная зависимость PySide6).",
        "Qt bindings generator for Python (transitive dependency of PySide6).",
        "shiboken6",
    ),
    DependencyInfo(
        "PySide6-Essentials", "6.12.1", "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
        "Qt for Python Team (The Qt Company)", "https://pyside.org/",
        "Базовые модули Qt: QtCore, QtGui, QtWidgets, QtNetwork, QtSvg.",
        "Core Qt modules: QtCore, QtGui, QtWidgets, QtNetwork, QtSvg.",
        "PySide6-Essentials",
    ),
    DependencyInfo(
        "PySide6-Addons", "6.12.1", "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
        "Qt for Python Team (The Qt Company)", "https://pyside.org/",
        "Дополнительные модули Qt (транзитивная зависимость PySide6).",
        "Additional Qt modules (transitive dependency of PySide6).",
        "PySide6-Addons",
    ),
    DependencyInfo(
        "PySide6-WebEngine", "6.12.1.140", "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
        "Qt for Python Team (The Qt Company)", "https://pyside.org/",
        "Транзитивный компонент установочного пакета PySide6; в интерфейсе не используется.",
        "Transitive component of the PySide6 wheel; not used by the interface.",
        "PySide6-WebEngine",
    ),
    DependencyInfo(
        "PySide6-Pdf", "6.12.1.140", "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
        "Qt for Python Team (The Qt Company)", "https://pyside.org/",
        "Транзитивный компонент установочного пакета PySide6; в интерфейсе не используется.",
        "Transitive component of the PySide6 wheel; not used by the interface.",
        "PySide6-Pdf",
    ),
    DependencyInfo(
        "certifi", "2026.11.20", "MPL-2.0",
        "Kenneth Reitz и участники проекта", "https://github.com/certifi/python-certifi",
        "Набор корневых сертификатов Mozilla (cacert.pem) для HTTPS-запросов.",
        "Mozilla root certificate bundle (cacert.pem) used for HTTPS requests.",
        "certifi",
    ),
    DependencyInfo(
        "pypresence", "4.6.2", "MIT",
        "qwertyquerty", "https://github.com/qwertyquerty/pypresence",
        "Клиент Discord Rich Presence.",
        "Discord Rich Presence client.",
        "pypresence",
    ),
)

RUST_DEPENDENCIES: tuple[DependencyInfo, ...] = (
    DependencyInfo('adler2', '2.0.1', '0BSD OR MIT OR Apache-2.0', 'Jonas Schievink <jonasschievink@gmail.com>; oyvindln <oyvindln@users.noreply.github.com>', 'https://github.com/oyvindln/adler2'),
    DependencyInfo('bitflags', '2.13.2', 'MIT OR Apache-2.0', 'The Rust Project Developers', 'https://github.com/bitflags/bitflags'),
    DependencyInfo('block-buffer', '0.10.4', 'MIT OR Apache-2.0', 'RustCrypto Developers', 'https://github.com/RustCrypto/utils'),
    DependencyInfo('cfg-if', '1.0.5', 'MIT OR Apache-2.0', 'Alex Crichton <alex@alexcrichton.com>', 'https://github.com/rust-lang/cfg-if'),
    DependencyInfo('cpufeatures', '0.2.17', 'MIT OR Apache-2.0', 'RustCrypto Developers', 'https://github.com/RustCrypto/utils'),
    DependencyInfo('crc32fast', '1.5.6', 'MIT OR Apache-2.0', 'Sam Rijs <srijs@airpost.net>; Alex Crichton <alex@alexcrichton.com>', 'https://github.com/srijs/rust-crc32fast'),
    DependencyInfo('crypto-common', '0.1.7', 'MIT OR Apache-2.0', 'RustCrypto Developers', 'https://github.com/RustCrypto/traits'),
    DependencyInfo('digest', '0.10.7', 'MIT OR Apache-2.0', 'RustCrypto Developers', 'https://github.com/RustCrypto/traits'),
    DependencyInfo('displaydoc', '0.2.6', 'MIT OR Apache-2.0', 'Jane Lusby <jlusby@yaah.dev>', 'https://github.com/yaahc/displaydoc'),
    DependencyInfo('equivalent', '1.0.3', 'Apache-2.0 OR MIT', '', 'https://github.com/indexmap-rs/equivalent'),
    DependencyInfo('errno', '0.3.15', 'MIT OR Apache-2.0', 'Chris Wong <lambda.fairy@gmail.com>; Dan Gohman <dev@sunfishcode.online>', 'https://github.com/lambda-fairy/rust-errno'),
    DependencyInfo('filetime', '0.2.30', 'MIT/Apache-2.0', 'Alex Crichton <alex@alexcrichton.com>', 'https://github.com/alexcrichton/filetime'),
    DependencyInfo('flate2', '1.1.11', 'MIT OR Apache-2.0', 'Alex Crichton <alex@alexcrichton.com>; Josh Triplett <josh@joshtriplett.org>', 'https://github.com/rust-lang/flate2-rs'),
    DependencyInfo('foldhash', '0.2.0', 'Zlib', 'Orson Peters <orsonpeters@gmail.com>', 'https://github.com/orlp/foldhash'),
    DependencyInfo('generic-array', '0.14.7', 'MIT', 'Bartłomiej Kamiński <fizyk20@gmail.com>; Aaron Trent <novacrazy@gmail.com>', 'https://github.com/fizyk20/generic-array.git'),
    DependencyInfo('hashbrown', '0.17.2', 'MIT OR Apache-2.0', '', 'https://github.com/rust-lang/hashbrown'),
    DependencyInfo('heck', '0.5.0', 'MIT OR Apache-2.0', '', 'https://github.com/withoutboats/heck'),
    DependencyInfo('icu_collections', '2.2.0', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('icu_locale_core', '2.2.0', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('icu_normalizer', '2.2.0', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('icu_normalizer_data', '2.2.0', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('icu_properties', '2.2.0', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('icu_properties_data', '2.2.0', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('icu_provider', '2.2.0', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('idna', '1.1.0', 'MIT OR Apache-2.0', 'The rust-url developers', 'https://github.com/servo/rust-url/'),
    DependencyInfo('idna_adapter', '1.2.2', 'Apache-2.0 OR MIT', 'The rust-url developers', 'https://github.com/hsivonen/idna_adapter'),
    DependencyInfo('indexmap', '2.14.2', 'Apache-2.0 OR MIT', '', 'https://github.com/indexmap-rs/indexmap'),
    DependencyInfo('itoa', '1.0.19', 'MIT OR Apache-2.0', 'David Tolnay <dtolnay@gmail.com>', 'https://github.com/dtolnay/itoa'),
    DependencyInfo('libc', '0.2.191', 'MIT OR Apache-2.0', '', 'https://github.com/rust-lang/libc'),
    DependencyInfo('linux-raw-sys', '0.12.1', 'Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT', 'Dan Gohman <dev@sunfishcode.online>', 'https://github.com/sunfishcode/linux-raw-sys'),
    DependencyInfo('litemap', '0.8.2', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('memchr', '2.8.3', 'Unlicense OR MIT', 'Andrew Gallant <jamslam@gmail.com>; bluss', 'https://github.com/BurntSushi/memchr'),
    DependencyInfo('miniz_oxide', '0.9.1', 'MIT OR Zlib OR Apache-2.0', 'Frommi <daniil.liferenko@gmail.com>; oyvindln <oyvindln@users.noreply.github.com>; Rich Geldreich richgel99@gmail.com', 'https://github.com/Frommi/miniz_oxide/tree/master/miniz_oxide'),
    DependencyInfo('once_cell', '1.21.4', 'MIT OR Apache-2.0', 'Aleksey Kladov <aleksey.kladov@gmail.com>', 'https://github.com/matklad/once_cell'),
    DependencyInfo('portable-atomic', '1.15.0', 'Apache-2.0 OR MIT', '', 'https://github.com/taiki-e/portable-atomic'),
    DependencyInfo('potential_utf', '0.1.5', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('proc-macro2', '1.0.107', 'MIT OR Apache-2.0', 'David Tolnay <dtolnay@gmail.com>; Alex Crichton <alex@alexcrichton.com>', 'https://github.com/dtolnay/proc-macro2'),
    DependencyInfo('pyo3', '0.30.1', 'MIT OR Apache-2.0', 'PyO3 Project and Contributors <https://github.com/PyO3>', 'https://github.com/pyo3/pyo3'),
    DependencyInfo('pyo3-build-config', '0.30.1', 'MIT OR Apache-2.0', 'PyO3 Project and Contributors <https://github.com/PyO3>', 'https://github.com/pyo3/pyo3'),
    DependencyInfo('pyo3-ffi', '0.30.1', 'MIT OR Apache-2.0', 'PyO3 Project and Contributors <https://github.com/PyO3>', 'https://github.com/pyo3/pyo3'),
    DependencyInfo('pyo3-macros', '0.30.1', 'MIT OR Apache-2.0', 'PyO3 Project and Contributors <https://github.com/PyO3>', 'https://github.com/pyo3/pyo3'),
    DependencyInfo('pyo3-macros-backend', '0.30.1', 'MIT OR Apache-2.0', 'PyO3 Project and Contributors <https://github.com/PyO3>', 'https://github.com/pyo3/pyo3'),
    DependencyInfo('quote', '1.0.47', 'MIT OR Apache-2.0', 'David Tolnay <dtolnay@gmail.com>', 'https://github.com/dtolnay/quote'),
    DependencyInfo('rustix', '1.1.6', 'Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT', 'Dan Gohman <dev@sunfishcode.online>; Jakub Konka <kubkon@jakubkonka.com>', 'https://github.com/bytecodealliance/rustix'),
    DependencyInfo('serde', '1.0.229', 'MIT OR Apache-2.0', 'Erick Tryzelaar <erick.tryzelaar@gmail.com>; David Tolnay <dtolnay@gmail.com>', 'https://github.com/serde-rs/serde'),
    DependencyInfo('serde_core', '1.0.229', 'MIT OR Apache-2.0', 'Erick Tryzelaar <erick.tryzelaar@gmail.com>; David Tolnay <dtolnay@gmail.com>', 'https://github.com/serde-rs/serde'),
    DependencyInfo('serde_derive', '1.0.229', 'MIT OR Apache-2.0', 'Erick Tryzelaar <erick.tryzelaar@gmail.com>; David Tolnay <dtolnay@gmail.com>', 'https://github.com/serde-rs/serde'),
    DependencyInfo('serde_json', '1.0.154', 'MIT OR Apache-2.0', '', 'https://github.com/serde-rs/json'),
    DependencyInfo('sha2', '0.10.9', 'MIT OR Apache-2.0', 'RustCrypto Developers', 'https://github.com/RustCrypto/hashes'),
    DependencyInfo('simd-adler32', '0.3.10', 'MIT', 'Marvin Countryman <me@maar.vin>', 'https://github.com/mcountryman/simd-adler32'),
    DependencyInfo('smallvec', '1.15.1', 'MIT OR Apache-2.0', 'The Servo Project Developers', 'https://github.com/servo/rust-smallvec'),
    DependencyInfo('stable_deref_trait', '1.2.1', 'MIT OR Apache-2.0', 'Robert Grosse <n210241048576@gmail.com>', 'https://github.com/storyyeller/stable_deref_trait'),
    DependencyInfo('syn', '2.0.117', 'MIT OR Apache-2.0', 'David Tolnay <dtolnay@gmail.com>', 'https://github.com/dtolnay/syn'),
    DependencyInfo('syn', '3.0.10', 'MIT OR Apache-2.0', 'David Tolnay <dtolnay@gmail.com>', 'https://github.com/dtolnay/syn'),
    DependencyInfo('synstructure', '0.13.2', 'MIT', 'Nika Layzell <nika@thelayzells.com>', 'https://github.com/mystor/synstructure'),
    DependencyInfo('tar', '0.4.46', 'MIT OR Apache-2.0', 'Alex Crichton <alex@alexcrichton.com>', 'https://github.com/composefs/tar-rs'),
    DependencyInfo('target-lexicon', '0.13.6', 'Apache-2.0 WITH LLVM-exception', 'Dan Gohman <sunfish@mozilla.com>', 'https://github.com/bytecodealliance/target-lexicon'),
    DependencyInfo('thiserror', '2.0.21', 'MIT OR Apache-2.0', 'David Tolnay <dtolnay@gmail.com>', 'https://github.com/dtolnay/thiserror'),
    DependencyInfo('thiserror-impl', '2.0.21', 'MIT OR Apache-2.0', 'David Tolnay <dtolnay@gmail.com>', 'https://github.com/dtolnay/thiserror'),
    DependencyInfo('tinystr', '0.8.3', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('typenum', '1.20.1', 'MIT OR Apache-2.0', '', 'https://github.com/paholg/typenum'),
    DependencyInfo('unicode-ident', '1.0.27', '(MIT OR Apache-2.0) AND Unicode-3.0', 'David Tolnay <dtolnay@gmail.com>', 'https://github.com/dtolnay/unicode-ident'),
    DependencyInfo('utf8_iter', '1.0.4', 'Apache-2.0 OR MIT', 'Henri Sivonen <hsivonen@hsivonen.fi>', 'https://github.com/hsivonen/utf8_iter'),
    DependencyInfo('version_check', '0.9.5', 'MIT/Apache-2.0', 'Sergio Benitez <sb@sergio.bz>', 'https://github.com/SergioBenitez/version_check'),
    DependencyInfo('windows-link', '0.2.1', 'MIT OR Apache-2.0', '', 'https://github.com/microsoft/windows-rs'),
    DependencyInfo('windows-sys', '0.61.2', 'MIT OR Apache-2.0', '', 'https://github.com/microsoft/windows-rs'),
    DependencyInfo('writeable', '0.6.3', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('xattr', '1.7.0', 'MIT OR Apache-2.0', 'Steven Allen <steven@stebalien.com>', 'https://github.com/Stebalien/xattr'),
    DependencyInfo('yoke', '0.8.2', 'Unicode-3.0', 'Manish Goregaokar <manishsmail@gmail.com>', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('yoke-derive', '0.8.2', 'Unicode-3.0', 'Manish Goregaokar <manishsmail@gmail.com>', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('zerofrom', '0.1.8', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('zerofrom-derive', '0.1.7', 'Unicode-3.0', 'Manish Goregaokar <manishsmail@gmail.com>', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('zerotrie', '0.2.4', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('zerovec', '0.11.6', 'Unicode-3.0', 'The ICU4X Project Developers', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('zerovec-derive', '0.11.3', 'Unicode-3.0', 'Manish Goregaokar <manishsmail@gmail.com>', 'https://github.com/unicode-org/icu4x'),
    DependencyInfo('zlib-rs', '0.6.9', 'Zlib', '', 'https://github.com/trifectatechfoundation/zlib-rs'),
    DependencyInfo('zmij', '1.0.23', 'MIT', 'David Tolnay <dtolnay@gmail.com>', 'https://github.com/dtolnay/zmij'),
)

BUNDLED_COMPONENTS: tuple[DependencyInfo, ...] = (
    DependencyInfo(
        "zapret2 (winws2 / nfqws2, Lua)", "1.0.8-103-g63c6fe1-native (Windows); сборка upstream (Linux)",
        "Файл лицензии в upstream отсутствует (условия не указаны)",
        "bol-van", "https://github.com/bol-van/zapret2",
        "Не распространяется по MIT; условия использования необходимо запрашивать у автора upstream.",
        "Not distributed as MIT; terms must be requested from the upstream author.",
    ),
    DependencyInfo(
        "Flowseal/zapret-discord-youtube", "пакет стратегий",
        "MIT (текст лицензии пака)", "bol-van; Flowseal (© 2016–2026)",
        "https://github.com/Flowseal/zapret-discord-youtube",
        "Тексты лицензии: runtime/zapret-discord-youtube/LICENSE.txt и strategies/zapret/LICENSE.txt.",
        "License texts: runtime/zapret-discord-youtube/LICENSE.txt and strategies/zapret/LICENSE.txt.",
    ),
    DependencyInfo(
        "RixyPow/netzapret", "1.8.0 (пресеты); 1.11.3 (каталог, commit 9c7944e)",
        "MIT", "RixyPow (© 2026)", "https://github.com/RixyPow/netzapret",
        "Пресеты стратегий и производный каталог сервисов; часть списков — из Zapret GUI и v2fly/domain-list-community (MIT).",
        "Strategy presets and derived service catalogue; some lists come from Zapret GUI and v2fly/domain-list-community (MIT).",
    ),
    DependencyInfo(
        "WinDivert (WinDivert.dll / WinDivert64.sys)", "версия в поставке не указана",
        "LGPL-3.0 или GPL-2.0 (на выбор пользователя)", "basil00",
        "https://github.com/basil00/WinDivert",
        "Бинарные файлы поставляются без изменений; текст LGPL-3.0 включён в поставку.",
        "Binaries are shipped unmodified; the LGPL-3.0 text is included in the distribution.",
    ),
    DependencyInfo(
        "Cygwin (cygwin1.dll)", "3.4.10", "GPL-3.0 + Cygwin special exception",
        "Cygwin Authors, Red Hat (© 1996–2023)", "https://cygwin.com/",
        "Текст GPL-3.0 включён в поставку; по запросу предоставляются исходники Cygwin.",
        "The GPL-3.0 text is included; Cygwin sources are available on request.",
    ),
    DependencyInfo(
        "tg-ws-proxy / tg-ws-proxy-rs", "версия в поставке не указана", "MIT",
        "Flowseal; Rust-порт — valnesfjord", "https://github.com/valnesfjord/tg-ws-proxy-rs",
        "Локальный прокси Telegram через WebSocket (upstream: https://github.com/Flowseal/tg-ws-proxy).",
        "Local Telegram WebSocket proxy (upstream: https://github.com/Flowseal/tg-ws-proxy).",
    ),
)

FONTS: tuple[DependencyInfo, ...] = (
    DependencyInfo(
        "JetBrains Mono", "1.0.3", "Apache-2.0 (указана в метаданных файла)",
        "© 2000–2020 JetBrains s.r.o.", "https://github.com/JetBrains/JetBrainsMono",
        "Основной шрифт интерфейса. Актуальный upstream переведён на OFL-1.1; в поставляемых файлах v1.0.3 указана Apache-2.0.",
        "Primary interface font. Current upstream uses OFL-1.1; the bundled v1.0.3 files embed Apache-2.0.",
    ),
    DependencyInfo(
        "Space Grotesk", "2.000", "OFL-1.1",
        "© 2020 The Space Grotesk Project Authors", "https://github.com/floriankarsten/space-grotesk",
        "Шрифт заголовков. Текст OFL-1.1 включён в поставку.",
        "Heading font. The OFL-1.1 text is included in the distribution.",
    ),
    DependencyInfo(
        "JetBrains Sans", "1.308", "не подтверждена: в метаданных файла лицензия не указана",
        "© 2020 JetBrains", "",
        "Файл включён в комплект ресурсов, но загрузчиком интерфейса не используется; лицензию необходимо подтвердить до релиза.",
        "Bundled asset that is not loaded by the interface; its license must be confirmed before release.",
    ),
    DependencyInfo(
        "DRUZHOK (Headers.otf)", "1.000",
        "не подтверждена: публичные источники расходятся (CC BY 4.0 / free for commercial use)",
        "Vlada Oleynik (по публичным источникам)",
        "https://www.behance.net/gallery/160683147/DRUZHOK-(FREE-FONT)",
        "Файл не подключается в typography.py; лицензию необходимо подтвердить или удалить файл до релиза.",
        "The file is not loaded by typography.py; its license must be confirmed or the file removed before release.",
    ),
)

ICON_ASSETS: tuple[DependencyInfo, ...] = (
    DependencyInfo(
        "Solar Icons (Bold Duotone)", "коллекция @iconify-json/solar 1.2.18",
        "CC BY 4.0", "480 Design (Damir Tuarshe)", "https://icons.d2studio.dev/",
        "Иконки интерфейса приложения; цвета адаптированы под тему, форма Bold Duotone сохранена.",
        "Interface icons of the application; colours adapted to the theme, Bold Duotone shapes preserved.",
    ),
    DependencyInfo(
        "GitHub Invertocat logo", "—", "Товарный знак GitHub, Inc.", "GitHub, Inc.",
        "https://github.com/logos",
        "Логотип используется как ссылка на репозиторий проекта.",
        "Logo used as a link to the project repository.",
    ),
    DependencyInfo(
        "Service brand icons", "—", "Товарные знаки соответствующих правообладателей", "—", "",
        "Иконки сервисов в ui_assets/service_icons обозначают соответствующие сервисы; права принадлежат их владельцам.",
        "Service icons in ui_assets/service_icons identify the corresponding services; rights belong to their owners.",
    ),
)

LICENSE_TEXTS: tuple[tuple[str, str, str, str], ...] = (
    ("MIT", "Лицензия MIT", "MIT License", "MIT.txt"),
    ("Apache-2.0", "Apache License 2.0", "Apache License 2.0", "Apache-2.0.txt"),
    ("LGPL-3.0", "GNU LGPL v3.0", "GNU LGPL v3.0", "LGPL-3.0.txt"),
    ("GPL-3.0", "GNU GPL v3.0", "GNU GPL v3.0", "GPL-3.0.txt"),
    ("MPL-2.0", "Mozilla Public License 2.0", "Mozilla Public License 2.0", "MPL-2.0.txt"),
    ("CC-BY-4.0", "Creative Commons Attribution 4.0 (CC BY 4.0)",
     "Creative Commons Attribution 4.0 (CC BY 4.0)", "CC-BY-4.0.txt"),
    ("OFL-1.1", "SIL Open Font License 1.1", "SIL Open Font License 1.1", "OFL-1.1.txt"),
    ("Unicode-3.0", "Unicode License v3", "Unicode License v3", "Unicode-3.0.txt"),
    ("Zlib", "zlib License", "zlib License", "Zlib.txt"),
    ("0BSD", "BSD Zero Clause License (0BSD)", "BSD Zero Clause License (0BSD)", "0BSD.txt"),
    ("Unlicense", "The Unlicense", "The Unlicense", "Unlicense.txt"),
)

RUST_LICENSE_HINT_RU = (
    "Крейты Rust распространяются преимущественно по двойной лицензии MIT OR Apache-2.0 "
    "(встречаются также Unicode-3.0, Zlib, 0BSD, Unlicense и Apache-2.0 WITH LLVM-exception). "
    "Полные тексты доступны в разделе «Тексты лицензий»."
)
RUST_LICENSE_HINT_EN = (
    "Rust crates are mostly dual-licensed MIT OR Apache-2.0 "
    "(Unicode-3.0, Zlib, 0BSD, Unlicense and Apache-2.0 WITH LLVM-exception also occur). "
    "Full license texts are available in the “License texts” section."
)
