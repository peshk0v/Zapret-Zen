# Полная миграция Zapret-Zen на Rust: аудит и карта работ

Ветка: `feat/rust-full-migration`.
Основание: PR #35 (`feat/domain-routing` → `main`), голова `c762497`.
Документ фиксирует состояние **до** начала работ этапа 1: что уже есть в
`core-rs/`, что реально подключено к рабочему пути, что осталось в Python и в
каком порядке это переносится.

Правило проекта: Python — **только** интерфейс (Qt/PySide6, представление,
i18n, обработка событий, вызовы моста). Любая бизнес- и системная логика —
в Rust. Этот документ — обязательный первый этап; код этапов 1–8 начинается
после его коммита.

---

## 0. Статус на ветке `feat/rust-full-migration`

| Шаг | Состояние | Коммит |
| --- | --- | --- |
| Аудит и карта миграции | готово | `5191ea0` |
| Этап 1: `smart_select` в `zen-core` | готово, Python делегирует | `289d8d8` |
| Дефекты паритета `exclude_domains`, `%~dp0`/`nfqws2` | исправлено | `9ae76b4` |
| Этап 2: выполнение проб `curl`/`ping` в Rust | готово; оркестрация остаётся на этап 3 | `d66e456` |
| Этап 5: только `tg-ws-proxy-rs` | готово, Python-порт удалён | `7c357cf` |
| Этап 8: guard-тест (ratchet) | добавлен досрочно | этот коммит |
| Этап 3: capability handshake и безопасная маршрутизация | начат | `8782224` |
| Этап 3: `select_general`, runtime toggles, youtube ws | готово | `add489e` |
| Этап 3: коллекции и system hosts | готово | `e6e118e` |
| Этап 4: Rust-helper `zen-privileged` | готово | `be80dca` |
| Этап 6: mods payload, `load_startup_snapshot`, `rebuild_merge_runtime`, `write_file_text` | готово | `263dae3` |
| Routing composer в `zen-core` + применение в `start_zapret` | готово | `c26a147` |
| Загрузка тестовых таргетов (`targets.txt`, фильтр сервисов) | готово | `b03f247` |
| Этап 2/3: оркестрация диагностики в `zen-supervisor::diagnostics` | готово | `49215b0` |
| `MergeEngine.rebuild` + UTC-хелперы в `zen-core` | готово | этот коммит |
| `load_files_payload` (записи файлов/генералов/hosts) | готово | этот коммит |
| Редактор модов, create/update/remove/move/emoji/toggle (локальные) | готово | `2a07906` |
| `set_tg_proxy_tuning_done` | готово | `c66cdaf` |
| HTTP-слой `zen-platform::http` + `check_component_updates` | готово | `db404c5` |
| ZIP-распаковка `zen-platform::archive`, `update_zapret_runtime`, `update_tg_ws_proxy_runtime` | готово | `ca79faa` |
| Install/import модов, `check_mod_updates`, `silent_update_mods`, `run_tg_proxy_tuning`, `set_selected_services`, autotest runtime | готово | этот коммит |
| Этап 7: sidecar-only транспорт, обязательное нативное ядро, запуск движка через `zen-privileged` | готово | `6cb43c8`/`79a85de` |
| UI: файлы, моды, компоненты и merge через sidecar/callbacks | готово | `e4f76a3` |
| DNS-пресеты, Telegram-прокси и self-check в Rust | готово | `fe9aa9a` |
| Реестр зеркал `zen-core::mirrors` + `update_mirrors.json` | готово | `6a60c2c` |
| Фоновый refresh зеркал при старте sidecar | готово | `d53716a` |
| `app_update_context` (method/arch/elevation/block_reason) | готово | `592e4c4` |
| `check_app_update`: GitHub/SourceForge/Codeberg + Atom, кэш, TTL | готово | `30e504e` |
| `prepare_app_update`/`prepare_local_update`, staging и `update_state` | готово | `d0d5546` |
| `launch_app_update` + `record_installed_build_stamp` | готово | `e31c90b` |
| `update_guard` (startup/healthy/manual rollback) в Rust | готово | `e31c90b` |
| `update_backups` (create/list/prune/estimate/restore) в Rust | готово | `e31c90b` |
| PyO3-мост self-update (`zen-py`) и тонкие адаптеры Python | готово | этот коммит |
| Удаление `linux_install.py` и `win_update_launch.py` | готово | этот коммит |
| Runtime-обновления компонентов убраны из UI и actions, перенесены в `dev_run` | готово | этот коммит |

`cargo test --workspace`, полный Python-набор и offscreen UI-тесты зелёные на
этой ветке. Guard-тест (`tests/test_python_layer_guard.py`) содержит
переходный allowlist: новые `subprocess`/`socket`/… в `services/*` падают,
а удалённые записи обязывают обновить allowlist.

---

## 1. Критерии готовности (definition of done)

Миграция считается завершённой, когда одновременно выполнено всё:

1. **Слой Python.** В `src/zapret_zen/` не остаётся модулей, которые читают
   файлы настроек/списков, парсят стратегии, собирают argv, ходят в сеть,
   запускают процессы или применяют правила firewall. Разрешены: виджеты
   `ui/`, `app.py`/`main.py` как точка входа, `translation.py`, `theme.py`,
   `discord_rpc.py`, `notifications.py` (презентация), тонкие адаптеры
   `core_bridge.py`/`rust_sidecar.py`/`tg_supervisor.py`.
2. **Мост.** `zapret_zen_core` (PyO3) и sidecar `zapret-zen-core` покрывают
   все действия `backend_worker.py`. Имена действий, payload и форма ответа
   не меняются.
3. **Отсутствие fallback.** Переменная `ZAPRET_ZEN_CORE=python`, «тихие»
   откаты в `core_bridge.py` и failover на Python-воркер удалены. Если
   нативный модуль/бинарник отсутствует — явная ошибка с инструкцией сборки.
4. **Привилегированный helper.** `packaging/linux/zapret-zen-privileged`
   заменён Rust-бинарником, устанавливаемым по тому же пути
   `/usr/libexec/zapret-zen/zapret-zen-privileged`, с той же polkit-политикой
   `org.zapretzen.policy`.
5. **tg-ws-proxy.** Активный путь — `tg-ws-proxy-rs`; Python-порт
   (`workers.py`, `worker_entry.py`) не участвует в запуске. Вендоренный
   `runtime/tg-ws-proxy/` не изменяется.
6. **Паритет.** `cargo test --workspace` и полный набор Python-тестов
   зелёные; parity-тесты (`test_runtime_parity`, `test_command_parity`,
   `test_settings_parity`, `test_backend_worker_sidecar`) не пропускаются
   молча и не расходятся.
7. **Совместимость.** `data/settings.json`, `routing_rules`,
   `components.json`, `installed_mods.json`, `file_overrides.json`,
   `merge_state.json` и JSON-контракты действий побайтно/посимвольно
   совместимы с текущими.
8. **Guard.** Тест/линтер запрещает `subprocess`, `socket`, `httpx`,
   `urllib`, разбор файлов и сборку argv в `services/*` вне разрешённого
   списка адаптеров.

---

## 2. Границы крейтов

| Крейт | Разрешено | Запрещено |
| --- | --- | --- |
| `zen-core` | Чистая логика: настройки, пути, списки, стратегии, диалекты, порты, `smart_select`, маршрутизация, парсинг JSON/файлов **через переданные строки/байты** | Любые ОС-вызовы, `std::process`, сокеты, `cfg(target_os)` |
| `zen-platform` | Адаптеры ОС: процессы, службы, firewall, hosts, автозапуск, сетевые пробы (curl/ping), сокеты, уведомления, права | Знание об именах действий и форматах ответов UI |
| `zen-supervisor` | Реестр действий, состояние компонентов, оркестрация диагностики, моды, обновления, tg-proxy | `#[cfg(target_os)]`; всё ОС-специфичное — через трейты |
| `zen-cli` | Sidecar-протокол JSON lines, `apply-update`, `--service` | Бизнес-логика сверх маршрутизации запросов |
| `zen-privileged` (новый) | Linux-бинарник helper: nftables, staging runtime, запуск `nfqws2`, Unix-сокет, `/etc/hosts`, QUIC | Всё, что не требует root |
| `zen-py` | Тонкие PyO3-обёртки над `zen-core`/`zen-supervisor` | Собственная логика, ОС-вызовы |
| Python | Qt-виджеты, i18n, темы, события, вызовы `context.backend.submit` | Файловый ввод-вывод настроек/списков, сеть, процессы, argv |

Зависимости: `zen-core ← zen-platform ← zen-supervisor ← {zen-cli, zen-py}`;
`zen-privileged → zen-platform` (только Linux-часть).

---

## 3. Инвентарь Python-модулей

Колонка «Подключено»: `Rust` — рабочий путь уже идёт в Rust; `Python` —
логика реально исполняется Python-кодом; `UI` — остаётся интерфейсом.

### 3.1 Точка входа, домен, окружение

| Модуль | Ответственность / I/O | ОС-зависимости | Тесты | Целевой крейт | Остаётся в Python | Подключено |
| --- | --- | --- | --- | --- | --- | --- |
| `app.py` (748) | Запуск Qt, single-instance, admin-манифест, self-heal установки, реестр Windows | `winreg`, `ctypes`, `subprocess`, `multiprocessing` | косвенно | `zen-platform::windows` (реестр, права, instance lock) | Qt `QApplication`, установка exception hooks | Python |
| `main.py` (9) | Точка входа | — | — | — | весь файл | UI |
| `bootstrap.py` (336) | Сборка `AppContext`: менеджеры, DI | файловые пути | косвенно | `zen-supervisor` (фабрика состояния) | wiring менеджеров/виджетов | Python |
| `cli_args.py` (24) | argparse воркера tg-proxy | — | — | удаляется вместе с Python-воркером | — | Python |
| `runtime_env.py` (63) | packaged/dev root, resource root | `os`, `pathlib` | косвенно | `zen-platform` (пути установки) | чтение флагов упаковки для UI | Python |
| `window_diagnose.py` (435) | Диагностика окон Qt (dev tool) | `os` | — | — | весь файл (инструмент разработчика) | UI |
| `worker_entry.py` (32) | Запуск Python-порта tg-ws-proxy | — | — | удаляется (этап 5) | — | Python |
| `workers.py` (130) | Python-порт tg-ws-proxy | импорт вендоренного пакета | — | `tg-ws-proxy-rs` | — | Python |
| `domain/models.py` (255) | `AppPaths`, `AppSettings`, `ComponentState`, `ConfigProfile` | — | parity-тесты | `zen-core::{paths,settings}` (зеркало уже есть) | dataclass-типы для UI | Python |
| `domain/routing.py` (153) | Нормализация/валидация `routing_rules` | — | `test_routing_*` | `zen-core::routing` | типы для UI | Python |
| `domain/__init__.py` (53) | Реэкспорт моделей | — | — | — | остаётся | UI |

### 3.2 Сервисы

| Модуль | Ответственность / I/O | ОС-зависимости | Тесты | Целевой крейт | Остаётся в Python | Подключено |
| --- | --- | --- | --- | --- | --- | --- |
| `services/backend_worker.py` (1600) | Реестр ~50 действий, процесс воркера, клиент, failover | `multiprocessing`, `subprocess`, файлы | `test_backend_worker_sidecar` | `zen-supervisor::actions` + `zen-cli` | тонкий `BackendWorkerClient.submit` | Rust (частично: 10 действий) |
| `services/components.py` (3958) | `ProcessManager`: запуск/остановка движка, runtime, firewall, QUIC, пробы curl/ping, диагностическая матрица, маршрутизация | `subprocess`, `socket`, `ctypes`, `shutil`, `tempfile` | `test_command_parity`, `test_routing_integration`, `test_quic_firewall` | `zen-supervisor` (оркестрация) + `zen-platform` (процессы/firewall/пробы) + `zen-core` (argv/capture) | ничего (адаптер состояния) | Rust в sidecar-пути; Python — fallback до этапа 7 |
| `services/core_bridge.py` (661) | Мост PyO3 + fallback | `os` | `test_rust_core` | `zen-py` | тонкие обёртки без fallback | Rust + Python fallback |
| `services/settings.py` (371) | `SettingsManager`, миграции, сохранение | файлы | `test_settings_parity` | `zen-core::settings` | dataclass + вызов моста | Rust (load/save) |
| `services/storage.py` (347) | JSON-хранилище, каталоги | файлы | косвенно | `zen-platform` (fs) | ничего | Python |
| `services/files.py` (692) | Коллекции, overrides, материализация списков | файлы | `test_runtime_parity` | `zen-core::collections` | тонкий вызов моста | Rust (коллекции) |
| `services/zapret_runtime.py` (542) | Сборка активного runtime, hosts | файлы, `ctypes` | `test_runtime_parity` | `zen-core::runtime` | тонкий вызов | Rust |
| `services/strategy_parser.py` (124) | Разбор `.bat` | файлы | golden/parity | `zen-core::strategy` | тонкий вызов | Rust |
| `services/strategy_composer.py` (619) | Сборка argv маршрутов | — | `test_strategy_composer` | `zen-core::routing::compose` | типы для UI | Python |
| `services/strategy_meta.py` (38) | Заголовки бандлов | файлы | — | `zen-core::runtime` | подписи для UI | Python |
| `services/engine_args.py` (98) | `@command.args` | файлы | `test_engine_args` | `zen-core::engine_args` | — | Python |
| `services/zapret_v2_state.py` (276) | WS/game-filter режимы, порты | — | `test_youtube_strategy` | `zen-core::{command,diagnostics}` (дубли уже есть) | — | Python |
| `services/zapret_probes.py` (246) | Пробы таргетов, агрегация | `subprocess`, `shutil` | `test_smart_scan` | `zen-core::diagnostics` (оценка) + `zen-platform::probe` (curl/ping) | — | Rust (оценка), Python (запуск) |
| `services/runtime_diagnostics.py` (681) | Оркестратор диагностики/автовыбора/smart | — | `test_smart_autoselect` | `zen-supervisor::diagnostics` (готово) | — | Python — fallback до этапа 7 |
| `services/merge.py` (79) | Слияние `base_config.json` с payload включённых модов, `merge_state.json`, бэкапы | ФС | — | `zen-core::merge` + `Supervisor::rebuild_merge` (готово) | — | Python — fallback до этапа 7 |
| `services/smart_autoselect.py` (303) | Чистый алгоритм автоподбора | — | `test_smart_autoselect` | `zen-core::smart_select` (**новый**) | — | Python |
| `services/diagnostics.py` (141) | Статические проверки каталогов/компонентов/модов | файлы | — | `zen-core::diagnostics` | — | Python |
| `services/mods.py` (1479) | CRUD модов, импорт GitHub/путей, метаданные | файлы, сеть | `test_update_safety` | `zen-core::mods` + `zen-platform` | ничего | Python (Rust-парсер не подключён) |
| `services/updates.py` (1442) | Обновления приложения/паков, ассеты, sha256, zip/tar | сеть, файлы | `test_update_safety` | `zen-core::updates` + `zen-platform` (net/install) | ничего | Python (частично) |
| `services/runtime_updates.py` (479) | Обновления runtime-паков | сеть, файлы | — | `zen-core::updates` | — | Python |
| `services/update_backups.py` (272) | Резервные копии обновлений | файлы | — | `zen-core::updates` | — | Python |
| `services/update_guard.py` (337) | Startup health, rollback | файлы, процессы | `test_update_safety` | `zen-core::updates` + `zen-platform` | — | Python |
| `services/update_auto.py` (86) | Применение staged-обновления | файлы | — | `zen-cli apply-update` | — | Python |
| `services/linux_install.py` (317) | Пакетная установка, tar, relaunch | `subprocess`, `tarfile` | — | `zen-platform::linux::install` + `zen-cli` | — | удалён |
| `services/install_method.py` (483) | Определение способа установки, ассеты | `subprocess`, `platform` | — | `zen-core::install` | — | Python (часть в `zen-py`) |
| `services/github_network.py` (239) | Сетевые проверки GitHub | сеть | — | `zen-platform::net` | — | Python |
| `services/github_recovery.py` (150) | Восстановление доступа к GitHub | оркестрация | — | `zen-supervisor` | — | Python |
| `services/tg_proxy_tuner.py` (265) | Пробы bridge/DC, решение автотюна | `socket`, `ssl`, `urllib` | — | `zen-core::autotune` + `zen-platform::net` | — | Python |
| `services/tg_proxy_manager.py` (113) | Runtime/секрет прокси | `subprocess` | — | `zen-supervisor` | — | Python |
| `services/tg_supervisor.py` (100) | Клиент supervisor для tg-proxy | — | — | `zen-supervisor` | тонкий клиент | Python |
| `services/vpn_detector.py` (203) | Поиск VPN-адаптеров (netsh/PowerShell) | `subprocess` | `test_command_parity` | `zen-platform::windows` | — | Python |
| `services/privileged_daemon.py` (275) | Клиент Unix-сокета helper | `socket`, `subprocess`, `fcntl` | `test_privileged_helper` | `zen-platform::unix` | тонкий клиент | Python |
| `services/autostart.py` (236) | Автозапуск (schtasks/XDG/LaunchAgent) | `subprocess`, `ctypes` | — | `zen-platform::Autostart` | — | Python |
| `services/notifications.py` (86) | Системные уведомления | ОС-вызовы | — | `zen-platform` | — | UI |
| `services/discord_rpc.py` (102) | Discord Rich Presence | сеть/сокет | — | — | весь файл (презентация) | UI |
| `services/logging_service.py` (196) | Логи в файл | файлы | — | `zen-core::logging` (опционально) | обёртка для UI | Python |
| `services/platform_compat.py` (356) | Константы ОС, XDG-пути, `popen` | `os`, `subprocess`, `shutil` | — | `zen-platform` | только константы для UI | Python |
| `services/process_compat.py` (50) | Декодирование вывода Windows | `ctypes` | — | `zen-platform::windows` | — | Python |
| `services/profiles.py` (143) | Профили настроек (`profiles.json`) | файлы | — | `zen-core::settings::profiles` | — | Python |
| `services/merge.py` (79) | Обёртка merge runtime | файлы | — | `zen-core::runtime` | — | Python |
| `services/service_catalog.py` (105) | Каталог сервисов | — | — | `zen-core` (данные) | подписи UI | UI |
| `services/service_rules.py` (290) | Правила сервисов | — | `check_service_rules` | `zen-core::service_rules` (JSON уже экспортирован) | генератор скрипта | Python |
| `services/translation.py` (38) | i18n | файлы | — | — | весь файл | UI |
| `services/win_update_launch.py` (38) | Запуск `.cmd`-обновлений | `subprocess` | — | `zen-platform::process` | — | удалён |
| `services/rust_sidecar.py` (373) | Транспорт sidecar | `subprocess` | `test_rust_sidecar` | `zen-cli` | тонкий транспорт | Python |

### 3.3 UI (остаётся интерфейсом)

`ui/main_window.py` (19158), `ui/pages/*.py`, `ui/service_card_base.py`,
`ui/theme.py`, `ui/__init__.py`. Не изменяются, кроме транспортного адаптера
`context.backend.submit`.

### 3.4 Packaging и скрипты

| Файл | Ответственность | Целевое состояние |
| --- | --- | --- |
| `packaging/linux/zapret-zen-privileged` (удалён) | Python helper: nftables, staging, `nfqws2`, Unix-сокет, `/etc/hosts`, QUIC | заменён Rust-бинарником `zen-privileged`; путь и протокол сохранены |
| `packaging/linux/org.zapretzen.policy` | polkit-политика | без изменений (путь helper тот же) |
| `packaging/linux/zapret-zen.desktop`, `zapret-zen-launcher` | запуск GUI | без изменений |
| `packaging/aur/**` | PKGBUILD/AUR | правки только при смене состава файлов |
| `scripts/build_nfqws2.sh` | сборка движка | без изменений |
| `scripts/build_inno_installer.ps1`, `build_linux_bundle.sh`, `build_nuitka.ps1`, `build_rust_core.ps1`, `dev_run.ps1`, `signpath_stub.ps1` | сборка | добавляется `zen-privileged` в Linux-бандл |
| `scripts/check_licenses.py`, `check_service_rules.py`, `export_service_rules.py`, `generate_runtime_golden.py`, `import_netzapret_presets.py`, `package_linux.py`, `prepare_nuitka_release.py`, `sync_app_icon.py`, `take_screenshots.py` | dev-инструменты | остаются Python (не runtime) |

### 3.5 Rust-крейты: что уже есть

| Крейт / модуль | Содержимое | Состояние |
| --- | --- | --- |
| `zen-core::settings` | `AppSettings`, известные ключи, миграции, load/save | готово, подключено |
| `zen-core::paths` | `AppPaths`, XDG-раскладка | готово |
| `zen-core::collections` | Коллекции, overrides, конфликтные пары | готово, **баг runtime pack** (см. §6) |
| `zen-core::lists`, `hosts` | Merge списков, блок hosts | готово |
| `zen-core::strategy`, `command`, `dialect`, `ports`, `qnum` | Разбор `.bat`, argv, capture, Linux-диалект, порты, NFQUEUE | готово; **паритет `%~dp0`/`nfqws2`** (см. §6) |
| `zen-core::runtime` | Активный runtime, видимый merged-снапшот | готово, подключено |
| `zen-core::service_rules`, `jsonio`, `error` | Данные сервисов, Python-совместимый JSON | готово |
| `zen-core::diagnostics` | Оценка проб, агрегация, комбинации настроек, отчёты | готово (чистая часть) |
| `zen-core::autotune` | Решение автотюна tg-proxy | готово, не подключено |
| `zen-core::mods` | Индекс/валидация модов | готово, не подключено |
| `zen-core::updates`, `install` | Версии, ассеты, install method | готово, частично подключено |
| `zen-core::tg_proxy` | argv/ссылки/секрет tg-ws-proxy | готово, подключено |
| `zen-core::components` | Определения компонентов | готово |
| `zen-platform::{windows,linux,macos,unix}` | Процессы, службы, firewall, hosts, автозапуск, права, кэш | готово (macOS — каркас) |
| `zen-platform::net` | TCP-проверка, readiness | готово, **нет curl/ping** |
| `zen-supervisor::actions` | 10 действий | **неполно** (нужно ~50) |
| `zen-supervisor::supervisor` | start/stop zapret, tg-proxy, QUIC, runtime | готово |
| `zen-cli` | sidecar, `apply-update`, `--service` | готово |
| `zen-py` | ~35 функций | готово, без `smart_select` |

---

## 4. Контракт действий: что нельзя менять

Действия и форматы — публичный контракт UI (`services/backend_worker.py`,
`ui/main_window.py`). Переносятся **без переименований**:

```
toggle_master_runtime, load_startup_snapshot, load_components_payload,
start_enabled_components, start_component, stop_component,
prepare_general_autotest_runtime, restore_general_autotest_runtime,
apply_settings, set_youtube_ws_mode, select_general, set_selected_services,
toggle_component_enabled, toggle_component_autostart,
toggle_mod, install_mod, remove_mod, create_mod, update_mod_metadata,
load_mod_editor, read_mod_file, write_mod_file, delete_mod_file,
import_mod_from_github, import_mod_from_paths, import_mod_from_path,
move_mod, set_mod_emoji, restart_zapret_if_running,
add_collection_values, remove_collection_value, reset_user_overrides,
load_files_payload, write_file_text, rebuild_merge_runtime,
apply_system_hosts, load_system_hosts, set_favorite_generals,
set_general_autotest_done, run_general_diagnostics,
run_general_diagnostic_single, run_general_diagnostic_batch,
run_settings_diagnostics, run_smart_autoselect,
update_zapret_runtime, update_tg_ws_proxy_runtime, run_tg_proxy_tuning,
set_tg_proxy_tuning_done, check_component_updates, check_mod_updates,
silent_update_mods, shutdown
```

Формат запроса/ответа (`zen-supervisor::protocol`):

```json
{"id":"<hex>","action":"<name>","payload":{...}}
{"id":"<hex>","action":"<name>","ok":true,"payload":{...}}
{"id":"<hex>","action":"<name>","ok":true,"kind":"progress","payload":{...}}
{"id":"<hex>","action":"<name>","ok":false,"error":"...","source":"zapret|mods|settings|files|tg-ws-proxy|backend"}
```

Неизвестное действие **не** должно молча возвращать `{}`: пока реестр не
покрывает действие, sidecar не включается (этап 3). `action_source` уже
реализован в `zen-core`/`zen-py`.

### Остаток: self-update приложения

Перенос выполнять слоями, сохраняя Windows/Linux-поведение:

1. `app_update_context` — метод установки, `target_arch`, `pkexec`,
   `block_reason`, `aur_package`, `package_manager_hint` на базе
   `zen-core::install`.
2. `check_app_update` — GitHub/SourceForge/Codeberg + Atom-fallback, кэш
   `app_update_check.json`; вся разборка уже есть в `zen-core::updates`.
3. `prepare_app_update` / `prepare_local_update` — скачивание, sha256,
   распаковка `zen-platform::archive`, `resolve_payload_root`.
4. `stage/consume/discard_prepared_update` — staging-каталог и манифест.
5. `launch_app_update` — Linux: команды пакетного менеджера из
   `zen-core::install`; Windows: PowerShell-апдейтер и backup/restore
   (`update_guard`/`update_backups`) как отдельный Rust-модуль.
6. UI: заменить `context.updates.*` на backend-callbacks, визуал не менять.

#### План переноса self-update (рабочий, по коммитам)

Ветка `feat/update-migration-and-mirrors`. Код — после этого плана, каждый
шаг — атомарный коммит с зелёными `cargo test` и Python-набором.

| Шаг | Что переносится | Куда | Тесты |
| --- | --- | --- | --- |
| 1 | Классификация установки и `app_update_context` (method/arch/elevation/block_reason/aur) | `zen-core::install` (уже есть) + supervisor action `app_update_context` | parity с `detect_install_context` |
| 2 | Реестр зеркал: парсинг/валидация/merge/хэш | `zen-core::mirrors` | unit: unchanged/changed/broken/unknown-kind/offline/cache |
| 3 | Загрузка `update_mirrors.json`, кэш, фоновый refresh | `zen-platform::http` + supervisor `refresh_update_mirrors` | cache fallback, no notifications |
| 4 | `check_app_update`: GitHub/SourceForge/Codeberg/Atom, кэш, TTL, `force`, ветка | `zen-core::updates` + supervisor action | compose/cache/fallback, порядок зеркал |
| 5 | `prepare_app_update`/`prepare_local_update`: download, sha256, zip/tar, payload root | `zen-platform::archive`/`http` + supervisor actions | integrity, unsafe path, payload root |
| 6 | staging: `stage/staged/consume/discard` | `zen-core::updates` + `zen-platform` fs | манифест, атомарная запись, discard |
| 7 | `launch_app_update`: Linux package/tar, Windows PS + backup/restore | `zen-platform::{linux,windows}` + `zen-supervisor::app_update` | команды, фазы guard, backup JSON |
| 8 | `update_guard`/`update_backups` | `zen-supervisor::app_update` (сохранить имена файлов и JSON) | state-machine, backup layout |
| 9 | UI: `context.updates.*` → backend-callbacks | `ui/main_window.py`, `bootstrap.py` | UI-тесты, визуал не меняется |
| 10 | Удалить Python-модули и обновить guard-allowlist | `services/{updates,install_method,update_guard,update_backups,github_network}.py` | guard |

Текущий статус ветки: шаги 1–10 плана выполнены. Self-update целиком живёт в
`zen-supervisor`; UI сохраняет синхронный API, потому что Python-слой стал
тонким адаптером над PyO3-мостом `zapret_zen_core` (это выбранный вариант
шага 9 вместо перевода окна на асинхронные callbacks — визуал и порядок
вызовов не меняются). `services/updates.py`, `services/update_guard.py` и
`services/update_backups.py` больше не содержат сети, проверки SHA-256,
распаковки, staging, state-machine и PowerShell-шаблонов; `linux_install.py` и
`win_update_launch.py` удалены. Те же операции доступны sidecar'у как actions
(`app_update_context`, `check_app_update`, `refresh_update_mirrors`,
`prepare_*`, `stage/staged/consume/discard_staged_update`,
`launch_app_update`, `record_installed_build_stamp`,
`evaluate_startup_update_state`, `confirm_launch_healthy`,
`start_manual_rollback`, `create_update_backup`, `list_update_backups`,
`get_update_backup`, `prune_update_backups`, `estimate_update_backups_size`,
`restore_update_backup`).

Ключевые инварианты:

- Форматы `app_update_check.json`, `pending_update.json`,
  `update_state.json` и `backup.json` не меняются.
- Сеть — только `zen-platform::http` (`curl`); парсинг — только в `zen-core`.
- Фоновые проверки и refresh зеркал не показывают модальных окон и не
  блокируют старт UI.
- Список зеркал влияет только на *откуда* скачивать; sha256 и checksum
  берутся из релиза/`SHA256SUMS.txt` и не могут быть подменены реестром.

#### Динамический реестр зеркал

- `update_mirrors.json` в корне репозитория (schema 1): GitHub, SourceForge,
  Codeberg.
- При старте фоновый `refresh_update_mirrors` скачивает
  `raw.githubusercontent.com/peshk0v/Zapret-Zen/main/update_mirrors.json`
  (резерв — jsDelivr), сравнивает sha256 с `cache/update_mirrors_cache.json`;
  изменившийся валидный файл сохраняется атомарно.
- Валидация: только HTTPS, только `github|sourceforge|codeberg`, лимит
  размера, запрет localhost/`file://`; неизвестный `kind` пропускается с
  debug-логом, остальные зеркала продолжают работать.
- Порядок опроса: включённые зеркала из файла, затем встроенные fallback;
  ошибка одного зеркала не мешает остальным, таймауты короткие.
- Недоступный/битый файл — молча работаем с кэшем, затем со встроенным
  списком; пользователю ничего не показывается.

---

## 5. Этапы миграции

### Этап 1. Чистая логика: `smart_autoselect` → `zen-core`

- Новый `crates/zen-core/src/smart_select.rs`: `normalize_domain`,
  `is_routable_domain`, `StrategyScan`, `SmartRoute`, `SmartSelection`,
  `select_smart`, `to_routing_rules`.
- Unit-тесты переносятся из `tests/test_smart_autoselect.py` (нормализация,
  base-pick, greedy cover, тай-брейки, отмена, дубликаты, NaN/отрицательные
  задержки, стабильность).
- `zen-py::smart_select_json(scans_json, domains_json, cancelled)`.
- `services/smart_autoselect.py` делегирует в мост; Python-классы остаются
  совместимыми обёртками.
- `runtime_diagnostics.run_smart_autoselect` (Python-fallback) продолжает
  оркестрировать пробы, но решение принимает Rust. В sidecar-пути пробы и
  оркестрацию выполняет `zen-supervisor::diagnostics`.
- Приёмка: `cargo test -p zen-core smart_select`, паритетный Python-тест
  (Rust vs Python на одном входе), существующие UI-тесты.

### Этап 2. Диагностика и пробы

- `zen-platform::probe`: запуск `curl`/`ping` с таймаутами и разбором
  (`%{http_code} %{time_total}`, локализованный ping, `time<1ms` → 0.5 мс).
- `zen-supervisor::diagnostics`: одиночный/пакетный прогон, матрица
  «стратегия × домен», отмена по `cancel_path`, восстановление снапшота
  настроек, YouTube WS-сессия.
- Python `components._check_target*`, `_curl_probe`, `_ping_target_measured`,
  `zapret_probes.probe_target`, `runtime_diagnostics` сводятся к вызовам
  supervisor. `curl`/`ping` в Python запрещены guard-тестом.

### Этап 3. Транспорт воркера

**Сделано:**

- `list_actions` возвращает реальный список обработчиков и версию протокола;
  `RustSidecarTransport.supported_actions` выполняет handshake при старте, а
  `BackendWorkerClient` отправляет в sidecar только поддерживаемые действия и
  временно оставляет остальные Python-воркеру (маршрутизация удаляется вместе с
  fallback на этапе 7). Sidecar без `list_actions` считается непригодным.
- Диагностика целиком в Rust: `run_general_diagnostics`,
  `run_general_diagnostic_single`, `run_general_diagnostic_batch`,
  `run_settings_diagnostics`, `run_smart_autoselect`. Пробы идут через
  `zen-platform::probe` на пуле из 8 потоков, отмена — по `cancel_path`,
  настройки восстанавливаются снапшотом, YouTube WS-режим фиксируется на
  прогон (`begin_youtube_ws_session`). `target_results` с задержками входит в
  агрегат, поэтому smart-матрица строится из того же результата.
- Файловый браузер и редактор модов: `load_files_payload`, `create_mod`,
  `update_mod_metadata`, `load_mod_editor`, `read/write/delete_mod_file`,
  `move_mod`, `set_mod_emoji`, `remove_mod`, `toggle_mod` (локальные моды и
  записи индекса без скачивания). Установка/импорт из GitHub, проверка и
  обновление модов пока остаются в Python: для них нужен HTTP-клиент и
  zip-распаковка в Rust. Следующий шаг — `zen-platform::http` поверх системного
  `curl` (он уже требуется диагностике) и распаковка zip на `flate2`
  (крейт уже в lock-файле), после чего переносятся `install_mod`,
  `import_mod_from_*`, `check_*_updates`, `silent_update_mods`,
  `update_zapret_runtime`, `update_tg_ws_proxy_runtime` и `run_tg_proxy_tuning`.
- В Rust уже работают: `ping`, `core_version`, `list_actions`,
  `load_components_payload`, `select_general`, `set_favorite_generals`,
  `set_general_autotest_done`, `set_youtube_ws_mode`,
  `apply_youtube_ws_mode` (алиас), `restart_zapret_if_running`,
  `toggle_master_runtime`, `start_enabled_components`, `start_component`,
  `stop_component`, `list_components`, `settings_get`,
  `ensure_quic_firewall_state`, `add_collection_values`,
  `remove_collection_value`, `reset_user_overrides`, `apply_system_hosts`,
  `load_system_hosts`, `toggle_component_autostart`, `load_startup_snapshot`,
  `rebuild_merge_runtime`, `write_file_text`, `apply_settings`.
- `zen-core::routing` — полный порт `domain/routing.py` и
  `strategy_composer.py` (`normalize_rules`, `validate_rules`,
  `compose_with_report`, `strategy_sections`), экспорт
  `compose_routing_json`; `strategy_composer` делегирует. `start_zapret`
  собирает маршруты до базовых профилей, объединяет capture-порты и уважает
  `diagnostic_override`.
- `apply_settings` переносит обновление настроек, перезапуск zapret/tg-ws-proxy,
  QUIC и rebuild runtime. Смена DNS-настроек при запущенном `dns-manager`
  возвращает явную ошибку: DNS-менеджер ещё не перенесён.
- `load_startup_snapshot` теперь отдаёт mods-payload: авторегистрация модов с
  диска, нормализованный индекс из `cache/mods_index.json` и
  `pending_mod_welcome`. Остальные действия модов/обновлений (установка,
  импорт, сеть) пока остаются на Python.

- Все действия из §4 реализуются в `zen-supervisor::actions` поверх
  `Supervisor`.
- `backend_worker.py` сокращается до `BackendWorkerClient.submit/cancel/stop`
  и адаптера сигналов Qt; Python-воркер (`_worker_main`, `_run_action`)
  удаляется.
- `sidecar` включается всегда, когда бинарник доступен; отсутствие — явная
  ошибка. Failover на Python удаляется.
- Приёмка: `test_backend_worker_sidecar` на полном наборе действий; smoke
  `load_startup_snapshot → start_component → stop_component`.

### Этап 4. Привилегированный helper — выполнено

- Новый крейт-бинарник `crates/zen-privileged` (Linux): подкоманды
  `run`, `stop`, `status`, `write-hosts`, `quic`, `serve-privileged`,
  `self-test`.
- Сохраняются: путь установки, имена подкоманд, JSON-протокол сокета,
  `SO_PEERCRED`, права `0600`, staging в `/var/cache/zapret-zen`,
  `nfqws2`-only, снятие правил при выходе, parent-pid watchdog.
- `packaging/linux/zapret-zen-privileged` удалён; `build_linux_bundle.sh`,
  `package_linux.py` и AUR-`PKGBUILD` собирают и ставят
  `core-rs/target/release/zapret-zen-privileged` по прежнему пути.
  Polkit-политика не меняется.
- `platform_compat.find_privileged_helper` ищет бинарник в
  `core-rs/target/{release,debug}` при запуске из исходников.
- Приёмка: `tests/test_privileged_helper.py` (self-test, polkit, упаковка),
  `cargo test -p zen-privileged`, ручной root-прогон
  `docs/linux-nfqws2.md`.

### Этап 5. tg-ws-proxy

- `ProcessManager`/supervisor запускают только `tg-ws-proxy-rs`.
- `workers.py`, `worker_entry.py`, `cli_args.py` удаляются.
- Вендоренный `runtime/tg-ws-proxy/` не трогается.
- Приёмка: loopback-тест `tg://`-ссылки, отсутствие сирот, `tg_supervisor`.

### Этап 6. Моды, обновления, установка, runtime

- Подключить `zen-core::{mods,updates,install}` к действиям; файловые
  операции — через `zen-platform`.
- `update_guard`/`update_backups`/`update_auto` → `zen-cli apply-update` и
  supervisor.
- `linux_install`/`install_method` → `zen-platform::linux::install`.
- Приёмка: `test_update_safety`, `test_install_method`.

### Этап 7. Удаление Python fallback

- Удалить `ZAPRET_ZEN_CORE`, `RUST_VALUE`, `enabled()`-ветвления и
  `_python_*` реализации в `core_bridge.py`.
- `core_bridge` бросает `RuntimeError` с инструкцией
  `maturin develop --release --manifest-path core-rs/crates/zen-py/Cargo.toml`.
- Удалить Python-реализации из `settings.py`, `files.py`,
  `zapret_runtime.py`, `strategy_parser.py`, `zapret_v2_state.py`,
  `smart_autoselect.py` (остаются тонкие обёртки).
- Приёмка: полный набор Python-тестов с собранным модулем; тест «без модуля
  — понятная ошибка».

### Этап 8. Архитектурный guard

- `tests/test_python_layer_guard.py`: AST-проверка `src/zapret_zen/services/`
  на запрещённые импорты (`subprocess`, `socket`, `ssl`, `urllib`, `httpx`,
  `http.client`, `ctypes`, `winreg`, `tarfile`, `zipfile`, `shutil.rmtree`)
  вне allowlist адаптеров.
- Запрет на `parse_strategy`, `compose_command`, `argv`-сборку и чтение
  `settings.json` в `services/*`.
- CI: guard в `core-linux` и в общем Python-джобе.

---

## 6. Дефекты паритета (исправлено)

### 6.1 `exclude_domains`: лишний `base-excluded.com` — исправлено

`tests/test_runtime_parity.py::CollectionParityTests` — воспроизведено на
Linux с собранным модулем.

Причина: `zen-core::collections` жёстко использует
`runtime/zapret-discord-youtube/lists`, а Python — `platform.RUNTIME_PACK`
(`zapret2-linux` на Linux). На Linux Python не читает Windows-пак, Rust
читает, поэтому в `exclude_domains` попадает лишний `base-excluded.com`.

Исправление (коммит `9ae76b4`): `runtime_pack` передаётся в JSON путей
(аддитивное поле, обратная совместимость сохраняется), используется в
`collection_source_paths` и `read_layered_base_without_merged_runtime`.
`core_bridge.serialize_paths` добавляет `runtime_pack` из
`platform_compat.RUNTIME_PACK`.

### 6.2 `general.bat` / VPN: argv и capture — исправлено

`tests/test_command_parity.py` (Windows-only ветки). Статический разбор
выявил реальные расхождения парсера, не зависящие от ОС:

1. Python раскрывает `%~dp0` и `%~n0` (`_VAR_RE`), Rust — только `%NAME%`
   с закрывающим `%`. Любая стратегия, где argv содержит `%~dp0...`,
   расходится.
2. Python `find_strategy_argv` принимает и `winws2.exe`, и `nfqws2`; Rust —
   только `winws2.exe`.
3. `expand_variables` в Rust не раскрывает переменные без закрывающего `%`.

Исправление (коммит `9ae76b4`): `%~dp0`/`%~n0` и общий `%NAME%` реализованы
в `zen-core::strategy`, парсер принимает `winws2.exe` и `nfqws2`.
Host-independent тесты (`StrategyExpansionParityTests`) сверяют Rust с
Python на синтетических строках и на реальном
`strategies/zapret/general.bat`; Linux-диалект и VPN raw part проходят в
`tests/test_command_parity.py`. Для VPN структура argv совпадает:
`--ipset-exclude` → `--wf-raw-part`, исключение UDP-портов — до раннего
выхода.

---

## 7. Риски и меры

| Риск | Влияние | Мера |
| --- | --- | --- |
| Дрейф имён действий/payload | UI ломается молча | контракт §4, parity-тест на каждое действие, sidecar включается только при полном покрытии |
| Скрытые Python fallback | баги маскируются, две реализации расходятся | этап 7, guard-тест, явные ошибки |
| Windows-код не воспроизводится на Linux CI | паритет ломается незаметно | host-independent тесты диалектов, фикстуры, Windows-джоб CI |
| Форматы файлов | потеря настроек/списков | байтовый паритет, `test_settings_parity`, `test_runtime_parity` |
| Привилегированный helper | потеря прав/безопасность | сохранить путь/polkit/протокол, `nfqws2`-only, `SO_PEERCRED`, тест |
| Вендоренный tg-ws-proxy | случайная правка | «не изменять» в правилах, ревью diff |
| macOS без движка | ложные обещания | engine-гейт, `Unsupported`, тесты на `macos-latest` |
| PyO3/abi3 и Python 3.11+ | сборочные расхождения | `abi3-py311`, maturin, тест импорта |
| Большой `components.py` | риск регрессии при удалении | переносить по действиям, оба набора тестов после каждого шага |
| Отмена диагностики | зависшие процессы | `cancel_path`, Drop-guard, тесты отмены |

---

## 8. Проверка после каждого этапа

```bash
cd core-rs
cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace

cd ..
.venv/bin/python -m unittest discover -s tests -p 'test_*.py'
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests.test_routing_ui tests.test_smart_autoselect_ui

VIRTUAL_ENV=$PWD/.venv .venv/bin/maturin develop --release \
  --manifest-path core-rs/crates/zen-py/Cargo.toml
cargo build --release -p zen-core-cli --manifest-path core-rs/Cargo.toml
ZAPRET2_REF=v1.0.8 bash scripts/build_nfqws2.sh
```

Каждый этап — отдельный атомарный коммит с тестами; запрещено оставлять
ветку в состоянии, где `cargo test` или Python-набор красные.

---

## 9. Порядок и зависимости

```
1 smart_select ──► 2 diagnostics/probes ──► 3 worker actions ──► 7 no fallback ──► 8 guard
                        │                        │
                        └──► 4 privileged helper ┘
                        └──► 5 tg-ws-proxy-rs
                        └──► 6 mods/updates/install
```

Этапы 4–6 можно вести параллельно после 2; этап 7 — только после 1–6 и
зелёных parity-тестов.
