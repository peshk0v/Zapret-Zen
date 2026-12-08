# Маршрутизация «домен → стратегия»

Ветка: `feat/domain-routing`.

Функция позволяет отправить отдельный список доменов в отдельную стратегию,
не запуская второй процесс движка. Маршруты — это дополнительные профили в
том же argv `winws2`/`nfqws2`, separated `--new`. Движок проверяет профили
строго по порядку и применяет первый совпавший, поэтому узкие маршруты стоят
**до** широких профилей базовой стратегии (`list-general` и т.п.).

## Настройки

`data/settings.json`:

```json
"routing_rules": [
  {
    "id": "youtube",
    "enabled": true,
    "hostlist": ["googlevideo.com", "youtube.com"],
    "strategy_id": "base|zapret-zen-youtube.bat",
    "sections": []
  }
]
```

| Поле | Значение |
| --- | --- |
| `id` | Уникальный идентификатор правила (используется в `--name=routing:<id>` и в логах). |
| `enabled` | Выключенное правило хранится, но не применяется. |
| `hostlist` | Домены. Регистр и пробелы нормализуются, дубликаты убираются. Punycode (`xn--…`), без схемы и пути. |
| `strategy_id` | `<bundle>|<script>` — тот же id, что у `list_zapret_generals()`. |
| `sections` | Необязательный фильтр профилей стратегии: `tcp:443`, `udp:443`, `l7:stun` или голый порт `443`. Пусто — все профили. |

Ключ отсутствует в старом файле → `[]`, миграция не нужна. Загрузчик Rust
знает ключ (`AppSettings::known_keys`), поэтому не выбрасывает его при
перезаписи `settings.json`. Некорректные записи не ломают файл: они
отбрасываются/поясняются при композиции.

## Как собирается команда

`zapret_zen/services/strategy_composer.py` — чистые функции, без I/O:

```python
compose(base_argv, rules, strategies) -> argv
compose_with_report(base_argv, rules, strategies) -> ComposeResult
```

`strategies` — отображение `strategy_id → argv` (без имени исполняемого файла).

1. **Граница глобальных аргументов.** Всё до первого профильного маркера
   (`--filter-*`, `--hostlist*`, `--ipset*`, `--name=`, `--payload=`,
   `--lua-desync=`, `--in-range=`, `--out-range=`, `--template=`, `--import=`)
   считается глобальным (`--wf-*`, `--qnum=`, `--lua-init=`, `--blob=` …).
2. **Профили правила.** Из argv стратегии правила берутся рабочие профили
   (секции `--template=` исключаются). `--import=` разворачивается шаблонами
   этой же стратегии, а при их отсутствии — шаблонами базовой. Поэтому
   маршрут не зависит от того, что шаблоны базовой стратегии объявлены позже.
3. **Фильтры.** Включающие списки стратегии (`--hostlist=`,
   `--hostlist-domains=`, `--hostlist-auto=`, `--ipset=`, `--ipset-ip=`)
   заменяются на `--hostlist-domains=<домены правила>`, иначе `list-general`
   расширил бы маршрут. Исключающие списки (`--hostlist-exclude=`,
   `--ipset-exclude=`) сохраняются. `--name=` заменяется на
   `--name=routing:<id>`.
4. **Глобальные аргументы.** Порты `--wf-tcp-out/--wf-udp-out/--wf-tcp-in/
   --wf-udp-in` объединяются; `--qnum` остаётся ровно один; `--lua-init=` и
   `--blob=` из стратегии маршрута добавляются, если таких ещё нет. Прочие
   глобальные аргументы маршрута не подмешиваются — в лог пишется
   предупреждение `dropped-global`.
5. **Порядок.** `<глобальные> <маршрут 1> --new <маршрут 2> --new <базовые
   профили>`. Правила идут в порядке таблицы; домен, встретившийся раньше,
   из следующих правил убирается.

Без применимых правил возвращается исходный argv **без изменений** — старые
сценарии запускаются как раньше.

Проверки (`validate_rules` → `RoutingIssue`): пустой список доменов, битые
домены, неизвестная стратегия, стратегия без профилей, повтор id, дубли
доменов, несуществующая секция. Ошибки пропускают правило, предупреждения
применяют его и пишутся в лог (`Routing rule skipped` / `Routing rule
warning`).

## Запуск через файл аргументов

Составная команда легко превышает лимиты Windows (`CreateProcess` ≈ 32767
символов, `cmd` 8191). Движок принимает `@<config_file>` единственным
аргументом и читает остальное из файла. Поэтому `_spawn_zapret_engine` пишет
`active_root/command.args` и запускает `[exe, "@<abs path>"]`
(`zapret_zen/services/engine_args.py`).

- Аргументы пишутся по одному в строке с shell-совместимым квотированием.
- `--qnum` остаётся в файле.
- Linux: capture-порты по-прежнему передаются привилегированному helper'у
  явно (`--capture-tcp/--capture-udp`); helper дополнительно читает
  `@command.args` для `--qnum` и `--nz_first2`, а после копирования runtime в
  `/var/cache/zapret-zen` переписывает пути внутри файла на staged-копию.
- Перед запуском в лог пишется путь `command.args` и число аргументов;
  helper пишет развёрнутый argv.

## Диагностика и автоподбор

`_apply_routing_rules` применяется в `_start_zapret` (обычный запуск). В
диагностике и «Find best configuration» выставлен
`_diagnostic_runtime_override`, и маршруты **не применяются**: автоподбор
сравнивает чистые стратегии, иначе результат зависел бы от сохранённых
маршрутов. В лог пишется debug-сообщение `Routing rules skipped during
diagnostics`. В отчёт `run_settings_diagnostics` добавляется ключ `routing`
(число правил/стратегий и сами правила) — `describe_routing_rules()`.

## Как проверить

```bash
python -m unittest tests.test_strategy_composer tests.test_engine_args -v
python -m unittest tests.test_routing_integration tests.test_privileged_helper -v
QT_QPA_PLATFORM=offscreen python -m unittest tests.test_routing_ui -v
python -m unittest discover -s tests -p 'test_*.py'
cd core-rs && cargo test --workspace
```

Проверка на живом движке (Linux, `nfqws2` v1.0.8 из
`scripts/build_nfqws2.sh`):

```bash
# 1. Собрать базовый argv general.bat и argv стратегии маршрута.
# 2. compose() с правилом на googlevideo.com.
# 3. Развернуть аргументы и прогнать без root:
runtime/zapret2-linux/bin/nfqws2 --dry-run <composed argv>
# => "command line parameters verified", rc 0

# 4. Проверить сам файл аргументов:
#    записать [--dry-run, *composed argv] в command.args
runtime/zapret2-linux/bin/nfqws2 @/path/to/command.args
# => rc 0, "command line parameters verified"
```

На этой ветке оба шага выполнены на Linux: составная команда из 183
аргументов, `--dry-run` вернул 0 и `command line parameters verified`.
Windows-запуск вживую не проверялся (нет VM).

## Известные ограничения

- Маршрут использует Lua/blob-окружение базовой стратегии. Если стратегия
  правила из другого бандла требует уникальных `--lua-init`/`--blob`, они
  добавляются автоматически; остальные её глобальные аргументы
  отбрасываются с предупреждением. Практически надёжны маршруты внутри одного
  бандла.
- Расширения выбранных сервисов (`_apply_selected_service_command_extensions`)
  и VPN-приоритет (`_apply_vpn_priority_to_command`) применяются к базовой
  команде и не дублируются в профилях маршрутов.
- `sections` хранятся и учитываются композером, но в UI пока нет редактора
  секций: правило по умолчанию берёт все профили стратегии.
- Изменения таблицы применяются при следующем запуске Zapret; работающий
  движок не перезапускается автоматически.
- Семантика `--import=` аппроксимируется вставкой тела шаблона на место
  импорта: для генерируемого argv это эквивалентно слиянию простых и
  списочных параметров, но не является полным интерпретатором шаблонов.
