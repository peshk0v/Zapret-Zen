# Zapret-Zen

Десктопное приложение для управления обходом замедлений и блокировок на Windows,
Linux и macOS (macOS — бета). Запускает движок zapret2, Telegram WS-прокси,
стратегии и моды через понятный интерфейс.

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

- Запуск, остановка и мониторинг движка zapret2 на Windows, Linux и macOS.
- Telegram WS-прокси.
- Блокировка QUIC через системный firewall, nftables или PF.
- Управление системным `hosts` и записями из модов.
- DNS-пресеты и DoH, системные DNS-серверы.
- Автозапуск с системой, работа в трее, скрытый старт и уведомления.
- Профили настроек и пресеты сервисов по категориям.
- Доменная маршрутизация: правила для доменов, сервисов и адресов.
- Умный автоподбор стратегии с проверкой доступности и подтверждением перед
  применением.
- Каталог сервисов, моды сообщества и наборы стратегий NetZapret.
- Проверка связности, DNS и целостности компонентов, логи и диагностика.
- Темы Light, Dark и OLED, настраиваемый акцент, русский и английский язык.
- Обновления через GitHub, SourceForge и Codeberg с проверкой контрольных сумм;
  для AUR обновление выполняется пакетным менеджером.

Подробнее — в
[Wiki: Возможности и совместимость](https://github.com/peshk0v/Zapret-Zen/wiki/Возможности-и-совместимость).

## Поддерживаемые платформы

| Платформа | Архитектуры | Движок | Статус |
| --- | --- | --- | --- |
| Windows 10/11 | x64, ARM64 | `winws2` + WinDivert | x64 поддерживается; ARM64 — сборка и CI-проверки без проверки на физическом ARM64 |
| Linux | x86_64, ARM64 | `nfqws2` + nftables/NFQUEUE | поддерживается |
| macOS 12+ | arm64, x86_64 | `utunws2` + PF/utun/BPF (IPv4) | бета: сборка и smoke-проверка в CI, проверка на физическом Mac ожидается |

Нюансы:

- Linux ARM64 требует glibc 2.39+ (Ubuntu 24.04+, Debian 13+, Fedora 40+);
  AUR-пакет доступен только для x86_64.
- На Windows ARM64 используется Python-фолбэк для Telegram WS-прокси.
- На macOS DNS, hosts, маршруты, PF и запуск движка требуют разового подтверждения
  прав администратора; постоянный root-помощник не устанавливается.
  Самообновление отключено — новую `.app` ставят вручную или через Homebrew Cask.
  Touch Bar поддерживается только на отдельных Intel MacBook Pro и пока требует
  проверки на физическом устройстве.

## Установка

### Windows

Скачайте со страницы [Releases](https://github.com/peshk0v/Zapret-Zen/releases)
портативный архив `zapret_zen_<version>_portable_win_x64.zip` (или
`..._arm64.zip`) либо инсталлятор
`install_zapretzen_<version>_universal.exe`.

Для портативной версии распакуйте архив и запустите `zapret_zen.exe`; для
установки запустите инсталлятор и следуйте мастеру. При первом запуске движка
потребуются права администратора.

SmartScreen и антивирусы могут предупреждать из-за WinDivert — это ожидаемо.
Подробности и решения — в
[Wiki: Частые проблемы](https://github.com/peshk0v/Zapret-Zen/wiki/Частые-проблемы).

### macOS (бета)

Скачайте `zapret-zen-v<version>-macos-arm64.dmg` (Apple Silicon) или
`zapret-zen-v<version>-macos-x86_64.dmg` (Intel) со страницы
[Releases](https://github.com/peshk0v/Zapret-Zen/releases), откройте DMG и
перетащите `Zapret-Zen.app` в `Applications`. Требуется macOS 12 Monterey или
новее.

Homebrew Cask:

```bash
brew tap peshk0v/zapret-zen
brew trust --tap peshk0v/zapret-zen
brew install --cask zapret-zen
```

Если сборка подписана ad-hoc, при первом запуске может понадобиться
Finder → Control-click → Open. Встроенное самообновление на macOS отключено:
обновляйте приложение заменой `.app` или через `brew upgrade --cask`.

### Linux

Быстрая установка одной командой:

```bash
curl -fsSL https://github.com/peshk0v/Zapret-Zen/releases/latest/download/install.sh | bash
```

Скрипт сам определит дистрибутив и архитектуру, выберет пакет, проверит
контрольные суммы и установит приложение. Удаление:

```bash
curl -fsSL https://github.com/peshk0v/Zapret-Zen/releases/latest/download/install.sh | bash -s -- --uninstall
```

Готовые `.deb`, `.rpm`, `.tar.gz` и AppImage лежат в
[Releases](https://github.com/peshk0v/Zapret-Zen/releases); для ARM64
используйте файлы `aarch64`. Arch Linux (AUR, только x86_64):

```bash
yay -S zapret-zen-bin
```

Требования: `nftables` (или iptables как fallback) и `polkit` с `pkexec`.
Установка через Homebrew возможна на Linux и macOS — команды и детали в
[Wiki: Homebrew](https://github.com/peshk0v/Zapret-Zen/wiki/homebrew).
Подробности установки, прав и запуска — в
[Wiki: Установка](https://github.com/peshk0v/Zapret-Zen/wiki/Установка) и
[Wiki: Linux](https://github.com/peshk0v/Zapret-Zen/wiki/Linux).

## Документация

- [Wiki: Обзор](https://github.com/peshk0v/Zapret-Zen/wiki/Home) — навигация по
  документации.
- [Wiki: Установка](https://github.com/peshk0v/Zapret-Zen/wiki/Установка) —
  Windows, Linux, macOS, пакеты и Homebrew.
- [Wiki: Возможности и совместимость](https://github.com/peshk0v/Zapret-Zen/wiki/Возможности-и-совместимость) —
  функции и платформы.
- [Wiki: Частые проблемы](https://github.com/peshk0v/Zapret-Zen/wiki/Частые-проблемы) —
  типовые ошибки и решения.
- [Wiki: Homebrew](https://github.com/peshk0v/Zapret-Zen/wiki/homebrew) —
  установка через Homebrew на Linux и macOS.
- [Wiki: macOS packaging](https://github.com/peshk0v/Zapret-Zen/wiki/macos-packaging) и
  [Wiki: macOS networking backend](https://github.com/peshk0v/Zapret-Zen/wiki/macos-networking-backend) —
  подробности macOS-версии.
- [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) и
  [`third-party-licenses/NOTICE.md`](third-party-licenses/NOTICE.md) — сторонние
  компоненты и лицензии.

## Частые проблемы

- **Движок не запускается на Linux.** Проверьте, что установлены `nftables` и
  `polkit`, а в сессии доступен агент аутентификации. Логи находятся в
  `~/.zapret-zen/logs`.
- **YouTube загружается частично.** Запустите диагностику, проверьте выбранную
  стратегию или воспользуйтесь умным автоподбором.
- **Антивирус удаляет файлы в Windows.** Подробности про WinDivert и исключения —
  в [Wiki: Частые проблемы](https://github.com/peshk0v/Zapret-Zen/wiki/Частые-проблемы).
- **AUR-пакет не обновляется из приложения.** Это ожидаемо: обновляйте его через
  `yay` или `paru`.

## Обратная связь

- Ошибки и регрессии: [Issues](https://github.com/peshk0v/Zapret-Zen/issues/new)
- Вопросы и предложения: [Discussions](https://github.com/peshk0v/Zapret-Zen/discussions)
- Новости проекта: [Telegram](https://t.me/zapzen)

## Лицензия и происхождение

Zapret-Zen распространяется под лицензией [MIT](LICENSE).

Сторонние компоненты и обязательства перечислены в
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) и дополнены текстами в
[`third-party-licenses/`](third-party-licenses/); соответствие «файл ↔ компонент» —
в [`third-party-licenses/NOTICE.md`](third-party-licenses/NOTICE.md).

Zapret-Zen — модификация проекта Zapret Hub (автор goshkow; публичное зеркало:
<https://github.com/klondike0x/Zapret-Hub>). Права авторов upstream-компонентов
сохраняются; приложение не присваивает себе авторство встроенных утилит,
оригинального интерфейса и менеджера.
