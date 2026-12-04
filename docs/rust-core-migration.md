# Перенос ядра Zapret Zen на Rust — архитектура и план

Документ фиксирует состояние Python-ядра, границу миграции и правила, по которым
строятся следующие этапы. Ветка: `feat/rust-core-migration`.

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
разбор стратегий и аргументов → супервизор процессов и платформенные адаптеры →
интеграция `tg-ws-proxy-rs` → упаковка и выключатель обратной совместимости.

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
    zen-core/        домен без ОС: settings, paths, lists, ports, strategy, hosts, service_rules
    zen-platform/    трейты + windows/ + unix/ (процессы, службы, firewall, hosts, автозапуск)
    zen-supervisor/  реестр действий (имена как в backend_worker.py) и супервизор компонентов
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
- `Firewall` — правило QUIC-блокировки;
- `HostsFile` — чтение/запись системного `hosts`;
- `Autostart` — вкл/выкл автозапуск;
- `PlatformSystem` — композиция + `name()` + `is_elevated()`.

| Задача | Windows | Linux |
| --- | --- | --- |
| Запуск без окна | `CREATE_NO_WINDOW` / `DETACHED_PROCESS` | собственный process group |
| Гарантированное убийство дерева | Job Object + `taskkill /T /F` | `kill -TERM/-KILL -<pgid>` |
| Проверка «жив» | `try_wait` + `tasklist` | `try_wait` + `kill -0` |
| Ядро обхода | `winws2.exe` + WinDivert | `nfqws`/`tpws` + nfqueue (этап Linux) |
| Службы драйвера | `sc.exe` | systemd-юниты (этап Linux) |
| Firewall | `netsh advfirewall` | nftables (этап Linux) |
| hosts | `%SystemRoot%\System32\drivers\etc\hosts` | `/etc/hosts` |
| Автозапуск | `schtasks /SC ONLOGON /RL HIGHEST` | `~/.config/autostart/*.desktop` |
| Каталог состояния | `%APPDATA%\Zapret-Zen` | `$XDG_DATA_HOME` или `~/.local/share` |
| Права | `ShellExecuteW(runas)` в Python-bootstrap | pkexec/polkit (этап Linux) |

Linux-реализация уже написана для процессов и hosts; службы, firewall и
автозапуск возвращают `Unsupported`, а не имитируют успех.

## 5. Связь Python ↔ Rust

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
`ZAPRET_ZEN_CORE=rust`; по умолчанию работает Python-путь, пока этап 7 не
закроет parity.

## 6. Риски и ограничения

1. **Несовпадение CLI `tg-ws-proxy-rs` с Python-портом.** Сейчас воркер получает
   `--host --port --secret --dc-ip --no-cfproxy --cfproxy-domain
   --fake-tls-domain --buf-kb --pool-size` (`services/workers.py:73`). У Rust-порта
   (`github.com/valnesfjord/tg-ws-proxy-rs`, README на 2026-12) есть `--host`,
   `--port`, `--secret`, `--dc-ip`, `--cf-domain`, `--cf-worker-domain`,
   `--socks-enabled`, `--listen-faketls-domain`, `--fronting-domain`,
   `--pinned-upstream`, `--pool-size`, `--log-file`, `--check-listener`.
   Соответствия: `cfproxy_domain → --cf-domain`, `cfproxy_priority →
   --pinned-upstream cfproxy,ws,tcp`, `fake_tls_domain → --fronting-domain`
   (исходящий SNI; входящий FakeTLS — отдельный `--listen-faketls-domain`),
   `cfproxy_enabled=false → не передавать --cf-domain`. Флага `--no-cfproxy` и
   рабочего `--buf-kb` там нет (принимается, но не используется). Таблицу нужно
   сверить с `--help` установленного бинаря на этапе 6, а не по памяти.
2. **Два писателя настроек.** UI пишет `settings.json` напрямую, воркер
   перечитывает файл перед каждым действием. В Rust-схеме это сохраняется:
   `SettingsStore::reload()` перед обработкой действия.
3. **Parity форматов.** Rust обязан писать те же ключи и типы. Тест
   `tests/test_rust_core.py` уже сверяет множество ключей с `AppSettings`.
4. **Сборка runtime — самая рискованная часть.** Расхождение в порядке
   наложения слоёв меняет поведение обхода. Нужны golden-тесты на синтетическом
   дереве и сравнение с Python-результатом.
5. **Nuitka.** Появятся два новых артефакта: `.pyd` и sidecar `.exe`. Их нужно
   включить в `scripts/build_nuitka.ps1` и проверить, что антивирус не ругается
   на новый бинарь.
6. **`main_window.py` не трогаем.** Любая попытка «заодно» отрефакторить UI
   делает миграцию непроверяемой.
7. **`runtime/tg-ws-proxy/` — вендоренный Python-прокси.** Его не редактируем;
   он остаётся запасным путём до этапа 6.

## 7. Этапы

| № | Этап | Результат | Критерий приёмки |
| --- | --- | --- | --- |
| 1 | Каркас и мост | workspace, PyO3-модуль, sidecar, parity-тесты | `cargo test`, импорт модуля, JSON-пинг sidecar |
| 2 | Настройки и хранилище | `AppSettings` + миграции + атомарная запись, фасад в Python | golden-тесты на реальных `settings.json` |
| 3 | Runtime и списки | сборка `merged_runtime`, коллекции, hosts | сравнение дерева с Python-результатом |
| 4 | Стратегии и аргументы | `.bat` → argv, game filter, Youtube WS, VPN-порты | табличные тесты + parity на фикстурах |
| 5 | Супервизор и платформа | запуск/остановка zapret, Job Object, службы WinDivert, QUIC | интеграционный тест на дочернем процессе, ручной тест `winws2` |
| 6 | tg-ws-proxy-rs | запуск прокси, ссылки, готовность, тюнинг | тест на loopback-порту, корректный `tg://` |
| 7 | Выкатка | sidecar вместо Python-воркера, CI, упаковка | приложение стартует на Rust-ядре, Python-путь как fallback |

Промпты для этапов 1–7 — в `docs/rust-migration-prompts.md`.
