# Промпты для этапов миграции ядра на Rust

Каждый блок рассчитан на **чистую сессию** ИИ-агента: скопируй его целиком.
Блоки пронумерованы по этапам из `docs/rust-core-migration.md`. Этап 1 уже
применён в ветке — его промпт оставлен, чтобы каркас можно было воспроизвести или
дополнить.

---

## Этап 1. Каркас и мост Python ↔ Rust

```text
Ты работаешь в репозитории Zapret-Zen (ветка feat/rust-core-migration уже создана,
не создавай новую и не переключайся). Прочитай core-rs/BUILD.md и
docs/rust-core-migration.md перед началом.

КОНТЕКСТ
- Zapret-Zen — десктопное приложение: UI на Python/PySide6 остаётся, ядро
  постепенно переписывается на Rust. Windows сейчас, Linux в перспективе.
- В core-rs/ уже есть workspace: zen-core (домен без ОС), zen-platform (трейты +
  windows/unix), zen-supervisor (реестр действий), zen-cli (sidecar
  zapret-zen-core), zen-py (PyO3-модуль zapret_zen_core).
- Контракт UI с ядром: context.backend.submit(action, payload)
  (src/zapret_zen/ui/main_window.py), действия и JSON-форматы —
  src/zapret_zen/services/backend_worker.py. Имена действий и форматы файлов в
  data/ менять нельзя.
- WinAPI, реестр, .bat, taskkill, sc, netsh, PowerShell и Windows-пути допустимы
  ТОЛЬКО в crates/zen-platform. zen-core и zen-supervisor должны собираться без
  ОС-специфики.
- runtime/tg-ws-proxy/ — вендоренный Python-прокси, не редактируй его.
- ui/main_window.py не трогай.

ЗАДАЧА
1. Проверь, что каркас собирается: cargo fmt --all --check, cargo clippy
   --workspace --all-targets -- -D warnings, cargo test --workspace (из core-rs/).
   Почини, если что-то сломано, не меняя архитектуру.
2. Добавь src/zapret_zen/services/core_bridge.py: ленивый импорт
   zapret_zen_core, функции available(), version(), parse_strategy(text, vars),
   merge_lists(...), normalize_domain(value), normalize_ip(value),
   subtract_port_ranges(value, excluded), exclude_udp_ports(args, excluded),
   apply_hosts_block(content, entries), action_source(action),
   default_settings(). При отсутствии модуля available() возвращает False, а
   обёртки возвращают None или вызывают переданный fallback — ImportError наружу
   не пробрасывается.
3. Переведи src/zapret_zen/services/strategy_parser.py на делегирование:
   parse_strategy_text сначала пробует Rust и при None/недоступности падает на
   текущую Python-реализацию. Возвращаемый тип (StrategyCommand) не меняется.
4. Добавь scripts/build_rust_core.ps1: сборка
   cargo build --release -p zapret-zen-core-py --features extension-module,
   копирование target\release\zapret_zen_core.dll в
   .venv\Lib\site-packages\zapret_zen_core.pyd, затем проверка импорта и печать
   версии. Скрипт должен падать с понятной ошибкой, если venv не найден.
5. Проверь/дополни tests/test_rust_core.py: тесты пропускаются, если модуль не
   собран, и сверяют поведение Rust с Python (стратегия, слияние списков,
   нормализация домена, диапазоны портов, набор ключей настроек, action_source).
6. Флаг включения на этом этапе — переменная окружения ZAPRET_ZEN_CORE
   (значение "rust" разрешает Rust-путь). Схему settings.json не меняй.

КРИТЕРИИ ПРИЁМКИ
- cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace — без ошибок.
- powershell -File scripts/build_rust_core.ps1 — модуль установлен.
- .venv\Scripts\python.exe tests\test_rust_core.py — все тесты OK.
- .venv\Scripts\python.exe -c "from zapret_zen.services import core_bridge; print(core_bridge.available(), core_bridge.version())" — импорт работает и без собранного модуля (available() == False).
- cd core-rs; cargo run -p zen-core-cli -- --self-test --portable --install-root . — печатает JSON с версией.

GIT
После успешных проверок сделай один осмысленный коммит в ветке
feat/rust-core-migration, например:
  feat(core): wire native zapret_zen_core bridge with Python fallback
В коммит не включай target/, .pyd, временные файлы. Не пушь без просьбы.
```

---

## Этап 2. Настройки и хранилище: полный parity

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (уже
создана; не создавай новую). Прочитай docs/rust-core-migration.md,
core-rs/BUILD.md и src/zapret_zen/services/settings.py целиком.

КОНТЕКСТ
- UI на Python/PySide6 остаётся; ядро переносится в Rust (core-rs/). Windows
  сейчас, Linux в перспективе.
- WinAPI, реестр, .bat, taskkill, sc, netsh, PowerShell — только в
  crates/zen-platform. Логика настроек ОС не касается.
- data/settings.json — общий файл: его пишет и Python-UI, и (после этапа) Rust.
  Формат, имена ключей и типы менять нельзя. Неизвестные ключи Python отбрасывает;
  Rust обязан вести себя так же.
- Python-поведение — эталон: SettingsManager.load() (services/settings.py:38),
  включая миграции тем, языка, режимов ipset/game filter, youtube_ws_mode,
  зажим update_backup_keep_count, восстановление tg_proxy_dc_ip, миграции
  selected_service_ids (steam→clouds, twitch→fortnite) и форсирование режимов для
  fortnite.
- runtime/tg-ws-proxy/ и ui/main_window.py не трогай.

ЗАДАЧА
1. Доведи crates/zen-core/src/settings.rs до полного parity со
   SettingsManager.load():
   - миграция component_selection_initialized из data/components.json
     (enabled_component_ids / autostart_component_ids);
   - миграции theme: midnight, light_blue/light blue, night/dark, oled → theme +
     accent_color по правилам Python;
   - язык: если ключа нет, Rust не выдумывает значение, а оставляет "en" и
     помечает файл как изменённый только по другим правилам; определение языка ОС
     остаётся в Python;
   - маппинг selected_service_ids и правила fortnite (ipset=any, game=tcpudp);
   - бэкап повреждённого settings.json рядом с файлом (как _backup_invalid_json).
2. Добавь в zen-py: settings_load_json(path) -> str и
   settings_save_json(path, json) -> str (возвращает предупреждения). Ошибки —
   через ValueError с текстом, без паник.
3. В src/zapret_zen/services/settings.py сделай делегирование: при
   ZAPRET_ZEN_CORE=rust и доступном модуле load()/save() идут через Rust, но
   публичный API SettingsManager (get/update/save/reload, on_save callbacks)
   сохраняется. При любой ошибке Rust — откат на Python и запись в лог.
4. Фикстуры: core-rs/crates/zen-core/tests/fixtures/settings/*.json — минимум
   пять случаев (пустой файл, старый theme=midnight, битые типы, лишние ключи,
   полный валидный файл). Тесты — в
   core-rs/crates/zen-core/tests/settings_parity.rs.
5. Добавь tests/test_settings_parity.py: для каждого фикстура сравнивает
   результат Python SettingsManager.load() с Rust settings_load_json (dataclass
   asdict против JSON), включая отсутствие лишних ключей.

КРИТЕРИИ ПРИЁМКИ
- cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
- .venv\Scripts\python.exe tests\test_settings_parity.py — OK.
- .venv\Scripts\python.exe tests\test_rust_core.py — OK (не сломан этап 1).
- Ручная проверка: скопируй свой data/settings.json, запусти загрузку через Rust,
  сравни файл до/после — меняются только нормализованные ключи.

GIT
Один коммит, например:
  feat(core): port settings migrations to Rust with parity fixtures
```

---

## Этап 3. Сборка runtime, списки и коллекции

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Сначала прочитай: docs/rust-core-migration.md, core-rs/BUILD.md,
src/zapret_zen/services/zapret_runtime.py, src/zapret_zen/services/files.py,
src/zapret_zen/services/service_rules.py, src/zapret_zen/services/service_catalog.py.

КОНТЕКСТ
- Python UI остаётся; ядро переносится в Rust (core-rs/). Windows сейчас, Linux
  в перспективе.
- ОС-специфика (WinAPI, реестр, .bat, taskkill, sc, netsh, PowerShell) — только в
  crates/zen-platform. Копирование файлов и работа с путями — обычный std::fs,
  это допустимо в zen-core.
- Форматы data/*.json и txt-списков — публичный контракт, менять нельзя.
- runtime/tg-ws-proxy/ и ui/main_window.py не трогай.
- Эталон поведения: ZapretRuntimeBuilder.prepare_active_zapret_runtime
  (zapret_runtime.py:79), _merge_with_conflict_resolution (:156),
  _apply_user_collection_overrides (:185), _apply_selected_service_rules (:209),
  FilesManager (files.py:14) и rebuild_materialized_collections (:427).

ЗАДАЧА
1. Добавь в zen-core модули runtime.rs и collections.rs, реализующие:
   - выбор базового runtime и наложение включённых бандлов из
     data/installed_mods.json (source_type == "zapret_bundle", enabled == true);
   - копирование bin/lua/utils, копирование выбранного general-скрипта;
   - слияние lists/*.txt с конфликтной таблицей (уже есть в lists.rs);
   - применение сервисных правил: list_general/list_exclude/list_google/
     ipset_all/ipset_exclude, extra_lists, extra_list_files, hosts;
   - пользовательские overrides из data/file_overrides.json;
   - материализацию merged_runtime/zapret и очистку лишних _active_* каталогов;
   - сбор hosts-записей из модов и выбранных сервисов (без записи в системный
     hosts — это делает zen-platform).
2. Вынеси данные правил: scripts/export_service_rules.py генерирует
   core-rs/data/service_rules.json из services/service_rules.py (id, списки,
   hosts, zapret2_args, extra_lists). Rust загружает файл через include_str! и
   парсит в ServiceRule. Тест сверяет, что множество id совпадает с
   SERVICE_PRESET_IDS из Python (через отдельный Python-скрипт проверки).
3. Экспортируй в zen-py: prepare_runtime(paths_json, settings_json) -> str
   (JSON-план и результат), read_collection(paths_json, kind) -> list[str],
   write_collection(...), rebuild_materialized_collections(paths_json).
4. Сделай Python-фасад: при ZAPRET_ZEN_CORE=rust методы
   ZapretRuntimeBuilder.prepare_active_zapret_runtime и
   FilesManager.read_collection/write_collection/add_collection_values/
   remove_collection_value/rebuild_materialized_collections делегируют в Rust;
   Python-реализация остаётся как fallback.
5. Тесты: синтетическое дерево runtime в
   core-rs/crates/zen-core/tests/fixtures/runtime/ (base + два бандла, списки с
   конфликтами, hosts), golden-тесты результата. Добавь
   tests/test_runtime_parity.py: собирает то же дерево Python-билдером и
   Rust-функцией, сравнивает содержимое всех *.txt и hosts построчно.

КРИТЕРИИ ПРИЁМКИ
- cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
- .venv\Scripts\python.exe tests\test_runtime_parity.py — OK.
- .venv\Scripts\python.exe tests\test_rust_core.py и tests\test_settings_parity.py — OK.
- На реальном дереве runtime (не в git) подготовка runtime через Rust даёт тот же
  набор файлов и строк, что Python-путь; расхождения перечислены в отчёте.

GIT
Один коммит, например:
  feat(core): implement zapret runtime builder and list collections in Rust
```

---

## Этап 4. Стратегии, переменные и аргументы запуска

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Прочитай docs/rust-core-migration.md, core-rs/BUILD.md,
src/zapret_zen/services/strategy_parser.py, src/zapret_zen/services/components.py
(участки _extract_zapret2_command, _strategy_variables,
_apply_vpn_priority_to_command, _exclude_udp_ports_from_command,
_apply_selected_service_command_extensions), src/zapret_zen/services/zapret_v2_state.py.

КОНТЕКСТ
- Python UI остаётся; ядро переносится в Rust (core-rs/). Windows сейчас, Linux
  в перспективе.
- ОС-специфика — только в crates/zen-platform. Формирование argv — чистая логика,
  ей место в zen-core.
- Ядро обхода — zapret2 (winws2.exe). v1 (winws.exe) не поддерживается.
- runtime/tg-ws-proxy/ и ui/main_window.py не трогай.

ЗАДАЧА
1. В zen-core добавь command.rs: сборка полного argv для winws2.
   - Переменные: %~dp0, %CD%, %BIN%, %LISTS%, %LUA%, %GameFilter%,
     %GameFilterTCP%, %GameFilterUDP%, %YoutubeWSOptions%, %YoutubeWSProfile%
     (правила — _strategy_variables).
   - Значения game filter берутся из utils/game_filter.enabled с учётом
     settings.zapret_game_filter_mode и форсирования для fortnite.
   - Режим Youtube WS: utils/youtube_ws.enabled, значения disabled/ws-fake/
     ws-disorder/ws-disorder2 (zapret_v2_state.py).
   - Дополнение аргументов сервисными правилами: zapret2_args с подстановкой
     {lists} (см. service_rules.rs).
   - VPN-приоритет: --wf-raw-part="(ifIdx != N and subIfIdx != N) ..." по
     индексам адаптеров, --ipset-exclude=<lists>/ipset-vpn-exclude.txt по
     удалённым IP, вычитание UDP-портов из --wf-udp-out= / --wf-udp= /
     --filter-udp= (ports.rs уже готов).
   - Определение переменных окружения не требуется; вход — JSON с путями и
     настройками.
2. Экспортируй в zen-py: compose_command(paths_json, settings_json,
   script_name, vpn_context_json) -> str (JSON: argv, executable, warnings).
3. Python-фасад: ProcessManager._extract_zapret2_command и
   _apply_selected_service_command_extensions используют Rust при
   ZAPRET_ZEN_CORE=rust, с fallback на текущий код. Поведение при ошибке —
   прежнее (лог + пустой список/исходная команда).
4. Тесты: фикстуры general-скриптов (с продолжением строки через ^, кавычками,
   комментариями, отсутствующей строкой winws2), табличные тесты на каждую
   переменную, на fortnite-форсирование, на youtube-режимы и на вычитание портов.
   Добавь tests/test_command_parity.py — сравнение argv Python и Rust на
   фикстурах.

КРИТЕРИИ ПРИЁМКИ
- cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
- .venv\Scripts\python.exe tests\test_command_parity.py — OK.
- Предыдущие тесты (test_rust_core, test_settings_parity, test_runtime_parity) — OK.
- Ручная проверка: для реального general.bat из runtime argv совпадает с тем, что
  печатает Python-путь (можно сравнить JSON-дампы).

GIT
Один коммит, например:
  feat(core): compose winws2 command line in Rust with parity tests
```

---

## Этап 5. Супервизор процессов и платформенный слой (Windows)

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Прочитай docs/rust-core-migration.md, core-rs/BUILD.md,
src/zapret_zen/services/components.py (ProcessManager целиком, особенно
_WindowsJob, _start_zapret, _force_stop_zapret_runtime,
_cleanup_zapret_driver_services, set_quic_blocked) и crates/zen-platform/.

КОНТЕКСТ
- Python UI остаётся; ядро переносится в Rust. Windows — основная платформа,
  Linux должен собираться и не ломаться.
- Вся ОС-специфика — только в crates/zen-platform. zen-core и zen-supervisor не
  содержат cfg(target_os).
- Дочерние процессы обязаны умирать вместе с ядром: сейчас это Job Object с
  KILL_ON_JOB_CLOSE (components.py:118). Поведение сохранить.
- Состояния компонентов и имена действий — контракт с UI
  (services/backend_worker.py). runtime/tg-ws-proxy/ и ui/main_window.py не трогай.

ЗАДАЧА
1. zen-platform/windows.rs: добавь Job Object через windows-sys
   (Win32_System_JobObjects, Win32_Foundation; зависимость — target-specific).
   spawn назначает процесс в job, terminate убивает дерево, is_alive проверяет
   try_wait, затем tasklist.
2. zen-supervisor/supervisor.rs: реализуй запуск zapret:
   - подготовка runtime (этап 3) и команда (этап 4);
   - spawn winws2 с cwd=bin, логом в logs/zapret.log;
   - ожидание готовности: 24 попытки по 250 мс, критерий — процесс жив
     (аналог _zapret_process_running);
   - разбор последних строк лога для человекочитаемой ошибки (winws2 did not
     start / admin required / exited immediately);
   - запись .driver_path_in_use и трекинг служб WinDivert;
   - stop: terminate, taskkill образа winws2.exe и устаревшего winws.exe,
     очистка служб драйвера, удаление активного runtime-каталога;
   - set_quic_blocked через трейт Firewall (netsh), ensure_quic_firewall_state.
3. Добавь действия в реестр: start_component (zapret), stop_component,
   apply_youtube_ws_mode (перезапись utils/youtube_ws.enabled в активном и
   видимом runtime без полного перезапуска), ensure_quic_firewall_state.
   calc-прогресс: отправляй {"zapret_restart": true} перед перезапуском, как
   Python (_emit_zapret_restart_progress).
4. Linux: реализации служб/firewall оставь Unsupported с явным текстом; процессные
   методы должны работать (process group, kill).
5. Тесты: юнит-тесты на state machine с фиктивным ProcessControl; интеграционный
   тест (cfg(windows)) — запустить долгоживущий дочерний процесс
   (cmd /c ping -n 30 127.0.0.1), проверить is_alive, terminate, отсутствие
   процесса после остановки. Ручной сценарий с настоящим winws2 опиши в отчёте
   (нужны права администратора).

КРИТЕРИИ ПРИЁМКИ
- cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
- cd core-rs; cargo run -p zen-core-cli -- --portable --install-root .. — команда
  start_component с "zapret" запускает winws2 (при наличии runtime и прав) и
  возвращает state running; stop_component гасит процесс и службы WinDivert.
- После остановки sidecar в диспетчере задач не остаётся winws2.exe.
- Linux-сборка проверяется в CI этапа 7; локально достаточно cargo check
  --target x86_64-unknown-linux-gnu, если тулчейн установлен (иначе отметь в отчёте).

GIT
Один коммит, например:
  feat(core): supervise zapret processes behind platform traits
```

---

## Этап 6. Интеграция tg-ws-proxy-rs

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Прочитай docs/rust-core-migration.md, core-rs/BUILD.md,
src/zapret_zen/services/components.py (_start_tg_ws_proxy, probe_tg_ws_proxy_worker),
src/zapret_zen/services/workers.py, src/zapret_zen/services/tg_proxy_tuner.py,
src/zapret_zen/domain/models.py (поля tg_proxy_*).

КОНТЕКСТ
- Python UI остаётся; ядро переносится в Rust. Windows сейчас, Linux в перспективе.
- Целевой прокси — Rust-порт https://github.com/valnesfjord/tg-ws-proxy-rs
  (README, docs/Deployment.md). Флаги: --host, --port, --secret, --dc-ip,
  --cf-domain, --cf-worker-domain, --cf-balance, --socks-enabled, --socks-host,
  --socks-port, --listen-faketls-domain, --fronting-domain, --pinned-upstream,
  --pool-size, --log-file, --check, --check-listener, --print-links, -q/-v;
  есть переменные TG_*. Флаг --buf-kb принимается, но не используется.
- Вендоренный runtime/tg-ws-proxy/ (Python) НЕ редактируй: он остаётся запасным
  путём. Новый бинарь кладём отдельно, например runtime/tg-ws-proxy-rs/.
- ОС-специфика — только в crates/zen-platform. runtime/tg-ws-proxy/ и
  ui/main_window.py не трогай.

ЗАДАЧА
1. Сначала проверь фактический CLI: скачай релиз (или собери) и выполни
   tg-ws-proxy --help. Все флаги в коде бери из этого вывода, а не из документации;
   расхождения опиши в отчёте.
2. zen-core/tg_proxy.rs: 
   - нормализация секрета (снять префикс dd, сгенерировать 32 hex при пустом);
   - построение argv из настроек: host, port, secret, dc-ip (строки "N:IP"),
     cf-domain (tg_proxy_cfproxy_domain, пробелы/запятые → список),
     pinned-upstream (cfproxy_priority == true → "cfproxy,ws,tcp"),
     fronting-domain (tg_proxy_fake_tls_domain), pool-size, log-file;
   - режим без мостов: не передавать --cf-domain (флага --no-cfproxy нет);
   - генерация ссылок tg://proxy и https://t.me/proxy с secret=dd<hex>;
   - предупреждения в JSON, если настройка не имеет аналога в Rust-порте.
3. zen-supervisor: запуск прокси как компонента tg-ws-proxy —
   spawn с логом logs/tg-ws-proxy.log, ожидание готовности через TCP-подключение
   к host:port (16 попыток по 350 мс), ошибка с хвостом лога при неудаче, stop с
   graceful terminate и добиванием. Пробу обновления (probe_tg_ws_proxy_worker)
   реализуй через --check-listener на свободном порту, если флаг поддерживается.
4. Экспортируй в zen-py: tg_proxy_argv(settings_json) -> str,
   tg_proxy_links(settings_json) -> list[str], tg_proxy_secret_normalize(value) -> str.
5. Python-фасад: ProcessManager._start_tg_ws_proxy и
   TelegramProxyManager подменяются на Rust при ZAPRET_ZEN_CORE=rust; старый
   воркер остаётся fallback. tg_proxy_tuner (пробы мостов) можно оставить на
   Python на этом этапе.
6. Тесты: юнит-тесты на argv (включая пустой dc-ip, несколько доменов, пустой
   секрет), на ссылки, на нормализацию; интеграционный тест
   (cfg(windows)/cfg(unix)) — запустить прокси на 127.0.0.1 со случайным портом,
   дождаться listening, остановить, проверить, что порт закрыт.

КРИТЕРИИ ПРИЁМКИ
- cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
- .venv\Scripts\python.exe tests\test_rust_core.py — OK; добавь отдельный
  tests/test_tg_proxy.py с проверкой argv и ссылок.
- Ручная проверка: запустить прокси из sidecar, открыть tg:// ссылку, убедиться,
  что Telegram подключается; в логе нет ошибок TLS.
- Остановка не оставляет процессов tg-ws-proxy.

GIT
Один коммит, например:
  feat(core): run tg-ws-proxy-rs as a supervised component
```

---

## Этап 7. Выкатка, CI и упаковка

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Прочитай docs/rust-core-migration.md, core-rs/BUILD.md,
src/zapret_zen/services/backend_worker.py, src/zapret_zen/app.py,
scripts/build_nuitka.ps1, .github/workflows/.

КОНТЕКСТ
- Python UI остаётся; ядро — Rust (core-rs/): PyO3-модуль zapret_zen_core и
  sidecar zapret-zen-core. Windows основной, Linux должен собираться в CI.
- Публичный API BackendWorkerClient (submit/cancel/signals/task_finished/
  task_failed/task_progress) менять нельзя: на нём держится весь UI.
- ОС-специфика — только в crates/zen-platform. runtime/tg-ws-proxy/ и
  ui/main_window.py не трогай.
- Откат обязателен: ZAPRET_ZEN_CORE=python возвращает прежний воркер.

ЗАДАЧА
1. BackendWorkerClient: вынеси транспорт в отдельный класс
   (PythonWorkerTransport и RustSidecarTransport) с одинаковым интерфейсом
   submit/cancel/stop. Rust-транспорт:
   - запускает zapret-zen-core.exe с --install-root/--portable;
   - пишет JSON-строки в stdin, читает stdout в отдельном потоке;
   - прокидывает progress в task_progress, ответы в task_finished/task_failed,
     сохраняя source/error из ответа;
   - перезапускает sidecar при падении (не более N раз) и сообщает UI;
   - cancel для диагностических действий реализуй новым действием cancel_task
     (кооперативная отмена через флаг, как cancel_path сейчас).
2. app.py: bootstrap-задачи (start_enabled_components с autostart_only) должны
   уходить в выбранный транспорт до первого submit; при завершении приложения —
   shutdown и ожидание процесса.
3. CI: .github/workflows/rust-core.yml — matrix windows-latest/ubuntu-latest:
   cargo fmt --check, cargo clippy -D warnings, cargo test --workspace
   (на ubuntu — исключая py-крейт или с установленным Python), maturin build.
   Кэш cargo.
4. Упаковка: scripts/build_nuitka.ps1 должен включать zapret_zen_core.pyd и
   zapret-zen-core.exe в standalone-сборку; проверь, что runtime-каталог и
   data/-пути не конфликтуют. Добавь в docs короткий раздел про rollback.
5. Документация: обнови docs/rust-core-migration.md (статус этапов, какие
   Python-модули стали фасадами) и core-rs/BUILD.md (команды выкатки).
6. Удали только те Python-ветки, которые больше не вызываются и покрыты тестами;
   остальное оставь за флагом. Никаких «заодно» рефакторингов UI.

КРИТЕРИИ ПРИЁМКИ
- ZAPRET_ZEN_CORE=rust: приложение стартует, страницы Components/Services/Mods/
  Logs открываются, master-toggle запускает и останавливает компоненты,
  настройки сохраняются после перезапуска.
- ZAPRET_ZEN_CORE=python: приложение работает как до миграции (регресс-проверка).
- cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
- .venv\Scripts\python.exe tests\test_rust_core.py (и остальные tests\test_*.py) — OK.
- Сборка Nuitka проходит, в dist есть .pyd и sidecar, приложение из dist
  запускается на чистой машине (или в чистом профиле).
- CI-воркфлоу зелёный на обеих ОС.

GIT
Один коммит, например:
  feat(core): switch backend worker to the Rust sidecar behind a flag
```
