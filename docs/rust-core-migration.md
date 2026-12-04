# Перенос ядра Zapret Zen на Rust — архитектура и план

Документ фиксирует состояние Python-ядра, границу миграции и правила, по которым
строятся следующие этапы. Ветка: `feat/rust-core-migration`.
Факты про zapret2 проверены по upstream 2026-12-04 (см. §9).

## 1. Что есть сейчас

Точка входа — `zapret_zen.main:main` → `app.run()` (`src/zapret_zen/app.py:386`).
Приложение состоит из трёх слоёв:

| Слой | Где | Комментарий |
| --- | --- | --- |
| Qt-интерфейс | `src/zapret_zen/ui/` (`main_window.py` ≈ 18 200 строк, `pages/`, `theme.py`) | Единственный потребитель состояния и команд. |
| Фоновый исполнитель | `services/backend_worker.py` | Отдельный `multiprocessing`-процесс, ~50 действий, JSON-снимки в ответ. |
| Домен и сервисы | `services/*.py`, `domain/models.py` | Настройки, сборка runtime, процессы, списки, моды, обновления. |

Ключевая деталь: UI уже общается с ядром через **очередь команд и JSON** —
`context.backend.submit(action, payload)` (`ui/main_window.py:10225`),
`BackendWorkerClient` (`services/backend_worker.py:1342`) поднимает дочерний
процесс `_worker_main` (`services/backend_worker.py:251`) и прогоняет действия
через `_run_action` (`services/backend_worker.py:376`). Это готовый шов для
замены исполнителя на Rust без переписывания интерфейса.

Параллельно UI напрямую читает `context.settings.get()` (23 обращения) и
несколько раз вызывает `context.processes.*`. Эти обращения придётся учитывать
при переключении: настройки остаются файлом, который читают оба процесса.

### Ядро по подсистемам

| Подсистема | Файл | Что делает |
| --- | --- | --- |
| Супервизор процессов | `services/components.py:180` | Запуск/остановка `winws2.exe`, `tg-ws-proxy`, DNS; состояния; Job Object (`:118`). |
| Запуск zapret | `services/components.py:564` | Сборка runtime → разбор `.bat` → `winws2.exe` → ожидание готовности → подсказки из лога. |
| Сборка runtime | `services/zapret_runtime.py:79` | База + моды + сервисные правила + пользовательские списки → `merged_runtime`. |
| Слияние списков | `services/zapret_runtime.py:156` | Конфликтная таблица `list-general` ↔ `list-exclude`, `ipset-*`. |
| Коллекции пользователя | `services/files.py:14` | `file_overrides.json`, материализация `*-user.txt`, `hosts`. |
| Стратегии | `services/strategy_parser.py:98` | Поиск строки `winws2.exe` в `.bat`, раскрытие `%BIN%`, `%LISTS%`, `%~dp0`. |
| Настройки | `services/settings.py:38` | Загрузка, миграции, запись `data/settings.json`. |
| tg-ws-proxy | `services/components.py:1196`, `services/workers.py:24` | Запуск Python-порта прокси как дочернего процесса. |
| Тюнинг tg-прокси | `services/tg_proxy_tuner.py` | WS-upgrade пробы мостов, TCP-пробы DC, выбор режима. |
| Платформенные вызовы | `components.py:930` (PowerShell/CIM), `:1028` (netsh), `:2513` (`tasklist`), `:2602` (`sc`), `autostart.py` (реестр, `schtasks`) | Всё, что нельзя тащить на Linux. |

Данные, формат которых менять нельзя: `data/settings.json`,
`data/components.json`, `data/installed_mods.json`, `data/file_overrides.json`,
`data/merge_state.json`.

## 2. Граница миграции

**Уходит в Rust** (в этом порядке): настройки и пути → сборка runtime и списки →
компиляция стратегий в argv + план перехвата → супервизор процессов и
платформенные адаптеры (Windows, затем Linux) → интеграция `tg-ws-proxy-rs` →
упаковка и выключатель обратной совместимости.

**Остаётся на Python**: весь PySide6 UI, темы, трей, уведомления, переводы,
Discord RPC, bootstrap/elevation и установщик, применение обновлений (PowerShell
скрипты), `runtime/dns_manager.py` (управление DNS через ОС). Мод-маркетплейс
(GitHub API + работа с архивами) переносится последним либо остаётся на Python —
это отдельное решение, не блокирующее ядро.

Принцип: **Python-файл-фасад не удаляется, пока Rust-реализация не прошла
parity-тесты**. Каждый этап оставляет рабочий Python-путь и добавляет
Rust-путь за флагом.

## 3. Структура крейтов

```
core-rs/
  crates/
    zen-core/        домен без ОС: settings, paths, lists, ports, strategy, command,
                     dialect, hosts, service_rules
    zen-platform/    трейты + windows/ + linux/ (процессы, службы, firewall, hosts,
                     автозапуск, права)
    zen-supervisor/  реестр действий (имена как в backend_worker.py) и супервизор
    zen-cli/         бинарь zapret-zen-core: JSON-строки stdin/stdout
    zen-py/          cdylib zapret_zen_core (PyO3, abi3-py311)
```

Зависимости строго в одну сторону:
`zen-core ← zen-platform ← zen-supervisor ← {zen-cli, zen-py}`.
`zen-core` не знает про ОС; `zen-platform` не знает про действия и настройки;
`zen-py` — тонкая обёртка без логики.

Правило проверяется ревью и CI: `#[cfg(target_os = ...)]` допустим только внутри
`zen-platform`.

## 4. Кроссплатформенный слой

Абстракции (`crates/zen-platform/src/traits.rs`):

- `ProcessControl` — `spawn`, `is_alive`, `terminate`, `image_running`, `kill_image`;
- `ServiceControl` — существование, состояние, путь образа, stop/delete;
- `Firewall` — применение и снятие правил перехвата;
- `HostsFile` — чтение/запись системного `hosts`;
- `Autostart` — вкл/выкл автозапуск;
- `PlatformSystem` — композиция + `name()` + `capabilities()` + `is_elevated()`.

| Задача | Windows | Linux |
| --- | --- | --- |
| Движок обхода | `winws2.exe` + WinDivert | `nfqws2` + netfilter (NFQUEUE) |
| Перехват | `--wf-tcp-out` / `--wf-udp-out` / `--wf-raw-part` | правила `nftables`/`iptables`, `--qnum` |
| Запуск без окна | `CREATE_NO_WINDOW` / `DETACHED_PROCESS` | собственный process group |
| Гарантированное убийство дерева | Job Object + `taskkill /T /F` | `kill -TERM/-KILL -<pgid>` |
| Проверка «жив» | `try_wait` + `tasklist` | `try_wait` + `kill -0` |
| Службы драйвера | `sc.exe` (WinDivert) | systemd-юнит `zapret-zen.service` |
| Firewall | `netsh advfirewall` (QUIC) | `nftables` (основной), `iptables` (fallback) |
| hosts | `%SystemRoot%\System32\drivers\etc\hosts` | `/etc/hosts` |
| Автозапуск | `schtasks /SC ONLOGON /RL HIGHEST` | `~/.config/autostart/*.desktop` |
| Каталог состояния | `%APPDATA%\Zapret-Zen` | `$XDG_DATA_HOME` / `~/.local/share` |
| Кэш рантайма | рядом с установкой / `%APPDATA%` | `/var/cache/zapret` (системный) или `$XDG_CACHE_HOME` |
| Права | `ShellExecuteW(runas)` в Python-bootstrap | root / `CAP_NET_ADMIN`, pkexec в Python-bootstrap |

Linux-реализация процессов и hosts была в каркасе; этап 6 добавил firewall
(`nftables`/`iptables`), systemd-службу, XDG-autostart, проверку прав и кэш
`/var/cache/zapret`. Детали и ручной root-тест — в `docs/linux-nfqws2.md`.

## 5. Диалекты аргументов и план перехвата

Главное уточнение после сверки с upstream: у zapret2 **два движка с разным
способом перехвата**, но общим языком стратегий.

- `winws2` (Windows) получает порты перехвата через `--wf-tcp-out=`,
  `--wf-udp-out=`, `--wf-tcp-in=`, `--wf-udp-in=`, а фильтры WinDivert — через
  `--wf-raw-part=`.
- `nfqws2` (Linux) перехват не настраивает: пакеты заводит ядро через
  `nftables`/`iptables` в очередь NFQUEUE, а движку передаётся `--qnum=N`.

При этом `--filter-tcp`, `--filter-udp`, `--filter-l7`, `--hostlist*`,
`--ipset*`, `--payload`, `--template`, `--import`, `--new`, `--lua-init=@file`,
`--lua-desync`, `--blob`, `--in-range`/`--out-range` — общие для обоих движков:
они фильтруют профиль и поток, но не заменяют способ доставки пакетов из ядра
(в Linux пакеты всё равно заводит netfilter).

Поэтому компилятор стратегии выдаёт не только `argv`:

```
CommandPlan {
    executable,
    argv,
    capture: CapturePlan { tcp_out, udp_out, tcp_in, udp_in, raw_parts },
    warnings,
}
```

- Windows: `capture` остаётся внутри `argv`, план не используется.
- Linux: порты из `capture` превращаются в правила firewall, из `argv` удаляются
  `--wf-*`, добавляется `--qnum`, а `--filter-*` и Lua-аргументы сохраняются.
  Пути в `--lua-init=@...`, `--hostlist`, `--ipset` нормализуются под `/`.

Игровой фильтр и Youtube WS в наших `.bat` подставляются в `--wf-tcp-out` /
`--wf-udp-out`, поэтому на Linux их порты попадают в `CapturePlan`, а не в
командную строку. `call service.bat ...` внутри `general.bat` на Linux не
выполняется — эквивалентную работу (game filter, youtube ws, user lists) уже
делает сборщик runtime.

Пример правил из upstream (очередь 200, ограничение по conntrack, notrack для
помеченных пакетов) — отправная точка для этапа 6, а не готовый конфиг:

```
nft add rule inet ztest post meta mark and 0x40000000 == 0 \
  tcp dport {80,443} ct original packets 1-12 queue num 200 bypass
```

## 6. Связь Python ↔ Rust

Выбрано **два артефакта из одного workspace**:

1. **PyO3-модуль `zapret_zen_core`** (maturin, abi3-py311) — быстрые
   синхронные функции: разбор стратегии, слияние списков, нормализация,
   арифметика портов, чтение настроек. Вызывается из UI и из Python-воркера.
2. **Sidecar `zapret-zen-core`** — долгоживущий процесс с тем же протоколом
   действий, что и `backend_worker.py`.

Почему не только PyO3: сегодняшний воркер вынесен в отдельный процесс не
случайно. Он держит дочерние процессы (`winws2`, прокси), переживает
перезапуск/падение UI, не блокирует event loop Qt и позволяет жёстко убивать
дерево процессов. PyO3-вызов в UI-процессе всего этого не даёт. Поэтому
супервизор остаётся отдельным процессом, а PyO3 используется для чистых функций.

Почему не только sidecar: мелкие операции (разбор `.bat`, слияние списков)
дёргаются часто и должны быть синхронными и дешёвыми — гонять их через JSON
нерационально.

Отвергнутые варианты: C ABI вручную (хрупко), gRPC/HTTP (лишние порты и
зависимости), общая память (сложность без выигрыша).

Контракт: имена действий и форма JSON сохраняются. Прогресс передаётся теми же
сообщениями `{"kind":"progress", ...}`. Переключение — переменной окружения
`ZAPRET_ZEN_CORE=rust`; по умолчанию работает Python-путь, пока этап 8 не
закроет parity.

## 7. Риски и ограничения

1. **Разделение `--wf-*` и `--filter-*` — главный источник тихих ошибок.**
   Если на Linux просто выбросить `--wf-*` и не построить правила, `nfqws2`
   запустится, но не увидит трафик: приложение будет выглядеть рабочим, обход —
   нет. Поэтому `CapturePlan` — обязательная часть результата компиляции
   стратегии, а тест на порты игрового фильтра обязателен.
2. **Linux-runtime отсутствует как пак.** Наш `runtime/zapret-discord-youtube` —
   Windows-сборка (`winws2.exe`, `WinDivert64.sys`, `.bin`-фейки); `nfqws2` в ней
   нет. В релизах zapret2 (v1.0.8) готовых бинарей тоже нет — только исходники.
   Этап 6 добавил пак `runtime/zapret2-linux` и скрипт
   `scripts/build_nfqws2.sh`; Lua-библиотеки (`zapret-lib.lua`,
   `zapret-antidpi.lua`, `blobs.lua`) перенесены из Windows-пака.
3. **Референс нельзя копировать.** У `Sergeydigl3/zapret-discord-youtube-rust`
   нет файла лицензии (`license: null` в GitHub API). Юридически это «все права
   защищены»: берём только архитектурные идеи. Кроме того, репозиторий активен
   (последний push 2026-12-01), но построен на zapret v1 (`--dpi-desync`,
   `.bin`-фейки, TTL), поэтому его таблицы и данные несовместимы с zapret2.
4. **Несовпадение CLI `tg-ws-proxy-rs` с Python-портом.** Сейчас воркер получает
   `--host --port --secret --dc-ip --no-cfproxy --cfproxy-domain
   --fake-tls-domain --buf-kb --pool-size` (`services/workers.py:73`). У Rust-порта
   есть `--host`, `--port`, `--secret`, `--dc-ip`, `--cf-domain`,
   `--cf-worker-domain`, `--socks-enabled`, `--listen-faketls-domain`,
   `--fronting-domain`, `--pinned-upstream`, `--pool-size`, `--log-file`,
   `--check-listener`. Соответствия: `cfproxy_domain → --cf-domain`,
   `cfproxy_priority → --pinned-upstream cfproxy,ws,tcp`,
   `fake_tls_domain → --fronting-domain` (исходящий SNI; входящий FakeTLS —
   отдельный `--listen-faketls-domain`), `cfproxy_enabled=false → не передавать
   --cf-domain`. Флага `--no-cfproxy` и рабочего `--buf-kb` там нет.
5. **Два писателя настроек.** UI пишет `settings.json` напрямую, воркер
   перечитывает файл перед каждым действием. В Rust-схеме это сохраняется:
   `SettingsStore::reload()` перед обработкой действия.
6. **Parity форматов.** Rust обязан писать те же ключи и типы. Тест
   `tests/test_rust_core.py` уже сверяет множество ключей с `AppSettings`.
7. **Сборка runtime — самая рискованная часть.** Расхождение в порядке
   наложения слоёв меняет поведение обхода. Нужны golden-тесты на синтетическом
   дереве и сравнение с Python-результатом.
8. **Права и кэш на Linux.** `nfqws2` работает от root и сбрасывает привилегии,
   теряя `CAP_DAC_OVERRIDE`; каталог в `~` после этого нечитаем. Системный путь —
   `/var/cache/zapret`, и каждый каталог в пути должен быть доступен на вход
   (`o+x`). Это нужно проверять явно и объяснять пользователю.
9. **Nuitka и антивирус.** Появятся `.pyd` и sidecar `.exe`; на Linux — `nfqws2`
   и `.so`. Их нужно включить в сборку и проверить, что защита не ругается.
10. **`main_window.py` не трогаем.** Любая попытка «заодно» отрефакторить UI
    делает миграцию непроверяемой.
11. **`runtime/tg-ws-proxy/` — вендоренный Python-прокси.** Его не редактируем;
    он остаётся запасным путём до этапа 7.
12. **Лицензия zapret2 не задекларирована.** В upstream нет файла лицензии
    (GitHub API `/license` → 404, в `nfqws.c` нет заголовка). Пак
    `Flowseal/zapret-discord-youtube` называет бинарники bol-van «MIT», но это
    не подтверждено автором zapret2. Нельзя писать «MIT» для zapret2: нужна
    атрибуция, запрос автору и юридическая проверка до релиза.
13. **Cygwin и WinDivert в Windows-поставке.** `cygwin1.dll` 3.4.10 — GPLv3
    (с исключением для линковки), `WinDivert` — на выбор LGPLv3 или GPLv2.
    Распространение обязывает приложить тексты лицензий и предложение исходников;
    альтернатива — перейти на сборку без Cygwin.

## 8. Лицензии и публичные материалы

Проверено 2026-12-05. Наш код — MIT (`LICENSE`), но в поставку входят чужие
бинарники, данные и Python-зависимости, и картина по ним неоднородная.

| Компонент | Что поставляем | Лицензия (проверено) | Обязательства |
| --- | --- | --- | --- |
| Zapret Zen | `src/`, `core-rs/`, UI | MIT | сохранить `LICENSE` |
| zapret2 (`winws2` / `nfqws2`, `lua/`, списки) | `runtime/.../bin`, `lua` | файла лицензии в upstream нет (`/license` → 404) | не называть MIT; атрибуция и ссылка; запрос условий у автора |
| Flowseal/zapret-discord-youtube | пак стратегий | MIT (`LICENSE.txt` пака); текст пака утверждает MIT для бинарников bol-van | сохранить `LICENSE.txt`; отдельно пометить, что происхождение бинарников не подтверждено upstream |
| WinDivert (`WinDivert.dll`, `.sys`) | Windows-runtime | LGPLv3 или GPLv2 (двойная; GitHub SPDX — `NOASSERTION`) | текст лицензии, ссылка на исходники, бинарник без изменений, без статической линковки |
| Cygwin runtime (`cygwin1.dll`) | Windows-runtime | GPLv3 + исключение для линковки | при распространении DLL — текст GPL и предложение исходников; либо сборка без Cygwin |
| tg-ws-proxy-rs | будущий бинарь прокси | MIT | copyright notice в `THIRD_PARTY_NOTICES.md` и в About |
| Flowseal/tg-ws-proxy | `runtime/tg-ws-proxy` (Python, запасной путь) | MIT | сохранить `LICENSE` |
| PySide6 / Qt | DLL в сборке Nuitka | LGPLv3 | динамическая линковка, текст, возможность замены библиотек |
| Python-зависимости | cryptography, certifi, httpx, pypresence, sniffio | Apache-2.0/BSD-3, MPL-2.0, BSD-3, MIT, MIT/Apache | сгенерировать notices из установленного окружения |
| Rust-крейты | serde, pyo3, thiserror и др. | MIT/Apache-2.0 | `cargo-about`/`cargo-deny` в CI |
| Референс Sergeydigl3 | не поставляем | лицензии нет | код не используем, только идеи |

Правила: новая зависимость без записи в `THIRD_PARTY_NOTICES.md` не принимается;
каталог `LICENSES/` входит в дистрибутив и установщик; в приложении есть экран
«О программе → Лицензии»; CI падает на неизвестной или запрещённой лицензии.
Это инженерный чек-лист, а не юридическое заключение.

Публичные материалы обновляются в трёх местах:

- `README.md` и `LICENSE` — в этом репозитории;
- исходники сайта — отдельный статический каталог `~/Documents/zapret-zen-site`
  (`index.html`, `about.html`, `downloads.html`, `interface.html`, `assets/`);
  это не git-репозиторий, сборки нет, публикация на neocities выполняется
  вручную владельцем проекта. В репозитории лежит только редирект
  `docs/index.html`, его не трогаем;
- экран «О программе» и карточки компонентов в приложении.

## 9. Этапы

| № | Этап | Результат | Критерий приёмки |
| --- | --- | --- | --- |
| 1 | Каркас и мост (готово) | workspace, PyO3-модуль, sidecar | `cargo test`, импорт модуля, JSON-пинг |
| 2 | Настройки и хранилище (готово) | `AppSettings` + миграции + атомарная запись | golden-тесты и parity с Python |
| 3 | Runtime, списки, коллекции | `runtime.rs`/`collections.rs`, экспорт правил, кроссплатформенные пути | parity с Python, тесты CRLF/BOM/прав |
| 4 | Компилятор стратегий | `CommandPlan` + `CapturePlan`, диалекты Windows/Linux | parity argv + таблица трансляции |
| 5 | Супервизор + Windows | Job Object, `winws2`, WinDivert, QUIC | интеграционный тест, ручной `winws2` |
| 6 | Linux-бэкенд (готово) | `nfqws2`, nftables/iptables, права, кэш, служба | ubuntu-CI, фиктивные раннеры, root-тест |
| 7 | tg-ws-proxy-rs | прокси как компонент на обеих ОС | loopback-тест, корректный `tg://` |
| 8 | Выкатка | sidecar в UI, CI-матрица, упаковка | приложение на Rust-ядре + rollback |
| 9 | Публичные материалы и лицензии | README, сайт, About, `THIRD_PARTY_NOTICES.md`, `LICENSES/`, CI-проверка | лицензии в поставке, нет ложных claims, сайт обновлён или подготовлен |

Промпты для этапов 1–9 — в `docs/rust-migration-prompts.md`.

## 10. Источники

- `https://github.com/bol-van/zapret2` — README (движки `nfqws2`/`winws2`,
  перехват через netfilter, `--qnum`, `--lua-init`, `--lua-desync`, фильтры
  профилей). Релиз `v1.0.8` от 2026-11-25: только исходники
  (`zapret2-v1.0.8.tar.gz`, `.zip`, `openwrt-embedded`).
- `https://github.com/Sergeydigl3/zapret-discord-youtube-rust` — Linux-идеи
  (nftables/iptables, qnum, teardown, служба, `/var/cache/zapret`, сброс
  привилегий). GitHub API: `license: null`, `pushed_at: 2026-12-01`, zapret v1.
- `https://github.com/valnesfjord/tg-ws-proxy-rs` — CLI-флаги и `TG_*`.
- Локальная проверка: `runtime/zapret-discord-youtube/bin` содержит
  `winws2.exe`, `WinDivert64.sys`, `.bin`-фейки; `nfqws2` отсутствует;
  `lua/` содержит `zapret-lib.lua`, `zapret-antidpi.lua`, `blobs.lua`;
  `general.bat` использует `--wf-tcp-out`, `--wf-udp-out`, `--lua-init=@`,
  `--template`, `--import`, `--filter-udp`, `--payload`, `--lua-desync`.
- Лицензии через GitHub API (2026-12-05): `valnesfjord/tg-ws-proxy-rs` — MIT;
  `Flowseal/tg-ws-proxy` — MIT; `Flowseal/zapret-discord-youtube` — MIT-текст
  с оговорками про bol-van и WinDivert; `bol-van/zapret2` — файла лицензии нет
  (`/license` → 404); `bol-van/zapret` — тоже 404; `basil00/WinDivert` —
  `NOASSERTION` (двойная LGPLv3/GPLv2 по тексту);
  `Sergeydigl3/zapret-discord-youtube-rust` — лицензии нет.
- Локально: `cygwin1.dll` версии 3.4.10, «Copyright © Cygwin Authors 1996-2023,
  Red Hat»; в поставке также `WinDivert.dll` и `WinDivert64.sys`.
