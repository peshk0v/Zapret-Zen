# Промпты для этапов миграции ядра на Rust

Актуальный план и статус — `docs/rust-core-migration.md`.

**Этапы 1–6 выполнены** (коммиты `9bd3feb`, `8447c07`, `ba65e3a`, `3fedb7f`,
`0bb5e3c`, `63f957b`, `936d5f2`). Их промпты ниже оставлены как архив: их не нужно
выполнять повторно, но можно использовать, если понадобится воспроизвести каркас,
настройки, runtime, компилятор стратегий или платформенные бэкенды.

Дальнейшая работа идёт **одной сессией** по промпту «Финальная сессия: этапы 7–11
одним заходом» в конце файла: сначала блокирующие фиксы CI Run #21, затем
параллельно `tg-ws-proxy-rs`, остатки домена и POSIX/macOS-каркас.

---

## Архив: этапы 1–6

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
- Python UI остаётся; ядро переносится в Rust (core-rs/). Целевые ОС: Windows
  (сейчас) и Linux (бэкенд — этап 6). Код этого этапа должен быть
  платформенно-нейтральным и собираться под обе.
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

## Этап 4. Компилятор стратегий zapret2: argv + план перехвата

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Этапы 1–3 уже в ветке: workspace, PyO3-мост, настройки, runtime и
коллекции. Не переделывай их.

Прочитай: docs/rust-core-migration.md, core-rs/BUILD.md,
src/zapret_zen/services/strategy_parser.py,
src/zapret_zen/services/components.py (_extract_zapret2_command,
_strategy_variables, _apply_vpn_priority_to_command, _exclude_udp_ports_from_command,
_apply_selected_service_command_extensions),
src/zapret_zen/services/zapret_v2_state.py,
runtime/zapret-discord-youtube/general.bat (реальный синтаксис zapret2),
README https://github.com/bol-van/zapret2 (разделы про nfqws2 и winws2).

ФАКТЫ, ПРОВЕРЕННЫЕ ПО UPSTREAM (сверь с --help установленного движка)
- zapret2 имеет два движка: winws2 (Windows, WinDivert) и nfqws2 (Linux,
  iptables/nftables → NFQUEUE).
- Перехват в Windows задаётся --wf-tcp-in/--wf-tcp-out/--wf-udp-in/--wf-udp-out
  и --wf-raw-part. В Linux перехват задают правила nftables/iptables, а nfqws2
  получает --qnum=N.
- Общие для обоих движков: --filter-tcp/--filter-udp/--filter-l7, --hostlist,
  --hostlist-exclude, --ipset, --ipset-exclude, --payload, --template, --import,
  --new, --lua-init=@file, --lua-desync=..., --blob=..., --in-range/--out-range.
- В наших .bat игровой фильтр и Youtube WS подставляются в --wf-tcp-out/--wf-udp-out;
  на Linux эти порты должны попасть в firewall-правила, а не в argv.
- Референс https://github.com/Sergeydigl3/zapret-discord-youtube-rust — только
  идеи. У него НЕТ лицензии (проверено через GitHub API), поэтому копировать код
  запрещено. Он на zapret v1 (--dpi-desync), его таблицы не применять.

КОНТЕКСТ
- Python UI остаётся; ядро — Rust. Сборка под Windows и Linux.
- ОС-специфика — только в crates/zen-platform. zen-core не содержит cfg(target_os).
- runtime/tg-ws-proxy/ и ui/main_window.py не трогай.

ЗАДАЧА
1. zen-core/command.rs — компилятор стратегии:
   - разбор .bat (уже есть в strategy.rs), раскрытие %~dp0, %CD%, %BIN%, %LISTS%,
     %LUA%, %GameFilter%, %GameFilterTCP%, %GameFilterUDP%, %YoutubeWSOptions%,
     %YoutubeWSProfile%;
   - сборка argv zapret2 и сервисных расширений (zapret2_args с {lists});
   - VPN-приоритет: --wf-raw-part по ifIdx, --ipset-exclude=.../ipset-vpn-exclude.txt,
     вычитание UDP-портов из --wf-udp-out= / --wf-udp= / --filter-udp= (ports.rs);
   - результат: CommandPlan { executable, argv, capture: CapturePlan, warnings }.
2. zen-core/dialect.rs — трансляция плана:
   - Dialect::Windows: argv как есть, capture остаётся в argv (--wf-*).
   - Dialect::Linux:
     * извлечь порты/направления из --wf-tcp-out/--wf-udp-out/--wf-tcp-in/
       --wf-udp-in в CapturePlan, из argv эти аргументы убрать;
     * --wf-raw-part: попытаться свести к портам, иначе warning и удалить
       (Windows-only синтаксис WinDivert);
     * добавить --qnum=N (номер приходит извне, не хардкодь 200);
     * сохранить --filter-*, --filter-l7, --payload, --template, --import,
       --new, --hostlist*, --ipset*, --blob, --lua-desync, --in-range/--out-range;
     * для аргументов-путей (--lua-init=@..., --hostlist=..., --ipset*=...)
       заменить '\' на '/' и проверить существование файла, warning при отсутствии;
     * executable — nfqws2 из Linux-пака (путь передаётся снаружи).
   - Таблица трансляции — данные, а не россыпь if-ов; каждый пункт покрыт тестом.
3. Не интерпретируй семантику стратегии: --lua-desync, --template и т.п.
   проходят насквозь. Неизвестные аргументы сохраняются с warning, а не теряются.
4. Экспорт в zen-py: compose_command(paths_json, settings_json, script_name,
   dialect, options_json) -> str; JSON содержит argv, executable, capture,
   warnings. Python-фасад: ProcessManager._extract_zapret2_command и
   _apply_selected_service_command_extensions делегируют при
   ZAPRET_ZEN_CORE=rust, с fallback.
5. Тесты: фикстуры .bat (перенос ^, кавычки, комментарии, нет winws2), тесты
   переменных, fortnite, youtube-режимов, вычитания портов; отдельные тесты:
   - Windows: argv побайтово совпадает с Python-путём (tests/test_command_parity.py);
   - Linux: из general.bat получается CapturePlan с теми же портами, что были в
     --wf-* (включая порты игрового фильтра), argv без --wf-*, с --qnum,
     пути с '/', --lua-* и --filter-* на месте (golden-тесты).

КРИТЕРИИ ПРИЁМКИ
- cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
- cargo check --target x86_64-unknown-linux-gnu (если target установлен).
- .venv\Scripts\python.exe tests\test_command_parity.py — OK.
- Все прежние tests\test_*.py — OK.
- Ручная проверка: сравнить JSON-план Windows с Python-путём на реальном
  general.bat; для Linux распечатать CapturePlan и argv и приложить к отчёту.

GIT
Один коммит, например:
  feat(core): compile zapret2 strategies into argv and capture plan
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

## Этап 6. Linux-бэкенд: nfqws2, nftables/iptables, права и кэш

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Этапы 1–5 уже в ветке. Не переделывай их.

Прочитай: docs/rust-core-migration.md, core-rs/BUILD.md,
crates/zen-platform/src/{traits.rs,unix.rs}, crates/zen-core/src/dialect.rs,
crates/zen-supervisor/src/supervisor.rs,
src/zapret_zen/services/components.py (firewall, права, пути),
src/zapret_zen/services/zapret_runtime.py,
README https://github.com/bol-van/zapret2 (раздел про nfqws2 и netfilter).

ПРОВЕРЕННЫЕ ФАКТЫ (используй их, но сверяйся с установленной версией)
- zapret2 поддерживает Linux: движок nfqws2, перехват через iptables/nftables в
  NFQUEUE. Пример upstream: очередь num 200, mark 0x40000000, ct original packets
  1-12, отдельные цепочки postrouting/prerouting/output, notrack для помеченных.
- nfqws2 принимает --qnum, --filter-tcp/--filter-udp/--filter-l7, --hostlist*,
  --ipset*, --payload, --template, --import, --new, --lua-init=@file,
  --lua-desync, --blob, --in-range/--out-range.
- Готовых бинарей в релизах нет (v1.0.8 — только исходники). nfqws2 нужно собрать
  под целевую архитектуру; Lua-библиотеки (zapret-lib.lua, zapret-antidpi.lua,
  blobs.lua) переносимы из нашего пака.
- Наш runtime/zapret-discord-youtube — Windows-пак (winws2.exe, WinDivert).
  Для Linux нужен отдельный пак, например runtime/zapret2-linux/ (bin/nfqws2,
  lua/, lists/). Не подменяй nfqws2 бинарём v1.
- Демон сбрасывает привилегии: после этого он теряет CAP_DAC_OVERRIDE и читает
  файлы по обычным правам. Поэтому кэш в домашнем каталоге часто нечитаем;
  системный путь — /var/cache/zapret, каждый каталог в пути должен быть o+x.
- Референс https://github.com/Sergeydigl3/zapret-discord-youtube-rust — только
  идеи (nftables/iptables, qnum, teardown, служба). Лицензии у него нет
  (проверено), копировать код запрещено; он на zapret v1.

КОНТЕКСТ
- Python UI остаётся; ядро — Rust. Этот этап делает Linux полноценной платформой,
  не ломая Windows.
- ОС-специфика — только в crates/zen-platform. zen-core и zen-supervisor видят
  только трейты и PlatformCapabilities.
- runtime/tg-ws-proxy/ и ui/main_window.py не трогай.

ЗАДАЧА
1. Runtime pack: научи builder выбирать базовый runtime по платформе
   (Windows — runtime/zapret-discord-youtube, Linux — runtime/zapret2-linux).
   Добавь scripts/build_nfqws2.sh: сборка zapret2 из исходников (make),
   копирование nfqws2 + lua в пак, печать версии. Если пака нет — понятная
   ошибка Unsupported, без тихого запуска winws2.
2. Раздели crates/zen-platform/src/unix.rs на linux/: mod.rs, firewall.rs,
   nftables.rs, iptables.rs, process.rs, privileges.rs, cache.rs, service.rs.
   Общие unix-хелперы (process group, kill, hosts) переиспользуй.
3. Firewall: backend trait, nftables основной, iptables fallback. Вход — CapturePlan
   из этапа 4 (tcp/udp, in/out, ports, raw_parts):
   - таблица/цепочки для NFQUEUE, mark 0x40000000, очередь из qnum-аллокатора;
   - ограничение по conntrack (ct original/reply packets) и bypass, чтобы не
     гонять весь трафик через userspace;
   - исключение loopback и локальных адресов;
   - notrack для помеченных пакетов, sysctl nf_conntrack_tcp_be_liberal при
     необходимости;
   - геймфильтр — те же правила, порты из CapturePlan;
   - идемпотентный apply, teardown при stop, Drop-guard при падении/SIGINT;
   - выбор backend по наличию nft, затем iptables; иначе явная ошибка.
4. nfqws2: запуск с --qnum, путями из Linux-пака, argv из Dialect::Linux;
   readiness — процесс жив и в логе есть привязка очереди (или успешный
   --check-listener, если поддерживается); stop — terminate (process group),
   затем teardown правил. Права: проверка euid/CAP_NET_ADMIN, понятная ошибка
   без попытки эскалации из ядра (pkexec — в Python-bootstrap).
5. Кэш: /var/cache/zapret для системного режима, XDG_CACHE_HOME для
   пользовательского; проверка o+x по всем родителям с внятной ошибкой;
   права 0755 на каталоги, 0644 на списки; запрет путей внутри ~ для системного
   режима без явного согласия.
6. Служба и автозапуск: systemd unit zapret-zen.service (install/remove/status
   через ServiceControl), XDG-autostart для пользовательского режима,
   /etc/hosts через существующий трейт.
7. Тесты без root: фиктивный CommandRunner для nft/iptables (проверяем
   сгенерированные команды, идемпотентность, teardown), qnum-аллокатор,
   проверка прав на путь кэша, тест Drop-guard. Ручной root-тест на Linux
   (nft list ruleset до/после, отсутствие цепочек после stop и после kill -9)
   опиши в отчёте.
8. CI: джоба ubuntu-latest с cargo test/clippy и scripts/build_nfqws2.sh
   (полная матрица — этап 8).

КРИТЕРИИ ПРИЁМКИ
- На Linux (WSL/VM/CI): cd core-rs; cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
- На Windows: те же проверки + все tests\test_*.py — OK (Windows не сломан).
- Ручной root-тест: start_component "zapret" поднимает nfqws2 и создаёт правила;
  stop_component их удаляет; kill -9 sidecar не оставляет правил и процессов.
- Путь кэша в домашнем каталоге даёт понятную ошибку про o+x; /var/cache/zapret
  работает; списки читаются демоном после сброса привилегий.
- В отчёте: версия zapret2, имя и путь nfqws2, вывод nfqws2 --help по
  использованным флагам.

GIT
Один коммит, например:
  feat(platform): add Linux nfqws2 backend with nftables/iptables capture
```

---

## Финальная сессия: этапы 7–11 одним заходом

```text
Ты — ведущий инженер сессии. Ветка feat/rust-core-migration (этапы 1–6 уже в ней,
голова 936d5f2). Не создавай новую ветку и не пушь без просьбы. Сначала прочитай
docs/rust-core-migration.md (актуальный план) и core-rs/BUILD.md; старые промпты
этапов 1–6 в docs/rust-migration-prompts.md — архив, не выполняй их.

ЦЕЛЬ СЕССИИ
Довести миграцию до состояния «CI зелёный, прокси на Rust, остатки домена
перенесены, POSIX вынесен, macOS-каркас собирается». Этапы 8–11 идут после
блокирующего этапа 7.

ЖЁСТКИЕ ПРАВИЛА
- Один блок = один атомарный git commit. Не смешивай фиксы CI с фичами.
- После каждого блока: cd core-rs; cargo fmt --all --check;
  cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace.
  Плюс python-тесты, если менялся мост: .venv\Scripts\python.exe tests\test_rust_core.py.
- ОС-специфика — только в crates/zen-platform. В zen-core/zen-supervisor нет
  cfg(target_os). Тесты диалектов не зависят от ОС хоста.
- Имена действий и component_id "tg-ws-proxy" — контракт с Python UI; меняются
  только пользовательские тексты.
- runtime/tg-ws-proxy/ (Python) не редактируем: он остаётся fallback.
- Не выдавай macOS-движок за работающий: upstream zapret2 macOS не поддерживает
  (см. план §8). Каркас и явный Unsupported — нормальный результат.
- Никаких «заодно» рефакторингов UI и чужих файлов.

ФАЗА 0 (последовательно, делает основной агент): ЭТАП 7 — CI Run #21

7.1 core-linux, тест expands_launcher_variables_and_continuations
- Причина: тест компилирует Dialect::Windows, а эталон строит через Path::join /
  display(), то есть с разделителем хоста. На Linux получается
  "/tmp/...\lua\blobs.lua" и сравнение падает.
- Сделай helper компиляции с явным диалектом; ожидания Windows — с "\\",
  Linux/Macos — с "/". Добавь Linux-тест на том же .bat: есть --qnum, нет --wf-*,
  сохранены --lua-*/--filter-*, пути с "/". Убери зависимость от cfg!(windows).
- Нормализация путей: только аргументы класса PathValue (--lua-init=@,
  --hostlist=, --ipset*=), префикс "@" сохраняется, глобальный replace('\',"/")
  по всей строке запрещён. Добавь тест, что --lua-desync=... и regex не меняются.

7.2 core-windows, runtime_golden → Os { code: 3, NotFound }
- Причина: .gitignore содержит "data/", "mods/", "cache/" без ведущего "/",
  поэтому каталоги фикстур на любой глубине игнорируются:
  tests/fixtures/runtime/data/installed_mods.json не попадает в репозиторий.
  Проверь: git check-ignore -v .../data/installed_mods.json.
- Заякори runtime-каталоги: /data/, /mods/, /cache/, /logs/, /configs/,
  /core/, /merged_runtime/, /backups/, /default_packs/.
- Проверь scripts/generate_runtime_golden.py, пересобери фикстуру, закоммить
  data/, mods/, cache/ (тесты не отключать).
- В CI (.github/workflows/ci.yml, джобы core-linux и core-windows) добавь шаг
  git ls-files --error-unmatch для data/installed_mods.json и одного файла из
  mods/, чтобы пропажа фикстур ловилась раньше cargo test.
- В runtime_golden.rs замени сырое чтение на проверку с сообщением, каких файлов
  не хватает.
- Commit: fix(ci): unignore runtime fixtures and make dialect tests host-agnostic

ФАЗА 1 (параллельно, три субагента в отдельных git worktree)

Подготовка основного агента:
  git worktree add ../zen-wt-tgproxy -b feat/core-tgproxy
  git worktree add ../zen-wt-domain  -b feat/core-domain
  git worktree add ../zen-wt-macos   -b feat/platform-macos
Раздай субагентам по одному worktree. Общие файлы (core-rs/Cargo.toml,
crates/zen-py/src/lib.rs, crates/zen-core/src/lib.rs, .github/workflows/ci.yml)
правит только основной агент при слиянии, чтобы не было конфликтов.

СУБАГЕНТ A (tg-ws-proxy-rs, этап 8)
- zen-core/src/tg_proxy.rs: argv из настроек (host, port, secret, dc-ip,
  cf-domain, pinned-upstream, fronting-domain, pool-size, log-file), режим без
  мостов (не передавать --cf-domain), ссылки tg:// и t.me с dd<hex>, warnings.
  CLI бери из `tg-ws-proxy --help` установленной версии; README v2.7.3.
- zen-supervisor: компонент tg-ws-proxy (spawn с логом, готовность TCP 16×350 мс,
  ошибка с хвостом лога, stop с process group/Job Object), действия
  start_component/stop_component для него.
- Тесты: argv (пустой dc-ip, несколько доменов, пустой секрет), ссылки,
  интеграционный loopback-тест.
- Commit: feat(core): supervise tg-ws-proxy-rs

СУБАГЕНТ B (остатки домена, этап 9)
- Порядок: диагностика/пробы → автотюн/TTL → моды и обновления компонентов.
  Каждый подблок — отдельный commit, если не помещается целиком.
- zen-core: diagnostics.rs (TCP/HTTP(S)/TLS-пробы, оценка результатов),
  autotune.rs (перебор стратегий/порогов как в Python), mods.rs/updates.rs —
  только после зелёных тестов предыдущего.
- Контракт с Python: не менять формат данных модов и обновлений; сверяйся с
  services/zapret_probes.py, runtime_diagnostics.py, mods.py, updates.py.
- Экспорты в zen-py добавляет основной агент; подготовь функции и тесты.
- Commit: feat(core): port diagnostics and autotune to Rust (+ отдельные коммиты
  на моды/обновления).

СУБАГЕНТ C (POSIX + macOS каркас, этап 11)
- Вынеси общий POSIX-код из zen-platform/src/linux/ в zen-platform/src/unix/
  (#[cfg(unix)]): процессы/группы/kill, /etc/hosts, сетевые проверки. Linux
  оставляет nftables/iptables/systemd/privileges/cache.
- Добавь Dialect::Macos ("macos"/"darwin"/"osx", разделитель "/") и трансляцию
  путей как у Linux; тест Macos независим от ОС хоста.
- Добавь zen-platform/src/macos/ (#[cfg(target_os = "macos")]) с MacosSystem:
  общие трейты + заглушки pfctl/launchd → Unsupported. Убери compile_error! для
  macOS в lib.rs, добавь macos-latest в ci.yml (fmt/clippy/test, без root).
- Commit: refactor(platform): extract POSIX layer and add macOS skeleton

ФАЗА 2 (основной агент): слияние и приёмка
1. Слей ветки субагентов в feat/rust-core-migration по очереди
   (git merge --no-ff), разрешая конфликты в общих файлах.
2. Добавь недостающие экспорты в zen-py/lib.rs и module init.
3. Прогони полный набор: fmt, clippy -D warnings, cargo test --workspace на
   Windows; на Linux — через CI или WSL; python-тесты моста.
4. Проверь: git log — по одному осмысленному коммиту на блок; рабочее дерево
   чистое; никаких изменений в runtime/tg-ws-proxy/.

КРИТЕРИИ ПРИЁМКИ СЕССИИ
- CI core-linux и core-windows зелёные; фикстуры в git; тесты диалектов проходят
  на любой ОС.
- tg-ws-proxy-rs запускается и останавливается, ссылка tg:// корректна, сирот нет.
- Диагностика/автотюн покрыты тестами и совпадают с Python-поведением.
- Linux не сломан; macOS-каркас компилируется, Dialect::Macos протестирован,
  macos-latest джоба добавлена; движок macOS честно помечен как неподтверждённый.
- Отчёт в конце: список коммитов, результаты тестов, что осталось (этапы 10, 12,
  13: PyO3-выкатка, полный macOS-бэкенд, публичные материалы/лицензии).
```
