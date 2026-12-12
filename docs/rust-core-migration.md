# Перенос ядра Zapret Zen на Rust — план и статус

Ветка: `feat/rust-core-migration`. Голова на 2026-12-05: после этапов 7–13.
Документ описывает, что уже перенесено, что осталось и в каком порядке это
делается.

## 1. Статус: этапы 1–13 выполнены

| № | Этап | Коммит | Что появилось |
| --- | --- | --- | --- |
| 1 | Каркас и мост | `9bd3feb`, `8447c07` | workspace `core-rs/`, `zapret_zen_core`, sidecar, `core_bridge.py` |
| 2 | Настройки | `ba65e3a` | `SettingsStore`, миграции, parity-фикстуры, делегирование из Python |
| 3 | Runtime и коллекции | `3fedb7f` | `runtime.rs`, `collections.rs`, экспорт `service_rules.json`, golden-тесты |
| 4 | Компилятор стратегий | `0bb5e3c` | `command.rs`, `dialect.rs`, `CommandPlan` + `CapturePlan` |
| 5 | Супервизор + Windows | `63f957b` | Job Object, запуск `winws2`, WinDivert, QUIC, состояния |
| 6 | Linux-бэкенд | `936d5f2` | `nfqws2`, nftables/iptables, права, кэш, systemd, `docs/linux-nfqws2.md` |
| 7 | Фиксы CI Run #21 | `4979541` | якорные ignore-правила, закоммиченные фикстуры, host-independent тесты диалектов |
| 8 | `tg-ws-proxy-rs` | `ba3aba6` | argv/ссылки/секрет, компонент `tg-ws-proxy`, готовность, stop |
| 9 | Остатки домена | `99ecf1a`, `a74ec22`, `13601fb` | `diagnostics`, `autotune`, `mods`, `updates` |
| 10 | Выкатка PyO3 | `e1fd551` | полный `core_bridge`, `RustSidecarTransport`, fallback `ZAPRET_ZEN_CORE=python` |
| 11 | POSIX + macOS каркас | `c44af05` | `unix/`, `MacosSystem`, `Dialect::Macos`, macOS CI |
| 12 | macOS-бэкенд | `ccaedb0` | `pfctl`/`launchd`/кэш/права за engine-гейтом |
| 13 | Публичные материалы | `2a4ec8b` | `THIRD_PARTY_NOTICES.md`, `third-party-licenses/`, README, CI-проверка |

Что уже работает в Rust: пути и настройки, сборка runtime и списков, сборка argv
и план перехвата, запуск/остановка zapret на Windows и Linux, firewall-правила
Linux, состояния компонентов. Python по-прежнему отвечает за UI, оркестратор
диагностики, моды/обновления, Python-порт `tg-ws-proxy` и транспорт воркера.

## 2. Что осталось

1. **Реальный прогон CI** — локальные наборы зелёные, но `core-linux`,
   `core-windows`, `core-macos` и `licenses` должны подтвердиться на раннере.
2. **macOS-движок** — upstream `zapret2` macOS не поддерживает. Каркас с явным
   `Unsupported` и engine-гейтом — честный результат; полноценный движок
   возможен только после появления macOS-сборки upstream.
3. **GitHub About и внешний сайт** — About задаётся в настройках репозитория,
   сайт (`~/Documents/zapret-zen-site`) публикуется вручную; в репозитории
   остаётся только редирект `docs/index.html`.
4. **`runtime/zapret-discord-youtube/LICENSE.txt`** — файл не найден в
   репозитории. Условия пака описаны в `THIRD_PARTY_NOTICES.md`; текст MIT пака
   нужно добавить при следующей правке `runtime/`.

## 3. Крейты и модули

```
core-rs/
  crates/
    zen-core/           settings, paths, lists, ports, strategy, command, dialect,
                        runtime, collections, hosts, service_rules
    zen-platform/       traits, windows.rs, linux/{nftables,iptables,firewall,
                        process,privileges,cache,service}.rs, testing.rs
    zen-supervisor/     actions, protocol, supervisor, testing
    zen-cli/            sidecar zapret-zen-core
    zen-py/             cdylib zapret_zen_core
  data/service_rules.json
```

Зависимости: `zen-core ← zen-platform ← zen-supervisor ← {zen-cli, zen-py}`.
`zen-core` не содержит `cfg(target_os)`; `zen-platform` не знает про действия.

## 4. Платформы

| Задача | Windows | Linux | macOS (план) |
| --- | --- | --- | --- |
| Движок обхода | `winws2` + WinDivert | `nfqws2` + netfilter | **нет в upstream** (см. §8) |
| Перехват | `--wf-*` | nftables/iptables → NFQUEUE, `--qnum` | `pfctl` (каркас) |
| Процессы | Job Object, `taskkill` | process group, `kill` | process group, `kill` |
| Службы | `sc.exe`, WinDivert | systemd | `launchd` (каркас) |
| Автозапуск | `schtasks` | XDG autostart | LaunchAgent (каркас) |
| Права | admin + WinDivert | root / `CAP_NET_ADMIN` | root / `pfctl` |
| Кэш | рядом с установкой | `/var/cache/zapret` | `~/Library/Caches/Zapret-Zen` |

`tg-ws-proxy-rs` v2.7.3 публикует сборки `aarch64-apple-darwin`,
`x86_64-apple-darwin` и universal — прокси на macOS реализуем. `zapret2` в
README прямо указывает, что macOS не поддерживается, поэтому macOS-бэкенд
начинается с проверки движка, а не с предположения о нём.

## 5. Диалекты и план перехвата

`--wf-tcp-out/--wf-udp-out/--wf-raw-part` — только Windows-перехват.
`--filter-tcp/--filter-udp/--filter-l7`, `--hostlist*`, `--ipset*`, `--payload`,
`--template`, `--import`, `--new`, `--lua-*` — общие аргументы профиля.
Компилятор возвращает `CommandPlan { executable, argv, capture, warnings }`.

Правила для тестов и трансляции:

- тесты диалектов не зависят от ОС хоста: `Dialect::Windows` проверяется с
  явным `\`, `Dialect::Linux`/`Macos` — с `/`, независимо от того, где идёт
  `cargo test`;
- `\` → `/` заменяется только в аргументах, классифицированных как файловый путь
  (`--lua-init=@…`, `--hostlist=…`, `--ipset*=…`), с сохранением `@`;
  глобальный `replace` по строке запрещён — он ломает Lua-выражения и regex;
- `--wf-raw-part` сводится к портам, иначе удаляется с предупреждением.

## 6. Python ↔ Rust

Сейчас в `zapret_zen_core` экспортированы: `settings_load_json`,
`settings_save_json`, `prepare_runtime`, `read_collection`, `write_collection`,
`add_collection_values`, `remove_collection_value`,
`rebuild_materialized_collections`, `compose_command`, `parse_strategy`,
`merge_lists`, `normalize_domain/ip`, `subtract_port_ranges`, `exclude_udp_ports`,
`apply_hosts_block`, `action_source`.

Цель этапа 10: `core_bridge.py` перестаёт быть набором точечных вызовов —
Python-сервисы получают единый фасад, а `BackendWorkerClient` умеет работать
через sidecar (`RustSidecarTransport`) с откатом `ZAPRET_ZEN_CORE=python`.

## 7. Этап 7 (блокирующий): фиксы CI Run #21

### 7.1 `core-linux`: `expands_launcher_variables_and_continuations`

Симптом: `--lua-init=@/tmp/.../lua\blobs.lua` не совпадает с ожиданием, потому
что тест собирает эталон через `Path::join`/`display()` (разделитель хоста), а
компилирует `Dialect::Windows` (разделитель `\`).

Причина: смешение «диалекта» и «хоста» в одном тесте.

Исправление:

- helper `fixture.compile(dialect, settings, options)` принимает диалект явно;
- ожидания для Windows строятся с `\` (не через `Path::display()`), ожидания для
  Linux/Macos — с `/`;
- добавляется отдельный Linux-тест на том же `.bat`: `--qnum`, отсутствие
  `--wf-*`, сохранённые `--lua-*`/`--filter-*`, пути с `/`;
- нормализация путей остаётся точечной (`Action::PathValue`), `@` сохраняется;
  добавляется тест, что строка вида `--lua-desync=fake:blob=0x...` не меняется;
- тест не должен зависеть от `cfg!(windows)`.

### 7.2 `core-windows`: `runtime_golden` → `Os { code: 3, NotFound }`

Причина не в тесте, а в `.gitignore`: шаблоны `data/`, `mods/`, `cache/` без
ведущего `/` игнорируют одноимённые каталоги **на любой глубине**. Поэтому
`tests/fixtures/runtime/data/installed_mods.json`, `mods/**` и
`cache/mods_index.json` существуют локально, но не попадают в репозиторий.
В CI их нет → golden-тест падает на чтении `installed_mods.json`.

Проверка: `git check-ignore -v .../data/installed_mods.json` показывает
`.gitignore:31:data/`.

Исправление:

- заякорить runtime-каталоги в `.gitignore`: `/data/`, `/mods/`, `/cache/`,
  `/logs/`, `/configs/`, `/core/`, `/merged_runtime/`, `/backups/`,
  `/default_packs/`;
- проверить `scripts/generate_runtime_golden.py`, пересобрать фикстуру и
  закоммитить `data/`, `mods/`, `cache/` (не отключая тесты);
- добавить в CI шаг-страховку: `git ls-files --error-unmatch` для
  `data/installed_mods.json` и `mods/bundle-one/...` — чтобы пропажа фикстур
  ловилась до `cargo test`;
- в самом тесте заменить «сырое» чтение на проверку с сообщением, каких файлов
  не хватает.

Приёмка: `cargo test --workspace` зелёный на ubuntu и windows; `git ls-files`
содержит все файлы фикстуры.

## 8. macOS: архитектурный задел

Факты (2026-12-05): `bol-van/zapret2` в README не поддерживает macOS;
`valnesfjord/tg-ws-proxy-rs` v2.7.3 публикует darwin-сборки.

Поэтому macOS делится на два этапа:

1. **Каркас (этап 11):** вынести общий POSIX-код из `linux/` в `unix/`
   (`#[cfg(unix)]`): процессы, группы, `kill`, `/etc/hosts`, сетевые проверки.
   Linux оставляет у себя `nftables`, `iptables`, `systemd`, права, кэш.
   Добавить `Dialect::Macos` (`macos`/`darwin`/`osx`, разделитель `/`) и
   `MacosSystem` (`#[cfg(target_os = "macos")]`) с реализацией общих трейтов и
   заглушками `pfctl`/`launchd`, возвращающими `Unsupported`. Убрать
   `compile_error!` для macOS и добавить `macos-latest` в CI (сборка и тесты без
   root).
2. **Полный бэкенд (этап 12):** `pfctl` (anchor, правила перехвата), `launchd`
   (LaunchAgent/LaunchDaemon), кэш в `~/Library/Caches/Zapret-Zen`, проверка
   прав. Перед реализацией — feasibility-гейт по движку: если macOS-сборки
   zapret2 нет, бэкенд остаётся каркасом с явным `Unsupported`, а продукт
   работает в режиме «UI + tg-ws-proxy-rs».

## 9. Этапы 7–13

Все этапы 7–13 выполнены; таблица ниже — исходная постановка и критерии приёмки.

| № | Этап | Результат | Приёмка |
| --- | --- | --- | --- |
| 7 | Фиксы CI Run #21 | якорные ignore-правила, закоммиченные фикстуры, host-independent тесты диалектов | `cargo test` на ubuntu/windows, `git ls-files` фикстур |
| 8 | `tg-ws-proxy-rs` | argv/ссылки/секрет, компонент `tg-ws-proxy`, готовность, stop | loopback-тест, `tg://` с `dd`, нет сирот |
| 9 | Остатки домена | диагностика/пробы, автотюн/TTL, моды и обновления компонентов в Rust | parity с Python, unit-тесты |
| 10 | Выкатка PyO3 | полный `core_bridge`, `RustSidecarTransport`, флаг и rollback | приложение на Rust-ядре, Python-путь как fallback |
| 11 | POSIX + macOS каркас | `unix/`, `MacosSystem`, `Dialect::Macos`, macOS CI | `cargo check/test` на macOS, Linux не сломан |
| 12 | macOS-бэкенд | `pfctl`, `launchd`, кэш, права; feasibility-гейт движка | сборка на `macos-latest`, ручной тест правил |
| 13 | Публичные материалы | README, сайт, About, `THIRD_PARTY_NOTICES.md`, `third-party-licenses/`, CI-лицензии | лицензии в поставке, нет ложных claims |

Промпты: этапы 1–6 — архив в `docs/rust-migration-prompts.md`, дальнейшая работа
идёт единой сессией по промпту из того же файла.

## 10. Лицензии и публичные материалы

| Компонент | Поставляем | Лицензия | Обязательства |
| --- | --- | --- | --- |
| Zapret Zen | `src/`, `core-rs/` | MIT | сохранить `LICENSE` |
| zapret2 (`winws2`/`nfqws2`, lua) | runtime | в upstream файла нет (`/license` → 404) | не называть MIT; атрибуция и запрос условий |
| Flowseal/zapret-discord-youtube | пак стратегий | MIT-текст пака | сохранить `LICENSE.txt`, пометить происхождение бинарников |
| WinDivert | DLL/SYS | LGPLv3 или GPLv2 | текст, ссылка на исходники, без изменений |
| Cygwin (`cygwin1.dll` 3.4.10) | Windows-runtime | GPLv3 + исключение | текст и предложение исходников либо сборка без Cygwin |
| tg-ws-proxy-rs | прокси | MIT | notice в `THIRD_PARTY_NOTICES.md` и About |
| PySide6/Qt | DLL | LGPLv3 | динамическая линковка, текст, заменяемость |

Сайт: исходники — `~/Documents/zapret-zen-site` (статический каталог без git),
публикация на neocities вручную; в репозитории только редирект `docs/index.html`.

## 11. Источники

- `https://github.com/bol-van/zapret2` — README: `nfqws2`/`winws2`, netfilter,
  `--qnum`, `--lua-*`; macOS не поддерживается; релиз v1.0.8 — только исходники.
- `https://github.com/valnesfjord/tg-ws-proxy-rs` — CLI и `TG_*`; релиз v2.7.3
  содержит `aarch64-apple-darwin`, `x86_64-apple-darwin`, universal.
- Локально: `data/`, `mods/`, `cache/` в фикстурах скрыты `.gitignore`
  (проверено `git check-ignore`); `ci.yml` содержит джобы `core-linux` и
  `core-windows`.
