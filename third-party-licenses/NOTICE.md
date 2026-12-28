# Какие файлы лицензий к чему относятся

Этот каталог содержит канонические тексты лицензий, включённые в поставку Zapret
Zen. Ниже — соответствие «файл ↔ компонент», а также уточнение про компоненты,
у которых своего файла лицензии здесь нет.

## Файлы

| Файл | Компонент(ы) | Получен откуда |
| --- | --- | --- |
| [`MIT.txt`](MIT.txt) | сам проект Zapret Zen (`src/`, `core-rs/`), крейты Rust, pypresence, RixyPow/netzapret, Flowseal/zapret-discord-youtube, tg-ws-proxy-rs | скопирован дословно из корневого [`LICENSE`](../LICENSE) |
| [`Apache-2.0.txt`](Apache-2.0.txt) | крейты Rust (вариант Apache-2.0), JetBrains Mono 1.0.3 | официальный текст Apache License 2.0 (SPDX) |
| [`LGPL-3.0.txt`](LGPL-3.0.txt) | WinDivert (выбор LGPLv3), PySide6/Qt (PySide6, shiboken6, Essentials, Addons, WebEngine, Pdf) | официальный текст GNU LGPL v3, 29 июня 2007 |
| [`GPL-3.0.txt`](GPL-3.0.txt) | WinDivert (выбор GPLv2 не имеет своего файла здесь; GPLv3 — для Cygwin), Cygwin | официальный текст GNU GPL v3, 29 июня 2007 |
| [`MPL-2.0.txt`](MPL-2.0.txt) | certifi 2026.11.20 | официальный текст Mozilla Public License 2.0 |
| [`CC-BY-4.0.txt`](CC-BY-4.0.txt) | Solar Icons (Bold Duotone) | официальный текст CC BY 4.0 (creativecommons.org) |
| [`OFL-1.1.txt`](OFL-1.1.txt) | Space Grotesk 2.000 | официальный текст SIL Open Font License 1.1 |
| [`Unicode-3.0.txt`](Unicode-3.0.txt) | крейты Rust ICU4X (`icu_*`, `litemap`, `tinystr`, `writeable`, `yoke`, `zerovec` и др.) | официальный текст Unicode License v3 (unicode.org) |
| [`Zlib.txt`](Zlib.txt) | крейты Rust `foldhash`, `zlib-rs` | официальный текст zlib License (zlib.net) |
| [`0BSD.txt`](0BSD.txt) | крейт Rust `adler2` | текст BSD Zero Clause License (SPDX) |
| [`Unlicense.txt`](Unlicense.txt) | крейт Rust `memchr` (вариант Unlicense) | официальный текст The Unlicense (unlicense.org) |

Копии этих же текстов лежат в `ui_assets/licenses/` и отображаются в
Advanced Mode → «О программе» (раздел «Тексты лицензий»).

Тексты GNU (LGPL-3.0, GPL-3.0) взяты с официального сайта
<https://www.gnu.org/licenses/>, у них включена пометка FSF о том, что копирование
и распространение дословных копий этого документа разрешено, а изменять — нельзя.

### Про GPL-2.0 (WinDivert)

WinDivert распространяется «на выбор пользователя» под LGPL v3 или GPL v2. Для
варианта GPL v2 в этот каталог **не положен** отдельный файл GPL-2.0.txt (в
windows-поставке мы соблюдаем LGPLv3-ветку и текст LGPL-3.0 включён). Полный текст
GPL v2 можно получить по ссылке <https://www.gnu.org/licenses/old-licenses/gpl-2.0.txt>.
Если в какой-либо сборке используется GPLv2-ветка WinDivert, соответствующий текст
необходимо добавить в этот каталог перед релизом.

## Компоненты без собственного текста в этом каталоге

- **zapret2 (`winws2`/`nfqws2`, Lua):** в upstream-репозитории (`bol-van`/zapret2)
  **нет файла лицензии** (`/license` → 404). Мы сознательно **не приписываем ему**
  MIT или любые другие условия и не включаем для него текст лицензии здесь.
  Атрибуция автору дана в [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md), а
  условия использования должен разъяснить сам upstream-автор.
- **Flowseal/zapret-discord-youtube:** лицензия пака — MIT; её текст лежит рядом
  с файлами пака (`runtime/zapret-discord-youtube/LICENSE.txt` и
  `strategies/zapret/LICENSE.txt`) и не дублируется в этот каталог.
- **RixyPow/netzapret (пресеты стратегий и каталог сервисов):** все пресеты
  NetZapret v1.8.0 (`strategies/netzapret/` — `.bat`, `lua/`, `bin/`, `lists/`,
  `windivert.filter/`), а также производный слой каталога сервисов
  `core-rs/data/service_catalog_netzapret.json` из NetZapret v1.11.3
  (закреплённый коммит `9c7944e3635b8bfd34fff7aa02bc258d70c25f64`) распространяются
  под MIT, © 2026 RixyPow. Текст лицензии — [`MIT.txt`](MIT.txt); происхождение и
  список файлов — в [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).
  Списки каталога также происходят из Zapret GUI (censorliber, MIT) и
  v2fly/domain-list-community (MIT).
- **Solar Icons:** CC BY 4.0, © 480 Design (автор — Damir Tuarshe),
  <https://icons.d2studio.dev/>. Атрибуция и отметка об изменениях цветов
  приведены в [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md) и в
  Advanced Mode → «О программе». Текст —
  [`CC-BY-4.0.txt`](CC-BY-4.0.txt).
- **JetBrains Mono 1.0.3:** Apache-2.0 (в метаданных поставляемых файлов;
  текст — [`Apache-2.0.txt`](Apache-2.0.txt)).
- **Space Grotesk 2.000:** OFL-1.1, © 2020 The Space Grotesk Project Authors
  (текст — [`OFL-1.1.txt`](OFL-1.1.txt)).
- **JetBrains Sans 1.308 и DRUZHOK (Headers.otf):** лицензия не подтверждена
  (метаданные файлов не содержат лицензии); шрифты не загружаются интерфейсом
  и требуют подтверждения лицензии или исключения до релиза.
- **tg-ws-proxy-rs (`tg-ws-proxy`):** MIT, © Flowseal; Rust-порт —
  <https://github.com/valnesfjord/tg-ws-proxy-rs>, upstream —
  <https://github.com/Flowseal/tg-ws-proxy>. Текст лицензии —
  [`MIT.txt`](MIT.txt); упоминание также в
  [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).

## Почему возникает «GPLv3 или GPLv2» для WinDivert

Официальное заявление WinDivert: библиотека/драйвер распространяется под GNU
LGPL v3 **или** GNU GPL v2. См.
<https://github.com/basil00/WinDivert>.