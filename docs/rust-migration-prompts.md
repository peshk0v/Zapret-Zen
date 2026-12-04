# Промпты для этапов миграции ядра на Rust

Каждый блок рассчитан на **чистую сессию** ИИ-агента: скопируй его целиком.
Блоки пронумерованы по этапам из `docs/rust-core-migration.md`. Часть ранних
этапов уже применена в ветке (см. `git log`); их промпты оставлены, чтобы каркас,
настройки и компилятор стратегий можно было воспроизвести или дополнить.
Остальные блоки учитывают проверенные факты про `nfqws2`, лицензию референса и
разделение `--wf-*` / `--filter-*`.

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

## Этап 7. Интеграция tg-ws-proxy-rs

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Прочитай docs/rust-core-migration.md, core-rs/BUILD.md,
src/zapret_zen/services/components.py (_start_tg_ws_proxy, probe_tg_ws_proxy_worker),
src/zapret_zen/services/workers.py, src/zapret_zen/services/tg_proxy_tuner.py,
src/zapret_zen/domain/models.py (поля tg_proxy_*).

КОНТЕКСТ
- Python UI остаётся; ядро переносится в Rust. Windows и Linux — обе платформы
  поддержаны ядром к этому этапу.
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

## Этап 8. Выкатка, CI и упаковка

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Прочитай docs/rust-core-migration.md, core-rs/BUILD.md,
src/zapret_zen/services/backend_worker.py, src/zapret_zen/app.py,
scripts/build_nuitka.ps1, .github/workflows/.

КОНТЕКСТ
- Python UI остаётся; ядро — Rust (core-rs/): PyO3-модуль zapret_zen_core и
  sidecar zapret-zen-core. Windows и Linux собираются в CI.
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
   cargo fmt --check, cargo clippy -D warnings, cargo test --workspace,
   maturin build; кэш cargo. На ubuntu отдельным шагом scripts/build_nfqws2.sh,
   артефакт — sidecar + zapret_zen_core.so + nfqws2 + lua.
4. Упаковка: scripts/build_nuitka.ps1 должен включать zapret_zen_core.pyd и
   zapret-zen-core.exe в standalone-сборку; проверь, что runtime-каталог и
   data/-пути не конфликтуют. Для Linux собери минимальный артефакт (бинарь +
   .so + nfqws2 + .desktop); полный установщик вне этого этапа. Добавь в docs
   короткий раздел про rollback.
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

---

## Этап 9. Публичные материалы и лицензии

```text
Ты работаешь в репозитории Zapret-Zen, ветка feat/rust-core-migration (не создавай
новую). Этапы 1–8 уже в ветке. Ядро не переделывай: этот этап про документацию,
сайт, экран «О программе» и лицензионную чистоту поставки.

Прочитай: README.md, LICENSE, docs/index.html, docs/rust-core-migration.md §8,
src/zapret_zen/ui/main_window.py (карточки компонентов, строки display_name и
source_author), scripts/build_nuitka.ps1, installer/, .github/workflows/.

ПРОВЕРЕННЫЕ ФАКТЫ (2026-12-05)
- Наш код: MIT.
- zapret2 (winws2/nfqws2, lua, lists): файла лицензии в upstream нет
  (GitHub API /license → 404). Пак Flowseal называет бинарники bol-van «MIT»,
  но upstream это не подтверждает. Нельзя писать «MIT» для zapret2.
- WinDivert: двойная LGPLv3/GPLv2 (SPDX: NOASSERTION); в поставке
  WinDivert.dll и WinDivert64.sys.
- cygwin1.dll 3.4.10 (Cygwin Authors / Red Hat): GPLv3 с исключением для
  линковки; распространение DLL требует GPL-совместимости (текст лицензии и
  предложение исходников).
- tg-ws-proxy-rs (valnesfjord): MIT. Flowseal/tg-ws-proxy: MIT.
- PySide6/Qt: LGPLv3. Референс Sergeydigl3: лицензии нет, код не используем.

КОНТЕКСТ
- Python UI остаётся; ядро — Rust; прокси — tg-ws-proxy-rs. В коде компонент
  по-прежнему называется "tg-ws-proxy" — это ID контракта, менять его нельзя.
- Сайт проекта — отдельный статический каталог `C:\Users\7ims (admin)\Documents\zapret-zen-site`
  (`index.html`, `about.html`, `downloads.html`, `interface.html`, `assets/`,
  `README.txt`). Это не git-репозиторий и не сборка: правим готовые файлы.
  Публикацию на neocities делает владелец вручную — сам ничего не выкладывай.
  В репозитории есть только редирект `docs/index.html`, его не трогаем.
- runtime/tg-ws-proxy/ и ui/main_window.py не переписывай; в UI меняются только
  тексты и ссылки, без рефакторинга.

ЗАДАЧА
1. README.md:
   - таблица компонентов: PySide6 UI, Rust-ядро (zapret2: winws2/nfqws2),
     tg-ws-proxy-rs; заменить продуктовые упоминания старого Python-прокси;
   - требования: Windows — администратор и WinDivert; Linux — nftables/iptables
     и root;
   - раздел «Third-party components and licenses» со ссылкой на
     THIRD_PARTY_NOTICES.md и LICENSES/.
2. THIRD_PARTY_NOTICES.md (новый): таблица компонент / версия / лицензия /
   copyright / источник / что поставляем / обязательства. Полные тексты — в
   LICENSES/ (имена по SPDX или компоненту). Для zapret2 явно указать
   «upstream license not declared» и ссылку; не приписывать MIT.
3. LICENSE: оставить MIT; добавить абзац, что сторонние компоненты лицензированы
   отдельно и перечислены в notices. Copyright не менять.
4. Приложение: в карточках компонентов обновить отображаемое имя и автора
   (tg-ws-proxy-rs / valnesfjord), добавить пункт «О программе → Лицензии»
   (открывает LICENSES/ или встроенный текст), строки ru/en. Внутренний
   component_id "tg-ws-proxy" и имена действий не менять.
5. Сайт (`C:\Users\7ims (admin)\Documents\zapret-zen-site`):
   - перед правкой сделай резервную копию каталога рядом
     (`zapret-zen-site-backup-<дата>`), потому что git там нет;
   - `about.html`: страница «О проекте» — компоненты (zapret2: winws2/nfqws2,
     tg-ws-proxy-rs, PySide6 UI), блок лицензий (MIT проекта; сторонние — по
     THIRD_PARTY_NOTICES; честно про zapret2, WinDivert, Cygwin), ссылки на
     репозитории и на `THIRD_PARTY_NOTICES.md`;
   - `index.html`: meta description, og:description и текст первого экрана —
     заменить `tg-ws-proxy` на `tg-ws-proxy-rs` там, где речь о компоненте;
     блок «Управление компонентами» и подвал;
   - `downloads.html`: примечание о требованиях — Windows: админ и WinDivert;
     Linux: nftables/iptables и root (если Linux-сборка уже анонсирована);
   - `README.txt`: обнови описание структуры и порядка публикации, если менялись
     файлы;
   - `interface.html` и `assets/js/*` не трогай без необходимости;
   - сохрани единый стиль и разметку страниц, ничего не выкладывай на neocities.
   Итог: список изменённых файлов и что именно изменено — для ручной загрузки.
6. Поставка: включить THIRD_PARTY_NOTICES.md и LICENSES/ в Nuitka standalone и
   установщик; добавить их в шаблон release notes; проверить наличие в dist.
7. CI: scripts/check_licenses.py — собирает лицензии Python-окружения
   (importlib.metadata или pip-licenses), проверяет, что каждый файл в
   runtime/**/bin имеет запись в notices, падает на неизвестной лицензии;
   cargo-deny или cargo-about для Rust. Добавить джобу в rust-core.yml.
8. Проверка формулировок: grep по README, docs и UI на «MIT», «open source»,
   «tg-ws-proxy» — не должно остаться ложных claims и устаревших имён.

КРИТЕРИИ ПРИЁМКИ
- README перечисляет zapret2, tg-ws-proxy-rs и UI; требования описаны для
  Windows и Linux.
- THIRD_PARTY_NOTICES.md покрывает все файлы runtime/bin и все Python/Rust
  зависимости; LICENSES/ содержит полные тексты; в dist они присутствуют.
- В приложении видно имя tg-ws-proxy-rs и доступны лицензии; строки ru/en.
- Файлы сайта обновлены в `zapret-zen-site`, сделана резервная копия, список
  изменённых файлов приложен к отчёту; на neocities ничего не выложено;
  `docs/index.html` не изменён.
- scripts/check_licenses.py и CI-джоба зелёные; cargo-deny без запрещённых
  лицензий.
- Нет утверждения, что zapret2 под MIT; нет ссылок на код референса.
- .venv\Scripts\python.exe tests\test_rust_core.py и остальные tests\test_*.py — OK.

GIT
Один коммит, например:
  docs: document bundled components and third-party licenses
```
