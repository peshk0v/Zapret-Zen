# feat: перенос ядра Zapret Zen на Rust (этапы 1–13)

> Готовая основа для описания pull request. Ветка: `feat/rust-core-migration`.
> База: `main` (`1cf712e`). 36 коммитов, 180 файлов, +32 481 / −63.
> Локальные проверки зелёные; реальный прогон CI выполняется на раннере.

## TL;DR

Ядро приложения перенесено на Rust в отдельном workspace `core-rs/` и связано с
существующим Python UI через PyO3 и sidecar. Python остаётся интерфейсом и
резервным путём: переключение — переменной окружения, поведение по умолчанию не
меняется. Windows и Linux получили рабочие движки (`winws2`/WinDivert и
`nfqws2`/netfilter), macOS — честный каркас без движка (upstream `zapret2` macOS
не поддерживает). Добавлены `tg-ws-proxy-rs`, диагностика/автотюн, моды,
обновления, POSIX-слой, CI-джобы и лицензионные материалы.

## Что меняется

- Новый Rust-workspace `core-rs/` из пяти крейтов и бинарников sidecar/PyO3.
- Python-сервисы получают нативные реализации через `core_bridge.py`; при
  `ZAPRET_ZEN_CORE=rust` UI может работать через sidecar `zapret-zen-core`.
- Компонент `tg-ws-proxy` теперь умеет запускаться/останавливаться из Rust.
- Диагностика, автотюн/TTL, моды и обновления компонентов портированы с
  сохранением JSON-форматов и порядка полей.
- Платформенный слой разделён на `windows`, `linux`, `unix` и `macos`.
- CI: фикстуры гарантированно в git, добавлены `core-macos` и `licenses`.
- Публичные материалы: `THIRD_PARTY_NOTICES.md`, `third-party-licenses/`, разделы README.

## Мотивация

1. Убрать Python из горячего пути запуска/остановки движка и работы со списками.
2. Получить один типизированный контракт для Windows/Linux и задел под macOS.
3. Снять хрупкость CI: host-independent тесты диалектов и закоммиченные фикстуры.
4. Зафиксировать лицензионные обязательства до публикации.

## Архитектура

```
core-rs/
  crates/
    zen-core/        настройки, пути, списки/коллекции, стратегии, диалекты,
                     runtime, hosts, service_rules, diagnostics, autotune,
                     mods, updates, tg_proxy
    zen-platform/    трейты + windows.rs, linux/, unix/, macos/
    zen-supervisor/  реестр действий, протокол, супервизор компонентов
    zen-cli/         sidecar zapret-zen-core (JSON-строки stdin/stdout)
    zen-py/          cdylib zapret_zen_core (PyO3)
  data/service_rules.json
```

Зависимости: `zen-core ← zen-platform ← zen-supervisor ← {zen-cli, zen-py}`.
`zen-core` не содержит `cfg(target_os)`; `zen-platform` не знает про действия;
имена действий и `component_id` — контракт с Python UI и не менялись.

## Этапы 1–13

| № | Этап | Коммит(ы) | Результат |
|---|---|---|---|
| 1 | Каркас и мост | `9bd3feb`, `8447c07` | workspace, `zapret_zen_core`, sidecar, fallback |
| 2 | Настройки | `ba65e3a` | миграции, parity-фикстуры, делегирование из Python |
| 3 | Runtime и коллекции | `3fedb7f` | `runtime.rs`, `collections.rs`, golden-тесты |
| 4 | Компилятор стратегий | `0bb5e3c` | `command.rs`, `dialect.rs`, `CommandPlan`/`CapturePlan` |
| 5 | Супервизор + Windows | `63f957b` | Job Object, `winws2`, WinDivert, QUIC, состояния |
| 6 | Linux-бэкенд | `936d5f2` | `nfqws2`, nftables/iptables, права, кэш, systemd |
| 7 | Фиксы CI Run #21 | `4979541` | якорные ignore, фикстуры в git, host-independent тесты |
| 8 | `tg-ws-proxy-rs` | `ba3aba6` | argv/ссылки/секрет, компонент, готовность, stop |
| 9 | Остатки домена | `99ecf1a`, `a74ec22`, `13601fb` | diagnostics, autotune, mods, updates |
| 10 | Выкатка PyO3 | `e1fd551`, `0620d1c` | `core_bridge`, `RustSidecarTransport`, fallback |
| 11 | POSIX + macOS каркас | `c44af05` | `unix/`, `MacosSystem`, `Dialect::Macos`, macOS CI |
| 12 | macOS-бэкенд | `ccaedb0` | `pfctl`/`launchd`/кэш/права за engine-гейтом |
| 13 | Публичные материалы | `2a4ec8b` | notices, `third-party-licenses/`, README, CI-проверка |

## Ключевые изменения по областям

### `zen-core` (чистая логика, без ОС)

- Настройки: загрузка/миграции/сохранение, типизированная модель только для
  defaults/known_keys; значения неизвестных ключей сохраняются.
- Runtime builder и коллекции: сборка активного runtime, слияние списков,
  materialized-коллекции, golden-снимок из Python-эталона.
- Компилятор стратегий: переменные лаунчера, продолжения строк, VPN-приоритет,
  game filter, YouTube WS, сервисные расширения, `CapturePlan`.
- Диалекты: `windows` (`\`), `linux`/`macos` (`/`); `--wf-*` только Windows,
  `--qnum` для netfilter; нормализация только path-аргументов, `@` сохраняется.
- `diagnostics.rs`: TCP/HTTP(S)/TLS-пробы как чистые оценки над инъекцией.
- `autotune.rs`: перебор стратегий/порогов и TTL как в Python.
- `mods.rs` / `updates.rs`: нормализация индекса, версии, планирование
  установки/обновления, форматы `installed_mods.json`/`mods_index.json`.
- `tg_proxy.rs`: argv `tg-ws-proxy-rs` v2.7.3, `--dc-ip`, bridge-less режим,
  ссылки `tg://`/`t.me` с `dd<hex>`, предупреждения.

### `zen-platform`

- Трейты процессов, сервисов, firewall, hosts, autostart, capture.
- `windows.rs`: Job Object, WinDivert, `sc.exe`, `taskkill`.
- `linux/`: nftables/iptables, NFQUEUE, systemd, права, кэш, Drop-guard.
- `unix/`: общие POSIX-процессы/группы/kill и `/etc/hosts`.
- `macos/`: `pfctl` anchor-правила, `launchd` (plist, bootstrap/bootout/kill),
  кэш `~/Library/Caches/Zapret-Zen`, проверка прав. Захват/движок — `Unsupported`
  за engine-гейтом.

### `zen-supervisor` / `zen-cli` / `zen-py`

- Реестр действий с прежними именами; протокол JSON-строк.
- Запуск/остановка `zapret` и `tg-ws-proxy`; готовность по логу/порту; ошибки с
  хвостом лога; отсутствие сирот (Job Object / process group).
- `zapret-zen-core` — sidecar; `zapret_zen_core` — PyO3-модуль (настройки,
  runtime, коллекции, команды, hosts, tg-proxy, diagnostics, autotune, mods,
  updates).

### Python UI

- `core_bridge.py`: единый фасад с fallback; в пакетной сборке без флага
  используется Rust при наличии модуля; `ZAPRET_ZEN_CORE=python` явно
  выключает Rust.
- `rust_sidecar.py`: `RustSidecarTransport` (поиск бинаря, JSON-строки, progress,
  EOF→failure, shutdown).
- `backend_worker.py`: `BackendWorkerClient` выбирает sidecar при `=rust`,
  иначе — прежний multiprocessing-воркер; при смерти sidecar — ленивый fallback
  без потери запроса.
- `runtime/tg-ws-proxy/` не изменялся — остаётся fallback.

### CI, фикстуры, документация

- `.gitignore`: runtime-каталоги заякорены (`/data/`, `/mods/`, `/cache/`, …),
  фикстуры `core-rs/.../runtime/{data,mods,cache}` закоммичены.
- CI guard `git ls-files --error-unmatch` в `core-linux` и `core-windows`.
- Джобы: `core-linux`, `core-windows`, `core-macos`, `licenses`.
- Windows-сборка (`scripts/build_nuitka.ps1`, CI и release) собирает
  `zapret_zen_core.pyd` и `zapret-zen-core.exe` до Nuitka и кладёт их рядом с
  `zapret_zen.exe`; шаг `Set up Rust` добавлен в `build-windows-x64` и оба
  Windows-джоба release.
- `THIRD_PARTY_NOTICES.md`, `third-party-licenses/{MIT,LGPL-3.0,GPL-3.0}.txt`,
  `third-party-licenses/NOTICE.md`, `scripts/check_licenses.py`.
- `docs/rust-core-migration.md` и `core-rs/BUILD.md` обновлены.

## Тестирование и проверка

Локально (Windows-хост, 2026-12-05):

```powershell
cd core-rs
cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace

# кросс-проверка платформенного слоя
cargo check --workspace --exclude zapret-zen-core-py --target x86_64-apple-darwin
cargo check --workspace --exclude zapret-zen-core-py --target x86_64-unknown-linux-gnu

# Python
cd ..
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
.venv\Scripts\python.exe scripts\check_licenses.py
```

Результаты:

- `fmt` — чисто; `clippy -D warnings` — чисто (хост, `x86_64-unknown-linux-gnu`,
  `x86_64-apple-darwin`, `--all-targets`).
- `cargo test --workspace` — **252 теста**, 0 падений:
  zen-core 189 + runtime_golden 2 + settings_parity 11,
  zen-platform 4 + 1, zen-supervisor 39, zen-cli 1, zen-py 5.
- macOS- и Linux-таргеты: `cargo check` успешно (без PyO3-крейта — ему нужен
  Python целевой ОС).
- Python: **58 тестов OK**, включая новые `test_rust_sidecar.py` и
  `test_backend_worker_sidecar.py`; мост проверен на пересобранном `.pyd`.
- Живой sidecar: `ping` → `{"pong": true}` через `zapret-zen-core`.
- `scripts/check_licenses.py` → OK; негативный тест («zapret2 is MIT») валится.
- CI выявил 4 падения в платформенных тестах (2 Linux, 2 macOS), которые не
  выполняются на Windows-хосте: двойной префикс `pf`-метки, неверное имя
  nftables-таблицы в фейке и ожидание `! -d` на inbound-правиле. Исправлено в
  `b52a32a`; cross-clippy для обоих таргетов зелёный.
- CI также показал, что пак `nfqws2` не собирался: не хватало LuaJIT/libmnl/
  zlib и вызывалась несуществующая цель `nfqws2` верхнего Makefile. Исправлено
  в `1096de2` (сборка в `nfq2/`, понятная ошибка, без `sudo`). Для
  `sys/capability.h` добавлен `libcap-dev` (`53b09db`).
- На macOS два параллельных golden-теста могли получить один temp-каталог
  из-за грубых часов и испортить `merged_runtime/zapret`; добавлен
  атомарный счётчик (`a6e1b48`).

> CI на GitHub в этой среде не запускался. Конфигурация готова, локальные
> наборы зелёные; зелёность `core-linux`/`core-windows`/`core-macos`/`licenses`
> подтверждает раннер.

## Совместимость и откат

- В пакетной сборке без флага используется Rust-ядро, если модуль собран;
  запуск из исходников без флага остаётся на Python-реализации.
- `ZAPRET_ZEN_CORE=python` принудительно включает Python-путь.
- Форматы `data/settings.json`, `components.json`, `installed_mods.json`,
  `file_overrides.json`, `merge_state.json` остаются совместимыми с Python.
- Имена действий и `component_id` (`zapret`, `tg-ws-proxy`, `dns-manager`) — без
  изменений.
- Откат: выставить `ZAPRET_ZEN_CORE=python` (в исходниках также достаточно
  убрать флаг `rust`).

## Ограничения и известные риски

1. **macOS-движок не работает и не заявлен.** Upstream `zapret2` macOS не
   поддерживает; `pfctl`/`launchd` реализованы, захват пакетов и движок
   возвращают `Unsupported`. Приложение на macOS — UI + `tg-ws-proxy-rs`.
2. **Паритет действий sidecar частичный.** Rust-реестр покрывает ~10 действий;
   остальные при `=rust` возвращают пустой успех. Полный паритет — отдельная
   задача; Python-путь остаётся страховкой.
3. **`runtime/zapret-discord-youtube/LICENSE.txt` отсутствует в репозитории.**
   Условия пака описаны в `THIRD_PARTY_NOTICES.md`; текст MIT пака стоит
   добавить при следующей правке `runtime/`.
4. **GitHub About и внешний сайт** задаются вручную; в репозитории только
   редирект `docs/index.html`.
5. **Реальный CI-прогон** и ручная проверка `pfctl`/`launchctl` на macOS
   остаются за пределами локальной среды.

## Как проверить вручную

```powershell
# 1. Rust-ядро
cd core-rs
cargo build -p zen-core-cli --release
.\target\release\zapret-zen-core.exe --self-test

# 2. Sidecar-транспорт
cd ..
$env:ZAPRET_ZEN_CORE_SIDECAR = (Resolve-Path .\core-rs\target\release\zapret-zen-core.exe).Path
$env:ZAPRET_ZEN_CORE = "rust"
.venv\Scripts\python.exe -c "import time; from zapret_zen.services.rust_sidecar import RustSidecarTransport; t=RustSidecarTransport.try_create('.'); i=t.submit('ping',{}); time.sleep(0.5); print(t.poll()); t.shutdown()"

# 3. Python-набор и лицензии
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
.venv\Scripts\python.exe scripts\check_licenses.py
```

## Чек-лист ревью

- [ ] `cargo fmt --check`, `clippy -D warnings`, `cargo test --workspace` зелёные.
- [ ] Python `unittest discover` и `check_licenses.py` зелёные.
- [ ] `runtime/tg-ws-proxy/` не изменён.
- [ ] Имена действий и `component_id` не менялись.
- [ ] macOS-движок нигде не назван рабочим.
- [ ] `THIRD_PARTY_NOTICES.md` не называет `zapret2` MIT.
- [ ] CI-джобы `core-linux`, `core-windows`, `core-macos`, `licenses` прошли.

## Полный список коммитов (36, от `main`)

```
9bd3feb feat(core): scaffold Rust core workspace with platform traits and PyO3 bridge
8447c07 feat(core): wire native zapret_zen_core bridge with Python fallback
ba65e3a feat(core): port settings migrations to Rust with parity fixtures
aa1f73f docs: align migration plan with zapret2 nfqws2 and capture dialects
3fedb7f feat(core): implement zapret runtime builder and list collections in Rust
0bb5e3c feat(core): compile zapret2 strategies into argv and capture plan
ec6a478 docs: add stage 9 for public materials and license audit
ebc20ef docs: keep prompt index in sync with branch progress
156cb4a docs: point stage 9 at the local site sources
63f957b feat(core): supervise zapret processes behind platform traits
936d5f2 feat(platform): add Linux nfqws2 backend with nftables/iptables capture
c03ffee docs(migration): update roadmap with CI fixes and macOS architecture plan
4979541 fix(ci): unignore runtime fixtures and make dialect tests host-agnostic
99ecf1a feat(core): port diagnostics and autotune to Rust
c44af05 refactor(platform): extract POSIX layer and add macOS skeleton
a74ec22 feat(core): port mods to Rust
ba3aba6 feat(core): supervise tg-ws-proxy-rs
13601fb feat(core): port component updates to Rust
5f106a6 Merge branch 'feat/core-tgproxy' into feat/rust-core-migration
b5c6aa0 Merge branch 'feat/core-domain' into feat/rust-core-migration
5fe924e Merge branch 'feat/platform-macos' into feat/rust-core-migration
0620d1c feat(core): expose tg-proxy, diagnostics, mods and updates through PyO3
c9691c0 ci: give the macOS job a Python for PyO3
2a4ec8b docs: add third-party notices and licence materials
ccaedb0 feat(platform): implement macOS pfctl/launchd backend behind an engine gate
e1fd551 feat(core): add Rust sidecar transport and expand the core bridge
c68e979 Merge branch 'feat/pyo3-rollout' into feat/rust-core-migration
fa95c16 Merge branch 'feat/macos-backend' into feat/rust-core-migration
03acdad Merge branch 'feat/public-materials' into feat/rust-core-migration
023c946 docs(migration): mark stages 7-13 complete
b52a32a fix(platform): repair Linux/macOS platform tests and pf label identity
1096de2 ci: install LuaJIT/netfilter deps and build nfqws2 in nfq2/
978a552 feat(dev): run with the Rust core and build it when missing
53b09db ci: install libcap-dev for the nfqws2 build
a6e1b48 test(core): make runtime golden temp roots unique
11bd93b feat(build): ship the Rust core in Windows builds
```

## Затронутые области (180 файлов)

| Область | Файлов |
|---|---|
| `core-rs/crates/zen-core` | 91 |
| `core-rs/crates/zen-platform` | 24 |
| `core-rs/crates/zen-supervisor` | 6 |
| `core-rs/crates/zen-py` | 3 |
| `core-rs/crates/zen-cli` | 2 |
| `runtime/zapret2-linux` (пак движка) | 14 |
| `src/zapret_zen` (мост/воркер) | 8 |
| `tests/` | 5 |
| CI, docs, scripts, licences | остальное |

## Ссылки

- План и статус: [`docs/rust-core-migration.md`](rust-core-migration.md)
- Сборка и тесты ядра: [`core-rs/BUILD.md`](../core-rs/BUILD.md)
- Linux-движок: [`docs/linux-nfqws2.md`](linux-nfqws2.md)
- Сторонние компоненты: [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md)
