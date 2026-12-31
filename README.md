# Zapret-Zen

Десктопный менеджер обхода замедлений и блокировок для Windows, Linux и macOS
(macOS — бета). Управляет движком zapret2 (`winws2` / `nfqws2`), Telegram
WS-прокси и наборами стратегий через интерфейс PySide6; вычислительная часть
вынесена в Rust-ядро.

[![Version](https://img.shields.io/github/v/release/peshk0v/Zapret-Zen?style=for-the-badge&logo=github&color=5865F2&label=Версия)](https://github.com/peshk0v/Zapret-Zen/releases)
[![Views](https://img.shields.io/endpoint?url=https://hits.dwyl.com/peshk0v/Zapret-Zen.json&style=for-the-badge&color=42a5f5&label=Просмотров)](https://github.com/peshk0v/Zapret-Zen)
[![Downloads](https://img.shields.io/github/downloads/peshk0v/Zapret-Zen/total?style=for-the-badge&color=2ea44f&label=Скачиваний)](https://github.com/peshk0v/Zapret-Zen/releases)
[![License](https://img.shields.io/github/license/peshk0v/Zapret-Zen?style=for-the-badge&color=E0A96D&label=Лицензия)](LICENSE)

**Скачать:** [GitHub Releases](https://github.com/peshk0v/Zapret-Zen/releases) ·
[SourceForge](https://sourceforge.net/projects/zapret-zen/files/latest/download) ·
[Codeberg](https://codeberg.org/peshk0v/Zapret-Zen/releases) ·
[AUR](https://aur.archlinux.org/packages/zapret-zen-bin)

**Сайт:** <https://zapret-zen.neocities.org/>

<details>
<summary>Скриншоты</summary>

| Главная | Сервисы | Модификации |
| --- | --- | --- |
| ![Главная](assets/screenshot_dashboard_light.png) | ![Сервисы](assets/screenshot_services_light.png) | ![Модификации](assets/screenshot_mods_light.png) |

</details>

## Возможности

- Запуск, остановка и мониторинг статуса движка zapret2: `winws2` на Windows,
  `nfqws2` на Linux и `utunws2` (utun + PF route-to + BPF) на macOS.
- Telegram WS-прокси на `tg-ws-proxy-rs` (на Windows ARM64 пока используется
  Python-фолбэк).
- Блокировка QUIC через системный firewall на Windows и nftables на Linux; на
  macOS — правила PF через запрос прав администратора.
- Управление записями системного `hosts`, в том числе записями из модов.
- Менеджер DNS-пресетов и DoH (Windows; на macOS — системные DNS-серверы через
  запрос прав администратора).
- Автозапуск с системой: задача планировщика с повышением прав на Windows,
  XDG-автозапуск на Linux, LaunchAgent на macOS.
- Работа в системном трее, скрытый старт и уведомления.
- Профили настроек и пресеты сервисов по категориям.
- Доменная маршрутизация внутри одного процесса движка: правила для доменов,
  сервисов и адресов, приоритеты, `pinned` и детерминированное разрешение
  конфликтов.
- Умный автоподбор стратегии по выбранным сервисам с учётом целевых доменов —
  с diff и причинами, без применения без подтверждения.
- Проверки доступности при запуске и по расписанию (каждые 60 минут,
  отключаемо), асинхронный прогресс и отмена.
- Расширенный каталог сервисов с частями и provenance: правила Zapret-Zen дополнены
  производным каталогом NetZapret v1.11.3, пользовательский слой хранится отдельно.
- Наборы стратегий NetZapret 1.8.0 для Windows и Linux, включая отдельную
  YouTube-стратегию.
- Моды сообщества: установка, обновление, включение и отключение; принимаются
  конфиги `.bat` и `.conf`.
- Проверка связности, DNS и целостности runtime-компонентов; логи и диагностические
  отчёты.
- Темы Light, Dark и OLED, настраиваемый акцентный цвет; русский и английский
  интерфейс.
- Обновления через зеркала GitHub, SourceForge и Codeberg с проверкой контрольных
  сумм; обновление для AUR выполняется пакетным менеджером.

Подробности — в [Wiki: Возможности и совместимость](https://github.com/peshk0v/Zapret-Zen/wiki/Возможности-и-совместимость).

Обновление runtime-компонентов (zapret, tg-ws-proxy) намеренно недоступно из
интерфейса: оно часто ломает совместимость. Для разработчиков оставлен
отдельный режим `dev_run.sh --update-components`.

## Поддерживаемые платформы

| Платформа | Архитектуры | Статус | Движок |
| --- | --- | --- | --- |
| Windows 10/11 | x64, arm64 | x64 — поддерживается; arm64 — сборка и CI-проверки на `windows-11-arm`, проверка на физическом ARM64-оборудовании не выполнялась | `winws2` + WinDivert |
| Linux | x86_64, aarch64 (ARM64) | поддерживается | `nfqws2` + nftables (iptables fallback), NFQUEUE |
| macOS 12+ | arm64, x86_64 | бета: автоматическая сборка и smoke-проверка в CI; проверка на физическом Mac ожидается | `utunws2` + utun/PF route-to/BPF (IPv4) |

Linux-сборки x86_64 собраны на Ubuntu 22.04 (glibc 2.35), ARM64 — нативных
aarch64-сборках на Ubuntu 24.04 (glibc 2.39, требование колёс PySide6 6.12).
Для ARM64 нужны дистрибутивы с glibc ≥ 2.39 (Ubuntu 24.04+, Debian 13+,
Fedora 40+); AUR-пакеты пока публикуются только для x86_64.

Ограничения: менеджер DNS и профиль YouTube WS на Windows доступны полностью,
на macOS DNS/hosts/маршруты/PF работают через разовый запрос прав
администратора. На macOS самообновление отключено: новую `.app` устанавливают
вручную или через Homebrew Cask; Touch Bar доступен только на Intel MacBook Pro
из списка поддерживаемых моделей и требует проверки на физическом устройстве.
Windows ARM64 собирается, но нативная проверка на ARM64-оборудовании не
выполнялась, а `tg-ws-proxy-rs` для ARM64 пока отсутствует (используется
Python-фолбэк). Подробности — в
[Wiki: Возможности и совместимость](https://github.com/peshk0v/Zapret-Zen/wiki/Возможности-и-совместимость).

## Установка и запуск

### Windows

Портативная версия:

1. Скачайте `zapret_zen_<version>_portable_win_x64.zip` или
   `..._portable_win_arm64.zip` со страницы
   [Releases](https://github.com/peshk0v/Zapret-Zen/releases).
2. Распакуйте архив в любую папку.
3. Запустите `zapret_zen.exe`.

Инсталлятор:

1. Скачайте `install_zapretzen_<version>_universal.exe`.
2. Запустите мастер установки и подтвердите запрос прав администратора.

Первый запуск движка также требует прав администратора: драйвер WinDivert
устанавливается и настраивается системно. Автозапуск создаёт задачу
планировщика с повышенными правами.

<details>
<summary>Антивирус и SmartScreen</summary>

Приложение использует WinDivert — драйвер перехвата и фильтрации трафика. Его
поведение (загрузка драйвера, перехват пакетов) похоже на действия вредоносного ПО,
поэтому эвристики антивирусов и SmartScreen могут показывать предупреждение.

Загружайте сборки только со страницы Releases или из зеркал SourceForge и
Codeberg. Если антивирус удалил файл, восстановите его из карантина или
переустановите приложение. Проверить файл можно на
[VirusTotal](https://www.virustotal.com/).

</details>

### macOS (бета)

Скачайте `zapret-zen-v<version>-macos-arm64.dmg` (Apple Silicon) или
`zapret-zen-v<version>-macos-x86_64.dmg` (Intel) со страницы
[Releases](https://github.com/peshk0v/Zapret-Zen/releases), откройте DMG и
перетащите `Zapret-Zen.app` в `Applications`. ZIP-архив содержит тот же
бандл. Требуется macOS 12 Monterey или новее.

Homebrew Cask:

```bash
brew tap peshk0v/zapret-zen
brew trust --tap peshk0v/zapret-zen
brew install --cask zapret-zen
```

Бета-сборки устанавливаются вручную из предрелизов или через отдельный Cask
`brew install --cask zapret-zen-beta`. Если релиз собран без секретов
подписи, бандл подписан ad-hoc: для первого запуска может потребоваться
Finder → Control-click → Open. Встроенное самообновление на macOS отключено;
обновляйте приложение заменой `.app` или через `brew upgrade --cask`.

Ограничения macOS-беты: движок `utunws2` реализован и собирается из zapret2,
но перехват на физическом Apple Silicon/Intel Mac ещё требует проверки в
реальном трафике; маршрутизация в перехват — IPv4 через PF `route-to`/utun50;
DNS, hosts, маршруты, PF и запуск движка требуют разового подтверждения прав
администратора; постоянный root-помощник не устанавливается; Touch Bar
поддерживается только на Intel MacBook Pro из списка моделей и пока не проверен
на физическом устройстве.
Подробности — в [`docs/macos-packaging.md`](docs/macos-packaging.md) и
[`docs/macos-networking-backend.md`](docs/macos-networking-backend.md).

### Linux

Установка одной командой (релизы начиная с 3.1):

```bash
curl -fsSL https://github.com/peshk0v/Zapret-Zen/releases/latest/download/install.sh | bash
```

Скрипт определяет дистрибутив и архитектуру, выбирает `.deb`, `.rpm` или
tar.gz, проверяет `SHA256SUMS.txt`, ставит helper, polkit-политику и desktop-
файл. Удаление: та же команда с `bash -s -- --uninstall`.

Homebrew (Linux и macOS) — официальный tap
[`peshk0v/homebrew-zapret-zen`](https://github.com/peshk0v/homebrew-zapret-zen):

```bash
brew tap peshk0v/zapret-zen
brew trust --tap peshk0v/zapret-zen

# Linux: формула (x86_64 или ARM64 — архив выбирается автоматически)
brew install zapret-zen

# macOS: Cask для .app (ARM64 или Intel — архив выбирается автоматически)
brew install --cask zapret-zen
```

На macOS `brew install zapret-zen` без `--cask` относится к Linux-формуле:
графическое приложение ставится только через
`brew install --cask zapret-zen`. Обновление — `brew upgrade zapret-zen` или
`brew upgrade --cask zapret-zen`, удаление — `brew uninstall zapret-zen` или
`brew uninstall --cask zapret-zen` (флаг `--zap` дополнительно удаляет
пользовательские данные macOS). Поддерживаемые платформы, диагностика и
известные ограничения — в [`docs/homebrew.md`](docs/homebrew.md).

Готовые пакеты лежат в [Releases](https://github.com/peshk0v/Zapret-Zen/releases).
Для ARM64 замените `x86_64` на `aarch64` (файлы `Zapret-Zen-aarch64.AppImage`,
`zapret-zen-v<version>-linux-aarch64.{deb,rpm,tar.gz}`):

```bash
# Debian / Ubuntu
sudo apt install ./zapret-zen-v<version>-linux-x86_64.deb

# Fedora / RHEL
sudo dnf install ./zapret-zen-v<version>-linux-x86_64.rpm

# Портативный архив
tar -xzf zapret-zen-v<version>-linux-x86_64.tar.gz
./zapret-zen-<version>-linux-x86_64/zapret-zen

# AppImage (x86_64 или aarch64)
chmod +x Zapret-Zen-<arch>.AppImage
./Zapret-Zen-<arch>.AppImage
```

Arch Linux, AUR (только x86_64; на ARM64 используйте `.deb`, `.rpm`, AppImage
или tar.gz):

```bash
yay -S zapret-zen-bin
```

Требования: `nftables` (или iptables как fallback) и `polkit` с `pkexec`.
При первом запуске helper запускается через polkit; для участников групп
`wheel` и `sudo` пакет устанавливает правило беспарольного запуска, остальные
проходят обычную аутентификацию. Данные и логи находятся в `~/.zapret-zen`,
автозапуск — в `~/.config/autostart/zapret-zen.desktop`. Подробности прав,
polkit и AppImage — в [Wiki: Linux](https://github.com/peshk0v/Zapret-Zen/wiki/Linux)
и [Wiki: Сборка Linux-пакетов](https://github.com/peshk0v/Zapret-Zen/wiki/Сборка-Linux-пакетов).

### Каналы обновлений: stable и beta

Канал встраивается в сборку при её создании (`zapret_zen/build_info.py`, для
macOS также `ZapretZenBuildChannel` в `Info.plist`) и не зависит от способа
установки, каталога, имени файла или пакетного менеджера. Исходное дерево без
сборки явно помечается как `development` и никогда не считается `stable`;
отсутствующие или некорректные метаданные дают `unknown` и также не
классифицируются как stable.

| Канал | Имя приложения | Обновления | Бейдж |
| --- | --- | --- | --- |
| stable | `Zapret-Zen by peshk0v` | только stable-релизы | нет |
| beta | `Zapret-Zen Beta by peshk0v` | только beta-релизы | `BETA` |

Ветка обновлений жёстко привязана к встроенному каналу: stable-сборка не может
переключиться на beta и наоборот, переключатель в настройках заблокирован.
Beta-сборки не могут молча получить stable-релиз. Точное имя используется в
заголовке окна, «О программе», меню, трее, уведомлениях, метаданных бандла и
пакетах; beta дополнительно показывает небольшой бейдж `BETA` в заголовке.
На macOS встроенное обновление отключено для обоих каналов: stable и beta
обновляются только вручную (DMG/ZIP) или через Homebrew Cask, канал при этом
не переключается.

Stable и beta могут устанавливаться рядом: stable сохраняет прежние каталоги
данных и идентификаторы, beta использует отдельные профили и идентификаторы
(`~/.zapret-zen-beta`, `~/Library/Application Support/Zapret-Zen Beta`,
`%APPDATA%\Zapret-Zen Beta`, `com.peshkov.zapret-zen.beta`,
`zapret-zen-beta.desktop`), поэтому данные, автозапуск и обновления не
пересекаются. Пользовательские данные stable при этом не переносятся и не
изменяются. Системные пакеты Linux (AUR/deb/rpm) взаимоисключающие и требуют
удаления одного канала перед установкой другого; портативные сборки,
Homebrew, Windows installer и macOS `.app` могут сосуществовать. В Homebrew
stable — это `zapret-zen`, beta — отдельный `zapret-zen-beta` (formula и cask).

Стабильные релизы публикуются из ветки `main`, зеркалируются в SourceForge и
Codeberg и распространяются через AUR-пакет `zapret-zen-bin`. Тестовый канал и
порядок установки тестовых сборок описаны в
[Wiki: База для разработки](https://github.com/peshk0v/Zapret-Zen/wiki/База-для-разработки).

### Переход с 3.0

Настройки профиля переносятся автоматически. Полный список изменений поведения,
включая обновление runtime-компонентов и привилегии Linux, — в
[Wiki: Обновление с 3.0](https://github.com/peshk0v/Zapret-Zen/wiki/Обновление-с-3.0).

## Документация

- [Wiki: Обзор](https://github.com/peshk0v/Zapret-Zen/wiki/Home) — навигация по
  всей документации.
- [Wiki: Установка](https://github.com/peshk0v/Zapret-Zen/wiki/Установка) — Windows, Linux,
  пакеты, одна команда, каналы обновлений.
- [Wiki: Возможности и совместимость](https://github.com/peshk0v/Zapret-Zen/wiki/Возможности-и-совместимость) —
  функции, платформы, каналы, архитектура.
- [Wiki: Linux](https://github.com/peshk0v/Zapret-Zen/wiki/Linux) — установка, права, polkit,
  автозапуск и диагностика.
- [Wiki: Linux-движок nfqws2](https://github.com/peshk0v/Zapret-Zen/wiki/Linux-движок-nfqws2) —
  nftables, nfqws2, права и отладка.
- [Wiki: Архитектура и внутреннее устройство](https://github.com/peshk0v/Zapret-Zen/wiki/Архитектура-и-внутреннее-устройство) —
  процессы, sidecar, одиночный экземпляр, пути данных.
- [Wiki: Частые проблемы](https://github.com/peshk0v/Zapret-Zen/wiki/Частые-проблемы) —
  типовые ошибки и решения.
- [Wiki: Сервисы](https://github.com/peshk0v/Zapret-Zen/wiki/Сервисы) — каталог сервисов,
  части, provenance.
- [Wiki: Модификации](https://github.com/peshk0v/Zapret-Zen/wiki/Модификации) — установка и создание модов.
- [Wiki: Доменная маршрутизация](https://github.com/peshk0v/Zapret-Zen/wiki/Доменная-маршрутизация) —
  модель правил, каталог, API v1 и хранение.
- [Wiki: Умный автоподбор](https://github.com/peshk0v/Zapret-Zen/wiki/Умный-автоподбор) —
  матрица проверок, предложения, антифлаппинг.
- [Wiki: Обновление с 3.0](https://github.com/peshk0v/Zapret-Zen/wiki/Обновление-с-3.0) —
  миграция настроек и изменений поведения.
- [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) — сторонние компоненты и
  обязательства.
- [`third-party-licenses/NOTICE.md`](third-party-licenses/NOTICE.md) — соответствие
  файлов лицензий компонентам.
- [Wiki: Лицензии и сторонние компоненты](https://github.com/peshk0v/Zapret-Zen/wiki/Лицензии-и-сторонние-компоненты) —
  полный состав компонентов, происхождение, тексты лицензий.

## Частые проблемы

- **Движок не запускается на Linux.** Проверьте, что установлены `nftables` и
  `polkit`, а в сессии доступен агент аутентификации. Логи — в
  `~/.zapret-zen/logs`.
- **YouTube загружается частично.** Запустите диагностику и проверьте выбранную
  стратегию; для проблемных провайдеров используйте умный автоподбор или
  отдельную YouTube-стратегию.
- **Антивирус удаляет файлы (Windows).** См. раздел про WinDivert выше.
- **Приложение не обновляется из AUR-пакета.** Это ожидаемо: обновляйте пакет
  через `yay` / `paru`, самообновление для AUR отключено.

Полный список решений — в
[Wiki: Частые проблемы](https://github.com/peshk0v/Zapret-Zen/wiki/Частые-проблемы).

## Обратная связь

- Ошибки и регрессии: [Issues](https://github.com/peshk0v/Zapret-Zen/issues/new)
- Вопросы и предложения: [Discussions](https://github.com/peshk0v/Zapret-Zen/discussions)
- Новости проекта: [Telegram](https://t.me/zapzen)

## Лицензия и происхождение

Zapret-Zen распространяется под лицензией [MIT](LICENSE).

Сторонние компоненты и обязательства перечислены в [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)
и дополнены текстами в [`third-party-licenses/`](third-party-licenses/); соответствие
«файл ↔ компонент» — в [`third-party-licenses/NOTICE.md`](third-party-licenses/NOTICE.md).
Полный состав и происхождение компонентов —
в [Wiki: Лицензии и сторонние компоненты](https://github.com/peshk0v/Zapret-Zen/wiki/Лицензии-и-сторонние-компоненты).

Zapret-Zen — модификация проекта Zapret Hub (автор goshkow; публичное зеркало:
<https://github.com/klondike0x/Zapret-Hub>). Права авторов upstream-компонентов
сохраняются; приложение не присваивает себе авторство встроенных утилит,
оригинального интерфейса и менеджера.

## Для разработчиков

Матрица Linux-сборок (подробности — в
[`docs/linux-arm64-audit.md`](docs/linux-arm64-audit.md)):

| Цель | Сборщик / runner | Базовая glibc | Артефакты | CI job |
| --- | --- | --- | --- | --- |
| Linux x86_64 | Ubuntu 22.04 x86_64 (native) | 2.35 | `zapret-zen-v<version>-linux-x86_64.{tar.gz,deb,rpm}`, `Zapret-Zen-x86_64.AppImage` | `build-linux-x64` |
| Linux ARM64 / aarch64 | Ubuntu 24.04 ARM64 (`ubuntu-24.04-arm`, native) | 2.39 | `zapret-zen-v<version>-linux-aarch64.{tar.gz,deb,rpm}`, `Zapret-Zen-aarch64.AppImage` | `build-linux-arm64` |

Каждая архитектура собирается только на нативном хосте: `build_linux_bundle.sh`
и `package_linux.py` отказываются маркировать чужую архитектуру. Пакеты
проверяются по содержимому (`e_machine` всех ELF, состав и права staged-файлов,
`.deb` `arm64`/`amd64`, `.rpm` `aarch64`/`x86_64` + legacy cpio+gzip, self-test
Rust-ядра/helper и headless-запуск AppImage).

### CI/CD

Матрица шести целей (Windows x86_64/ARM64, Linux x86_64/ARM64, macOS
ARM64/x86_64) описана в [`docs/ci-testing-matrix.md`](docs/ci-testing-matrix.md).
Каждая цель собирается и тестируется на нативном GitHub-hosted runner;
физическое оборудование, Touch Bar и внешняя бета-проверка macOS учитываются
отдельно и не считаются автоматически пройденными.

Linux-сборки в `.github/workflows/ci.yml` и `.github/workflows/release.yml`
вызывают общий переиспользуемый workflow `.github/workflows/linux-build.yml`
для обеих архитектур (x86_64 и aarch64), а проверки Rust-ядра — общий
`.github/workflows/core-linux.yml`. Windows использует общие
`.github/workflows/core-windows.yml` и `.github/workflows/windows-build.yml`
для x86_64 и ARM64, macOS — `.github/workflows/core-macos.yml` и
`.github/workflows/macos-build.yml`. В вызывающих workflow задаются только
архитектура, нативный runner, GLIBC-baseline (для Linux) и имя артефакта;
шаги сборки и проверки не дублируются.

- `core-linux` (`ubuntu-latest`) и `core-linux-arm64` (`ubuntu-24.04-arm`):
  `cargo fmt --all --check`, `cargo clippy --workspace --all-targets -- -D warnings`,
  `cargo test --workspace`, сборка PyO3-модуля и `nfqws2` нативно.
- `build-linux-x64` (`ubuntu-22.04`) и `build-linux-arm64` (`ubuntu-24.04-arm`):
  сборка бандла и пакетов, `bash -n`/`shellcheck` и `compileall` для Python,
  полный набор Python-тестов, проверка состава `.deb`/`.rpm`/tar.gz/AppImage,
  метаданных архитектуры (`amd64`/`arm64`, `x86_64`/`aarch64`), ELF-архитектуры
  всех бинарников и headless-запуск AppImage на нативном хосте.
- Регрессионные проверки Linux ARM64 — в `tests/test_linux_arm64_regression.py`
  (автозапуск, пути Linuxbrew/Homebrew, старт без лишнего повышения прав,
  определение архитектуры, инициализация Rust Core). Тесты, которым нужен
  реальный AArch64-рантайм, на не-ARM64 хостах пропускаются с явной пометкой
  `UNVERIFIED` и выполняются на `ubuntu-24.04-arm`; статус описан в
  `docs/linux-arm64-audit.md`.

Локальные проверки (на нативном хосте):

```bash
# Rust Core
cd core-rs && cargo fmt --all --check && \
  cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace

# Линтеры скриптов и синтаксис Python
bash -n scripts/install_linux.sh scripts/build_linux_bundle.sh scripts/build_nfqws2.sh
shellcheck -S warning scripts/install_linux.sh scripts/build_linux_bundle.sh scripts/build_nfqws2.sh
python -m compileall -q -f src tests scripts

# Python-тесты (после установки зависимостей и сборки бандла/модуля)
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -p "test_*.py" -v
python -m unittest tests.test_linux_arm64_regression -v
```

Сборка из исходников, упаковка, тесты и CI — в [Wiki: База для разработки](https://github.com/peshk0v/Zapret-Zen/wiki/База-для-разработки)
и по связанным страницам:

- [Wiki: Сборка Linux-пакетов](https://github.com/peshk0v/Zapret-Zen/wiki/Сборка-Linux-пакетов) —
  Nuitka/PyO3, пакеты, AppImage, RPM и GLIBC-baseline.
- [Wiki: Сборка Rust-ядра](https://github.com/peshk0v/Zapret-Zen/wiki/Сборка-Rust-ядра) —
  крейты, сборка и тесты Rust-ядра.
- [Wiki: Архитектура и внутреннее устройство](https://github.com/peshk0v/Zapret-Zen/wiki/Архитектура-и-внутреннее-устройство) —
  процессы, sidecar, одиночный экземпляр и пути данных.
