# Обновление с 3.0 (полностью Python) на текущую ветку

В 3.0 самообновление и проверка релизов выполнялись Python-кодом. Сейчас те же
операции выполняет `zen-supervisor`, а Python-слой только передаёт вызовы в
`zapret_zen_core`. Ниже — что именно читает и пишет новая версия и почему
переход с 3.0 не требует ручной миграции данных.

## Что сохраняется без изменений

| Файл | Кто писал в 3.0 | Что читает новая версия | Совместимость |
| --- | --- | --- | --- |
| `cache/update_state.json` | `write_update_state` | `read_update_state`, guard | те же ключи `phase`, `attempts`, `backup_id`, `version`, `updated_at`; неизвестные ключи сохраняются при merge |
| `cache/pending_update/pending_update.json` | `stage_prepared_update` | `staged_update_info` / `consume_staged_update` | те же `temp_root`, `extract_root`, `launch_exe`, `version` |
| `backups/update/<id>/backup.json` | `UpdateBackupManager` | `list_update_backups` / `get_backup` | те же `id`, `version_from`, `created_at`, `size_bytes`, `kind`; при отсутствии метаданных запись восстанавливается из имени и `payload/` |
| `backups/update/<id>/payload/` | `UpdateBackupManager` | restore / rollback | preserve-список (`data`, `mods`, `configs`, `cache`, `logs`, `backups`, `portable.flag`) тот же |
| `cache/installed_build_stamp.json` | `record_installed_build_stamp` | `installed_build_timestamp` | те же `installed_at`, `exe_mtime`; читается только `installed_at` |
| `cache/app_update_check.json` | `_cache_check_result` | `cached_check_result` | те же `checked_at`, `branch`, `result`; TTL и сравнение версии/канала те же |
| `data/settings.json` | Python `SettingsManager` | Python + Rust `SettingsStore` | serde-модель с `#[serde(default)]`; отсутствующие ключи получают значения по умолчанию, неизвестные не теряются |

## Первый переход 3.0 → текущая версия

### Windows (portable/installer)

1. 3.0 скачивает релизный zip и запускает свой PowerShell-апдейтер.
2. Скрипт 3.0 заменяет каталог установки, сохраняя `data`, `mods`, `configs`,
   `cache`, `logs`, `backups`, `portable.flag`, и перезапускает `zapret_zen.exe`.
3. Новая версия стартует, читает оставшийся `update_state.json` в фазе
   `launching`, подтверждает `healthy` после показа окна. Если старт упал,
   новый guard откатывается к бэкапу 3.0 — формат бэкапа совместим.
4. `pending_update` после отката удаляется, чтобы битый пакет не ставился снова.

Риск первого перехода: апдейтер 3.0 проверяет наличие `python3.dll` в новом
пакете. Текущий релиз всё ещё использует Python-UI, поэтому проверка проходит.
Для будущего Rust-UI в новый PowerShell-шаблон уже внесено послабление:
пакет считается валидным, если есть `zapret_zen.exe` **и** либо Python-runtime
(`python3.dll` + `python3*.dll`), либо `zapret-zen-core.exe`. Проверка
`platforms/qwindows.dll` выполняется только для Python-пакета.

### Linux

- `.deb`/`.rpm`: пакетный менеджер заменяет файлы, `data`/`configs`/`mods`
  остаются в профиле пользователя. Новая версия читает те же пути.
- `.tar.gz`: sidecar 3.0 (`zapret-zen-core apply-update`) ждёт выхода UI,
  подменяет каталог и перезапускает `zapret-zen`. Новый релиз содержит тот же
  sidecar, поэтому следующий tar.gz-апдейт работает так же.
- `cache/update_state.json` на Linux не используется ни старой, ни новой
  версией (guard — Windows-only).

### AUR

Обновление выполняет `yay`/`paru`; приложение только показывает инструкцию.
После обновления пакета новая версия стартует с теми же `data`/`configs`.

## Что изменилось в поведении

- Профиль 3.0 переносится из XDG-каталогов (`~/.local/share/Zapret-Zen`,
  `~/.config/Zapret-Zen`) в `~/.zapret-zen` при первом старте. Существующие
  файлы нового профиля не перетираются.
- `installed_mods.json` из 3.0 хранит абсолютный `path` мода. Если после
  переноса он указывает на старый каталог, новая версия при чтении сверяет
  запись по `id` с `~/.zapret-zen/mods` (или `%APPDATA%\Zapret-Zen\mods`) и
  переписывает путь, поэтому установленные моды не пропадают.
- Обновления runtime-компонентов (zapret/tg-ws-proxy) убраны из UI и из
  реестра действий sidecar. Они остались только для разработчика:
  `./dev_run.sh --update-components` (Linux) и
  `dev_run.bat -UpdateComponents` (Windows). Это сделано намеренно: новые
  сборки компонентов меняют раскладку файлов и стратегии и требуют правок
  приложения.
- Оставшиеся обновления приложения используют новый реестр зеркал
  `update_mirrors.json`. Отсутствие кэша реестра у пользователя 3.0 не мешает:
  при первом старте он загружается в фоне, при ошибке используются встроенные
  зеркала.
- `dismissed_component_updates` в настройках сохраняется, но больше не
  используется. Удалять ключ не нужно: это безвредный остаток 3.0.

## Чек-лист перед релизом, на который обновляются пользователи 3.0

1. Имена ассетов не менять: `zapret_zen_<version>_portable_win_x64.zip`,
   `zapret-zen-v<version>-linux-x86_64.{tar.gz,deb,rpm}`.
2. В Windows-zip оставить `zapret_zen.exe`; для Python-сборки — `python3.dll`,
   для Rust-сборки — `zapret-zen-core.exe`.
3. В Linux-tar.gz оставить исполняемый `zapret-zen` в корне payload и sidecar
   `zapret-zen-core`.
4. Не менять схему `update_state.json`, `pending_update.json`, `backup.json`.
5. Проверить `python -m unittest tests.test_update_compat` — тест читает
   файлы в формате 3.0 через новый Rust-слой.
