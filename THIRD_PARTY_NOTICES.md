# Сторонние компоненты и лицензии

Этот файл перечисляет сторонние компоненты, которые входят в поставку Zapret Zen
(и в репозиторий, и в собранный продукт), их лицензии и обязательства, которые мы
выполняем. Полные тексты лицензий лежат в каталоге [`third-party-licenses/`](third-party-licenses/), а
объяснение, какой файл к какому компоненту относится, — в
[`third-party-licenses/NOTICE.md`](third-party-licenses/NOTICE.md).

> [!IMPORTANT]
> `zapret2` **не поставляется с файлом лицензии** в upstream-репозитории. Поэтому
> мы **не называем его MIT** и не приписываем ему условия, которых у него нет:
> авторам отдаётся атрибуция, а условия использования должны быть запрошены у
> upstream. Подробности — в строке «zapret2» ниже.

## Сводная таблица

| Компонент | Что поставляем | Лицензия | Обязательства |
| --- | --- | --- | --- |
| **Zapret Zen** | `src/`, `core-rs/` — исходники приложения | MIT | Сохранить [`LICENSE`](LICENSE) (текст — [`third-party-licenses/MIT.txt`](third-party-licenses/MIT.txt)) |
| **zapret2** (`winws2.exe`, `nfqws2`, Lua) | Исполняемое ядро для Windows/Linux + Lua-скрипты | Файла лицензии в upstream нет | Не называть MIT; атрибуция автору (`bol-van`), условия — запрашивать у upstream |
| **Flowseal/zapret-discord-youtube** | Пак стратегий: `runtime/zapret-discord-youtube/` (`.bat`, `lists/`, `lua/`, `utils/`) | MIT (текст пака) | Сохранить `LICENSE.txt` пака; пометить происхождение бинарников |
| **RixyPow/netzapret** | Lua-модуль малого окна приёма `nz-video.lua` (Linux-пак) | MIT | Уведомление об авторстве в этом файле; текст MIT |
| **WinDivert** (`WinDivert.dll`, `WinDivert64.sys`) | Драйвер перехвата трафика (Windows) | LGPLv3 **или** GPLv2 (на выбор) | Текст лицензии, ссылка на исходники, без изменений |
| **Cygwin** (`cygwin1.dll` 3.4.10) | Совместимостный слой POSIX (Windows-runtime) | GPLv3 + исключение (Cygwin special exception) | Текст лицензии и предложение исходников |
| **tg-ws-proxy-rs** | Прокси для Telegram через WebSocket (`tg-ws-proxy`) | MIT | Уведомление об авторстве в этом файле и в разделе About |
| **PySide6 / Qt** | GUI-библиотека (PySide6 6.12.1, shiboken6, Essentials, Addons, WebEngine, Pdf) | LGPL-3.0 (или GPL-2.0/GPL-3.0 на выбор) | Динамическая линковка, текст лицензии, замена библиотеки пользователем |
| **certifi** 2026.11.20 | Набор корневых сертификатов Mozilla | MPL-2.0 | Текст MPL-2.0 ([`MPL-2.0.txt`](third-party-licenses/MPL-2.0.txt)) |
| **pypresence** 4.6.2 | Клиент Discord Rich Presence | MIT | Уведомление об авторстве в этом файле и в About |
| **Крейты Rust** (77 шт.) | Ядро `core-rs/` и Python-расширение (см. `core-rs/Cargo.lock`) | MIT OR Apache-2.0 и др. | Тексты MIT/Apache-2.0/Unicode-3.0/Zlib/0BSD/Unlicense; каталог в About |
| **Solar Icons** (Bold Duotone) | Иконки интерфейса | CC BY 4.0 | Атрибуция 480 Design, ссылка на лицензию, отметка об изменениях ([`CC-BY-4.0.txt`](third-party-licenses/CC-BY-4.0.txt)) |
| **Шрифты** | JetBrains Mono 1.0.3, Space Grotesk 2.000, JetBrains Sans 1.308, DRUZHOK | Apache-2.0 / OFL-1.1; два шрифта — не подтверждено | Тексты Apache-2.0 и OFL-1.1; неподтверждённые шрифты помечены ниже |

## Подробности по компонентам

### Zapret Zen — MIT

- **Что поставляем:** весь исходный код приложения — каталоги `src/` и `core-rs/`.
- **Лицензия:** MIT. Полный текст — [`third-party-licenses/MIT.txt`](third-party-licenses/MIT.txt)
  (совпадает с корневым [`LICENSE`](LICENSE)).
- **Обязательство:** сохраняем уведомление об авторских правах и разрешение
  (MIT требует включать их во все копии и существенные части ПО).
- **Происхождение:** модификация проекта Zapret Hub (goshkow / klondike0x).

### zapret2 (`winws2` / `nfqws2`, Lua) — лицензия не указана в upstream

- **Что поставляем:** движок обхода DPI:
  - Windows: `runtime/zapret-discord-youtube/bin/winws2.exe`;
  - Linux: `nfqws2` (собирается `scripts/build_nfqws2.sh` из исходников upstream в
    `runtime/zapret2-linux/bin/nfqws2`);
  - Lua-скрипты движка в `runtime/zapret-discord-youtube/lua/`.
- **Лицензия:** **в upstream-репозитории нет файла лицензии** (страница `/license` →
  404). Мы **не называем zapret2 MIT** и не распространяем на него условия других
  компонентов.
- **Атрибуция:** автор — `bol-van`, проект доступен по адресу
  <https://github.com/bol-van/zapret2> (сборки движка — в `zapret-win-bundle`:
  <https://github.com/bol-van/zapret-win-bundle>).
- **Условия:** должны быть запрошены у upstream-автора напрямую. До получения
  явного разрешения от автора мы не перераспределяем zapret2 как самостоятельный
  продукт.
- **Происхождение Windows-движка:** `runtime/zapret-discord-youtube/bin/winws2.exe`
  — нативная сборка форка [zapret2-fork](https://git.zapret.moe/zapretdiscordyoutube/zapret2-fork)
  (loop-uh), выпуск `v1.0.8-103-g63c6fe1-native`, SHA-256
  `0f57497472324332240c5b5c42514a022ca897b50057a2bf4adf69af6c152a3e`:
  исходники bol-van/zapret2 и своя Windows-прослойка без Cygwin.
- **Замечание о MIT-тексте пака:** MIT-лицензия пака Flowseal
  (`zapret-discord-youtube`) покрывает обвязку пака, но не переопределяет права на
  сам двоичный файл `winws2.exe`/исходники zapret2.

### RixyPow/netzapret — MIT

- **Что поставляем:** `strategies/netzapret/` — все пресеты NetZapret v1.8.0,
  переведённые в формат `.bat` (`Universal V8`–`V14`, `Default v1`–`v5`,
  `shadow probes`, `white sni`, `ALL TCP & UDP`), вместе с используемыми ими
  Lua-модулями (`lua/`), payload-блобами (`bin/`), списками доменов/IP
  (`lists/`) и частями WinDivert-фильтров (`windivert.filter/`).
  `nz_first2` также используется стратегией `strategies/zapret2-linux/zapret-zen-youtube.bat`.
- **Лицензия:** MIT, © 2026 RixyPow. Полный текст — [`third-party-licenses/MIT.txt`](third-party-licenses/MIT.txt).
- **Происхождение:** <https://github.com/RixyPow/netzapret> (релиз v1.8.0);
  файлы пресетов, Lua, блобов и списков перенесены без изменения содержимого,
  изменена только форма записи пресетов (обёртка `.bat` и пути `%~dp0`).
  Скрипт импорта — `scripts/import_netzapret_presets.py`.
- **Каталог сервисов:** `core-rs/data/service_catalog_netzapret.json` —
  производный слой каталога сервисов из `RixyPow/netzapret` v1.11.3,
  закреплённый коммит `9c7944e3635b8bfd34fff7aa02bc258d70c25f64` (MIT,
  © 2026 RixyPow). Домены/CIDR нормализованы, для каждой части сохранены
  `provenance` (исходный файл `config/lists/*.txt`, SHA-256, версия, лицензия).
  `russia-blacklist` импортируется только как отдельный отключённый артефакт
  (`separate_lists`, исходник `config/lists/russia-blacklist.txt`) и не входит
  в основную базу сервисов. Скрипт импорта и проверки —
  `scripts/import_netzapret_catalog.py` и `scripts/check_service_catalog.py`.
  Часть списков NetZapret происходит из Zapret GUI (censorliber, MIT) и
  v2fly/domain-list-community (MIT); атрибуция сохраняется вместе с метаданными
  источника в каталоге.
- **Замечание:** `zapret-lib.lua` и `zapret-antidpi.lua` в наборе побайтово
  совпадают с файлами zapret2 v1.0.8 (bol-van). Текст их лицензии —
  [`third-party-licenses/MIT.txt`](third-party-licenses/MIT.txt).

### Flowseal/zapret-discord-youtube — MIT (текст пака)

- **Что поставляем:** `strategies/zapret/` — набор `.bat`-стратегий пака;
  `runtime/zapret-discord-youtube/` — списки доменов/IP (`lists/`), Lua (`lua/`),
  утилиты (`utils/`), а также бинарники в `bin/` (см. ниже про происхождение).
- **Лицензия:** MIT, copyright `2016-2026 bol-van`, `2024-2026 Flowseal`.
  Оригинальный `LICENSE.txt` сохранён рядом с файлами пака:
  `runtime/zapret-discord-youtube/LICENSE.txt` и
  `strategies/zapret/LICENSE.txt`.
- **Происхождение бинарников:** по заявлению самого пака, все исполняемые и
  системные файлы в `bin/` и Lua-скрипты взяты из
  [zapret-win-bundle/zapret-winws](https://github.com/bol-van/zapret-win-bundle) и
  [zapret2 releases](https://github.com/bol-van/zapret2/releases). Файлы
  поставляются **без изменений**, кроме `bin/winws2.exe`: он заменён нативной
  сборкой `zapret2-fork` (см. раздел `zapret2`).
- **Ссылка на upstream:** <https://github.com/Flowseal/zapret-discord-youtube>.

### WinDivert (DLL / SYS) — LGPLv3 или GPLv2

- **Что поставляем:** `WinDivert.dll` и `WinDivert64.sys` из
  `runtime/zapret-discord-youtube/bin/` — **без изменений** (binарные файлы).
- **Лицензия:** на выбор пользователя — **GNU LGPL v3 или GPL v2** (двойное
  лицензирование). Тексты: [`third-party-licenses/LGPL-3.0.txt`](third-party-licenses/LGPL-3.0.txt) и
  [`third-party-licenses/GPL-3.0.txt`](third-party-licenses/GPL-3.0.txt).
- **Обязательства:**
  - текст лицензии включён в поставку;
  - предоставляем ссылку на исходники: <https://github.com/basil00/WinDivert>;
  - файлы не модифицированы; изменения WinDivert мы не вносим.
- **Ссылка на upstream:** <https://github.com/basil00/WinDivert>.

### Cygwin (`cygwin1.dll` 3.4.10) — GPLv3 + исключение

- **Что поставляем:** `runtime/zapret-discord-youtube/bin/cygwin1.dll`,
  версия **3.4.10** (Copyright © Cygwin Authors 1996-2023, by Red Hat).
- **Лицензия:** GNU GPL v3 — текст
  [`third-party-licenses/GPL-3.0.txt`](third-party-licenses/GPL-3.0.txt) — плюс стандартное исключение
  Cygwin (Cygwin special exception), позволяющее циклическим программам,
  использующим DLL, распространяться на своих собственных условиях.
- **Обязательства:** включаем текст GPLv3; по запросу предоставляем исходный код
  Cygwin (или точку, откуда его взять).
- **Ссылка на upstream:** <https://cygwin.com/> (исходники — <https://cygwin.com/git/>).

### tg-ws-proxy-rs — MIT

- **Что поставляем:** бинарник/логика прокси Telegram через WebSocket
  («tg-ws-proxy»), автор Flowseal.
- **Лицензия:** MIT. Уведомление об авторстве приводится здесь и в разделе
  «О проекте» README.
- **Ссылка на upstream:** <https://github.com/Flowseal/tg-ws-proxy> (Rust-реализация —
  <https://github.com/valnesfjord/tg-ws-proxy-rs>).

### PySide6 / Qt — LGPLv3

- **Что поставляем:** библиотеки PySide6/Qt (DLL) в составе GUI-сборки.
- **Лицензия:** GNU LGPL v3 — [`third-party-licenses/LGPL-3.0.txt`](third-party-licenses/LGPL-3.0.txt).
- **Обязательства:**
  - **динамическая линковка** — Qt подключён как разделяемые библиотеки, а не
    статически, поэтому замена библиотек на совместимые пользователем возможна;
  - текст лицензии включён в поставку;
  - пользователь вправе заменить Qt-библиотеки на самостоятельно собранные
    совместимые версии.
- **Ссылка на upstream:** <https://www.qt.io/licensing/>,
  <https://doc.qt.io/qtforpython-6/>.
- **Версии в сборке:** PySide6 6.12.1, shiboken6 6.12.1, PySide6-Essentials 6.12.1,
  PySide6-Addons 6.12.1, PySide6-WebEngine 6.12.1.140, PySide6-Pdf 6.12.1.140.
- **Лицензирование:** метаданные PyPI — `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`;
  приложение использует вариант LGPLv3. Шибокен и модули PySide6 распространяются
  на тех же условиях.

### certifi 2026.11.20 — MPL-2.0

- **Что поставляем:** пакет `certifi` с корневым набором сертификатов Mozilla
  (`cacert.pem`).
- **Лицензия:** Mozilla Public License 2.0 (MPL-2.0). Текст —
  [`third-party-licenses/MPL-2.0.txt`](third-party-licenses/MPL-2.0.txt).
- **Авторы:** Kenneth Reitz и участники проекта `certifi/python-certifi`.
- **Ссылка на upstream:** <https://github.com/certifi/python-certifi>.

### pypresence 4.6.2 — MIT

- **Что поставляем:** Python-пакет `pypresence` для Discord Rich Presence.
- **Лицензия:** MIT, `Copyright (c) 2022 qwertyquerty`. Текст —
  [`third-party-licenses/MIT.txt`](third-party-licenses/MIT.txt).
- **Ссылка на upstream:** <https://github.com/qwertyquerty/pypresence>.

### Крейты Rust (77 сторонних зависимостей) — MIT / Apache-2.0 и др.

- **Что поставляем:** скомпилированные в состав ядра `core-rs/` зависимости из
  `core-rs/Cargo.lock` (а также Python-расширение `zapret-zen-core`, собранное
  через PyO3). Полный список с точными версиями, лицензиями, авторами и
  ссылками отображается в разделе Advanced Mode → «О программе».
- **Лицензии:** преимущественно `MIT OR Apache-2.0`; встречаются `Unicode-3.0`
  (крейты ICU4X), `Zlib` (foldhash, zlib-rs), `0BSD` (adler2), `Unlicense OR MIT`
  (memchr), `Apache-2.0 WITH LLVM-exception` (target-lexicon, linux-raw-sys,
  rustix).
- **Тексты лицензий:** [`MIT.txt`](third-party-licenses/MIT.txt),
  [`Apache-2.0.txt`](third-party-licenses/Apache-2.0.txt),
  [`Unicode-3.0.txt`](third-party-licenses/Unicode-3.0.txt),
  [`Zlib.txt`](third-party-licenses/Zlib.txt),
  [`0BSD.txt`](third-party-licenses/0BSD.txt),
  [`Unlicense.txt`](third-party-licenses/Unlicense.txt).
- **Собственные крейты проекта** (zen-core, zen-api, zen-platform,
  zen-supervisor, zen-core-cli, zen-privileged, zapret-zen-core-py) входят в
  исходный код Zapret Zen и лицензированы MIT.
- **Примечание:** для каждого крейта указана лицензия из его `Cargo.toml`,
  проверенная через `cargo metadata`.

### Шрифты

- **JetBrains Mono 1.0.3** (`JetBrainsMono-*.ttf`) — Apache-2.0 (указана в
  метаданных файлов: `© 2000-2020 JetBrains s.r.o.`). Текст —
  [`third-party-licenses/Apache-2.0.txt`](third-party-licenses/Apache-2.0.txt).
  Актуальный upstream <https://github.com/JetBrains/JetBrainsMono> использует
  OFL-1.1, но в поставляемых файлах версии 1.0.3 встроена Apache-2.0.
- **Space Grotesk 2.000** (`SpaceGrotesk[wght].ttf`) — SIL Open Font License
  1.1, `Copyright 2020 The Space Grotesk Project Authors`
  (<https://github.com/floriankarsten/space-grotesk>). Текст —
  [`third-party-licenses/OFL-1.1.txt`](third-party-licenses/OFL-1.1.txt).
- **JetBrains Sans 1.308** (`JetBrainsSans[wght]-VF.ttf`) — лицензия не
  подтверждена: в метаданных файла лицензия не указана, официальный репозиторий
  не найден. Шрифт не загружается интерфейсом (`typography.py` использует
  только JetBrains Mono и Space Grotesk); до релиза необходимо подтвердить
  лицензию или исключить файл.
- **DRUZHOK 1.000** (`Headers.otf`) — лицензия не подтверждена: метаданные
  шрифта не содержат лицензии, публичные источники расходятся (CC BY 4.0 /
  free for commercial use). Файл не загружается интерфейсом; до релиза
  необходимо подтвердить лицензию или исключить файл.

### Solar Icons — CC BY 4.0

- **Что поставляем:** SVG-иконки интерфейса в стиле **Solar Bold Duotone**
  (`ui_assets/icons/`, а также копия в `src/zapret_zen/assets/icons/`).
- **Автор и правообладатель:** 480 Design (автор — Damir Tuarshe),
  <https://icons.d2studio.dev/>.
- **Лицензия:** Creative Commons Attribution 4.0 International (CC BY 4.0),
  <https://creativecommons.org/licenses/by/4.0/>. Текст —
  [`third-party-licenses/CC-BY-4.0.txt`](third-party-licenses/CC-BY-4.0.txt).
- **Обязательная атрибуция:** «Solar Icons (Bold Duotone) © 480 Design,
  https://icons.d2studio.dev/, лицензия CC BY 4.0». Указана централизованно в
  Advanced Mode → «О программе» (раздел «Благодарности и атрибуция»).
- **Изменения:** цвета иконок адаптированы под тему приложения (`currentColor`
  и палитра темы); форма и стиль Bold Duotone сохранены. Факт изменений
  указан в атрибуции согласно CC BY 4.0.
- **Исключения:** иконка приложения (`app.svg`, `app.png`, `app.ico`,
  `app_large.png`, `app_shell.ico`, hicolor-набор), иконка Mods (`mods.svg`) и
  иконка мода (`mod.svg`) предоставлены владельцем проекта как авторские
  ассеты и сохранены без изменений; логотип GitHub (`github.svg`) — товарный
  знак GitHub, Inc.; иконки сервисов (`ui_assets/service_icons/`) — товарные
  знаки соответствующих правообладателей. Иконка трея (`tray.svg`) —
  Solar Bold Duotone и покрыта атрибуцией выше.
