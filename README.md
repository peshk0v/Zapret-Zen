# Zapret-Zen

Десктопный менеджер обхода замедлений и блокировок для Windows и Linux.
Управляет движком zapret2 (`winws2` / `nfqws2`), Telegram WS-прокси и наборами
стратегий через интерфейс PySide6; вычислительная часть вынесена в Rust-ядро.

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

### Обход и сеть

- Запуск, остановка и мониторинг статуса движка zapret2: `winws2` на Windows,
  `nfqws2` на Linux.
- Telegram WS-прокси на `tg-ws-proxy-rs`.
- Блокировка QUIC через системный firewall на Windows и nftables на Linux.
- Управление записями системного `hosts`, в том числе записями из модов.
- Менеджер DNS-пресетов и DoH (Windows).
- Автозапуск с системой: задача планировщика с повышением прав на Windows,
  XDG-автозапуск на Linux.
- Работа в системном трее, скрытый старт и уведомления.

### Конфигурация и стратегии

- Профили настроек и пресеты сервисов по категориям.
- Автоподбор стратегии по выбранным сервисам и умный автоподбор по полной
  матрице стратегий.
- Доменная маршрутизация внутри одного процесса движка, без второго экземпляра
  `winws2` / `nfqws2`: правила для доменов, сервисов и адресов, приоритеты,
  `pinned`, источники `user` / `migration` / `smart` и детерминированное
  разрешение конфликтов.
- Умный автоподбор: перебор матрицы стратегий по целевым доменам, выбор базовой
  стратегии и правил `домен → стратегия` для непокрытых доменов. Показывает
  предложение с diff и причинами, применяет изменения только после подтверждения
  и защищает от частых переключений (антифлаппинг).
- Проверки доступности при запуске, по расписанию (каждые 60 минут, отключаемо)
  и вручную; асинхронный прогресс, отмена и история изменений.
- Расширенный каталог сервисов с частями, группами и provenance: правила
  Zapret-Zen дополнены производным каталогом NetZapret v1.11.3, а
  пользовательский слой хранится отдельно.
- Прогресс автотеста по конфигурациям.
- Наборы стратегий NetZapret 1.8.0 для Windows и Linux, включая отдельную
  YouTube-стратегию.
- Моды сообщества: установка, обновление, включение и отключение; принимаются
  конфиги `.bat` и `.conf`.

### Диагностика

- Проверка связности, DNS и целостности runtime-компонентов.
- Логи приложения и движка, диагностические отчёты.

### Интерфейс и обновления

- Темы Light, Dark и OLED, настраиваемый акцентный цвет.
- Русский и английский интерфейс.
- Обновления приложения через зеркала GitHub, SourceForge и Codeberg с
  проверкой контрольных сумм.
- Определение способа установки (portable, `.deb`, `.rpm`, tar.gz, AUR) и
  запрет несовместимого самообновления; для AUR обновление выполняется
  пакетным менеджером.

Обновление runtime-компонентов (zapret, tg-ws-proxy) намеренно недоступно из
интерфейса: оно часто ломает совместимость. Для разработчиков оставлен
отдельный режим `dev_run.sh --update-components`.

## Поддерживаемые платформы и архитектура

### Матрица платформ

| Платформа | Архитектуры | Статус | Движок |
| --- | --- | --- | --- |
| Windows 10/11 | x64, arm64 | поддерживается | `winws2` + WinDivert |
| Linux | x86_64 | поддерживается | `nfqws2` + nftables (iptables fallback), NFQUEUE |
| macOS | — | не выпускается | движок не поддерживается; доступны интерфейс и `tg-ws-proxy-rs` |

### Как устроено

```
PySide6 UI (Python)
      │  JSON-команды
      ▼
zapret-zen-core (Rust sidecar)
      │
      ├── zen-api         типизированный контракт API v1 для маршрутизации
      ├── zen-core        доменная логика: настройки, стратегии, маршрутизация, каталог, моды, обновления
      ├── zen-platform    платформенный слой: nftables, WinDivert, launchd, пути
      ├── zen-supervisor  управление компонентами, процессами и RoutingService
      ├── zen-cli         sidecar-интерфейс (legacy + API v1) и apply-update
      ├── zen-privileged  привилегированный helper для Linux
      └── zen-py          PyO3-модуль zapret_zen_core для вызовов без IPC
```

Python-воркер удалён: интерфейс общается с обязательным Rust-sidecar, а
PyO3-модуль используется для быстрых локальных вызовов. Каталог данных один на
пользователя: `%APPDATA%\Zapret-Zen` на Windows и `~/.zapret-zen` на Linux;
установленные в `/usr/lib` файлы доступны только для чтения.

### Права и автозапуск на Linux

Интерфейс никогда не запускается от root. Единственная привилегированная
точка — `zapret-zen-privileged serve-privileged`, запускаемая через `pkexec`;
она открывает Unix-сокет с правами `0600` и проверяет `SO_PEERCRED` на каждом
запросе. Helper переживает закрытие интерфейса, поэтому следующий запуск не
требует пароля снова; бездействующий процесс завершается по таймауту, а при
исчезновении процесса-инициатора останавливает движок и снимает правила.
Если `nfqws2` завершился сам, helper в течение одного опроса замечает это,
снимает таблицу `inet zapret_zen` и удаляет временный runtime, не дожидаясь
таймаута; при ошибке запуска правила также откатываются.

### Один экземпляр приложения

GUI использует `QLocalServer`/`QLocalSocket` с постоянным именем на
пользователя (`zapret_zen_single_instance_v1_<uid>`), не зависящим от пути к
исполняемому файлу. Это важно для AppImage: каждый запуск монтируется в новый
`/tmp/.mount_*`, поэтому привязка к `sys.executable` создавала бы новый
экземпляр при каждом старте. Сокет занимается до bootstrap, поэтому два
одновременных запуска не могут оба создать Rust Core. Повторный запуск
отправляет `SHOW` (или `PING` при автозапуске), существующее окно
восстанавливается из трея; устаревший сокет удаляется только после проверки,
что за ним нет живого слушателя.

Пакет устанавливает правило polkit `49-zapret-zen.rules`: участники групп
`wheel` (Arch, Fedora) и `sudo` (Debian, Ubuntu) запускают helper без пароля.
Остальные пользователи проходят обычную аутентификацию по
`org.zapretzen.policy`. Пароль нигде не хранится.

<details>
<summary>Почему не setcap на nfqws2</summary>

`CAP_NET_ADMIN` и `CAP_NET_RAW` закрывают только захват пакетов. Helper также
пишет `/etc/hosts`, вызывает `sysctl` и `modprobe`, раскладывает runtime в
`/var/cache/zapret-zen`; для этого нужен root-контекст. Кроме того,
capabilities сбрасываются при замене бинарника обновлением, поэтому их
пришлось бы выдавать заново после каждого релиза. Подробнее —
[Wiki: Linux-движок nfqws2](https://github.com/peshk0v/Zapret-Zen/wiki/Linux-движок-nfqws2).

</details>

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

### Linux

Установка одной командой (релизы начиная с 3.1):

```bash
curl -fsSL https://github.com/peshk0v/Zapret-Zen/releases/latest/download/install.sh | bash
```

Скрипт определяет дистрибутив и архитектуру, выбирает `.deb`, `.rpm` или
tar.gz, проверяет `SHA256SUMS.txt`, ставит helper, polkit-политику и desktop-
файл. Удаление: та же команда с `bash -s -- --uninstall`.

Готовые пакеты лежат в [Releases](https://github.com/peshk0v/Zapret-Zen/releases):

```bash
# Debian / Ubuntu
sudo apt install ./zapret-zen-v<version>-linux-x86_64.deb

# Fedora / RHEL
sudo dnf install ./zapret-zen-v<version>-linux-x86_64.rpm

# Портативный архив
tar -xzf zapret-zen-v<version>-linux-x86_64.tar.gz
./zapret-zen-<version>-linux-x86_64/zapret-zen
```

Arch Linux, AUR:

```bash
yay -S zapret-zen-bin
```

PKGBUILD для локальной сборки из исходников лежит в
`packaging/aur/zapret-zen-source`; в AUR этот пакет не опубликован.

Требования: `nftables` (или iptables как fallback) и `polkit` с `pkexec`.
Остальные библиотеки подтягиваются зависимостями пакета. При первом запуске
helper запускается через polkit; для участников групп `wheel` и `sudo` пакет
устанавливает правило беспарольного запуска, остальные проходят обычную
аутентификацию. Данные и логи находятся в `~/.zapret-zen`, автозапуск — в
`~/.config/autostart/zapret-zen.desktop`.

### Каналы обновлений

Стабильные релизы публикуются из ветки `main`, зеркалируются в SourceForge и
Codeberg и распространяются через AUR-пакет `zapret-zen-bin`. В настройках
приложения можно выбрать канал обновлений (Update branch); для обычной работы
используйте Stable. Тестовый канал и порядок установки тестовых сборок описаны
в [вики](https://github.com/peshk0v/Zapret-Zen/wiki/%D0%91%D0%B0%D0%B7%D0%B0-%D0%B4%D0%BB%D1%8F-%D1%80%D0%B0%D0%B7%D1%80%D0%B0%D0%B1%D0%BE%D1%82%D0%BA%D0%B8).

### Переход с 3.0

Настройки профиля переносятся автоматически. Полный список изменений
поведения, включая обновление runtime-компонентов и привилегии Linux, —
в [Wiki: Обновление с 3.0](https://github.com/peshk0v/Zapret-Zen/wiki/Обновление-с-3.0).

## Сборка из исходников

### Требования

| Компонент | Версия / примечание |
| --- | --- |
| Python | 3.11 или новее |
| Rust | 1.85 или новее (edition 2024) |
| maturin | для сборки PyO3-модуля `zapret_zen_core` |
| Nuitka | для сборки Windows/Linux-бандлов |
| Linux | `build-essential`, `pkg-config`, `patchelf`, `rpm`, `rpm-build`, `dpkg-dev`, `squashfs-tools`, `desktop-file-utils`, `libarchive-tools`, `libnetfilter-queue-dev`, `libnfnetlink-dev`, `libmnl-dev`, `libcap-dev`, `libluajit-5.1-dev`, `zlib1g-dev`, `libpcap-dev`, `python3-dev`, а также runtime-библиотеки Qt/X11 (см. «Пакеты Linux») |
| Windows | MSVC, Inno Setup 6 (для установщика) |

Точные пакеты для конкретного дистрибутива и разбор сборки `nfqws2` —
в [Wiki: Linux-движок nfqws2](https://github.com/peshk0v/Zapret-Zen/wiki/Linux-движок-nfqws2).

### Быстрый запуск

Linux:

```bash
./dev_run.sh          # интерактивное меню
./dev_run.sh --auto   # собрать Rust и запустить приложение
./dev_run.sh --check  # проверить окружение и ядро
```

Windows:

```bat
dev_run.bat
```

или напрямую:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev_run.ps1 -Auto
```

`dev_run` создаёт `.venv`, ставит зависимости (`pip install -e .[dev]`),
собирает Rust-sidecar и helper, при необходимости собирает `nfqws2` и
запускает приложение.

<details>
<summary>Флаги dev_run</summary>

`dev_run.sh`:

| Флаг | Действие |
| --- | --- |
| `--auto` | собрать и запустить без меню |
| `--check` | проверить окружение и ядро |
| `--reinstall` | переустановить Python-зависимости |
| `--rebuild` | пересоздать `.venv` с нуля |
| `--rebuild-rust` | пересобрать Rust-модуль и helper |
| `--update-components` | обновить runtime-компоненты (для разработчика) |
| `--ref=REF` | ветка или тег для обновления компонентов |
| `--console` | принят для совместимости с `dev_run.ps1` |
| `--help` | справка |

`scripts/dev_run.ps1`: `-Auto`, `-Check`, `-Reinstall`, `-Rebuild`,
`-RebuildRust`, `-UpdateComponents`, `-Console`, `-PythonCore`.

</details>

### Пакеты Linux

Linux-пакеты и AppImage собираются в среде **Ubuntu 22.04 LTS (glibc 2.35)** —
самом старом ещё поддерживаемом LTS, на котором запускается тестер каталога
AppImage. Сборка на новом хосте (Ubuntu latest, Fedora 43, Bazzite) даёт
бинарники, требующие GLIBC 2.38/2.43, и они не запускаются на Ubuntu 22.04 и
других старых дистрибутивах. В CI используется `runs-on: ubuntu-22.04`;
локально — контейнер Ubuntu 22.04 с Python 3.11 (тот же `actions/setup-python`
build для 22.04):

```bash
# Один раз: rootfs/контейнер Ubuntu 22.04, Python 3.11 и зависимости
podman run -d --name zapret-build ubuntu:22.04 sleep infinity
podman exec zapret-build bash -lc '
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    build-essential pkg-config patchelf rpm squashfs-tools desktop-file-utils \
    libarchive-tools libnetfilter-queue-dev libnfnetlink-dev libmnl-dev \
    libcap-dev libluajit-5.1-dev zlib1g-dev libpcap-dev python3-dev \
    libgl1 libegl1 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 \
    libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-randr0 \
    libxcb-render-util0 libxcb-xinerama0 libxcb-xfixes0 libsm6 libice6 \
    libfontconfig1 libfreetype6 libdbus-1-3 libgtk-3-0 libcups2 \
    libwayland-cursor0 libwayland-egl1
  # Rust: rustup или пакет rustc/cargo; Python 3.11: actions/setup-python
  # tarball python-3.11.x-linux-22.04-x64 или deadsnakes.
'

# Сборка всех форматов
podman exec zapret-build bash -lc '
  cd /work &&
  source /opt/venv/bin/activate &&
  PYTHON=python VERSION=3.1 PACKAGE_FORMATS=all \
  bash scripts/build_linux_bundle.sh
'
```

На Ubuntu CI те же пакеты ставятся через `apt-get` (см.
`.github/workflows/release.yml`). Переменные: `PYTHON`, `VERSION`, `ARCH`,
`OUTPUT_DIR`, `RELEASE_DIR`, `PACKAGE_FORMATS`, `SKIP_NFQWS2`, `APPIMAGETOOL`,
`APPIMAGE_GLIBC_BASELINE` (по умолчанию `2.35`).

`scripts/package_linux.py` при проверке AppImage сканирует все ELF внутри
`squashfs-root` (`readelf -V`/`objdump -T`) и **останавливает сборку**, если
Nuitka-бинарник, `libpython`, PyO3-модуль `zapret_zen_core*.so`, Rust-ядро,
helper, `nfqws2` или любая собранная библиотека требует GLIBC новее
`APPIMAGE_GLIBC_BASELINE`. Проверяются и Python-расширения, и нативные
библиотеки из `usr/lib`.

Скрипт собирает Nuitka-бандл, PyO3-модуль, sidecar `zapret-zen-core` и
`zapret-zen-privileged`, `nfqws2` и выпускает:

- `release/zapret-zen-v<version>-linux-x86_64.tar.gz`;
- `release/zapret-zen-v<version>-linux-x86_64.deb`;
- `release/zapret-zen-v<version>-linux-x86_64.rpm`;
- `release/Zapret-Zen-x86_64.AppImage`.

Во все пакеты обязан попасть настоящий Rust Core: sidecar `zapret-zen-core`,
PyO3-модуль `zapret_zen_core*.so`, helper `libexec/zapret-zen-privileged` и
`runtime/zapret2-linux/bin/nfqws2` с библиотеками. `scripts/package_linux.py`
проверяет наличие и формат ELF до упаковки и содержимое готовых tar/deb/rpm
(AppImage распаковывается и проверяется) после неё; отсутствие ядра или
неудачный `--self-test` останавливают сборку. Перед сборкой Nuitka очищает все
старые `*.dist`, чтобы не упаковать устаревший бандл.

#### RPM и rpm-ostree

В вызов `rpmbuild` явно передаются:

```text
--define "_rpmformat 4"
--define "_binary_payload w9.gzdio"
```

Иначе RPM 6 (Ubuntu 26.04) создаёт формат v6 с zstd, который `rpm-ostree` на
Fedora Atomic/Bazzite не читает через libarchive. Проверка:

```bash
file release/zapret-zen-v3.1-linux-x86_64.rpm   # RPM v3.0 bin (legacy v4)
rpm -qp --qf '%{PAYLOADFORMAT} %{PAYLOADCOMPRESSOR} %{SIZE} %{ARCHIVESIZE}\n' \
  release/zapret-zen-v3.1-linux-x86_64.rpm       # cpio gzip <size> <archive>
rpm -qpl release/zapret-zen-v3.1-linux-x86_64.rpm | grep -E 'zapret-zen-core|zapret_zen_core'
bsdtar -tf release/zapret-zen-v3.1-linux-x86_64.rpm | head
rpm2cpio release/zapret-zen-v3.1-linux-x86_64.rpm | cpio -it | wc -l
```

#### AppImage

`Zapret-Zen-x86_64.AppImage` (пока только x86_64) содержит AppDir с `AppRun`,
`.desktop`, иконкой, `usr/lib/zapret-zen` (Nuitka standalone: Python, PySide6 и
Qt-плагины) и `usr/lib` с несистемными runtime-библиотеками (freetype,
fontconfig, dbus, xcb, wayland, X11 и т.д.). glibc, libstdc++ и GPU-драйверы
берутся с целевой системы. Запуск не зависит от текущего каталога: `AppRun`
вычисляет `APPDIR`/`ZAPRET_ZEN_APP_ROOT` от собственного пути; состояние
хранится в `~/.zapret-zen`.

Запуск GUI не зависит от сети и привилегий: `AppRun` не вызывает `pkexec` и не
показывает окно polkit при старте. Окно и иконка трея появляются сразу, даже
если интернет недоступен, а `pkexec` отсутствует или аутентификация отклонена.
Привилегированные операции не запускаются из FUSE-монтирования AppImage:
`pkexec` не может выполнить helper внутри `/tmp/.mount_*` (ошибка доступа и код
127). Если установлен системный helper
`/usr/libexec/zapret-zen/zapret-zen-privileged` (deb/rpm/tar/AUR), AppRun
использует его. Иначе helper устанавливается **лениво, при первом
привилегированном действии** (запуск движка, изменение QUIC/hosts): Python
показывает штатное окно polkit и устанавливает внешний helper в
`/opt/zapret-zen-appimage/libexec/zapret-zen-privileged`, а также
polkit-файлы в `/etc/polkit-1/actions/org.zapretzen.policy` и
`/etc/polkit-1/rules.d/49-zapret-zen.rules`. Ошибка или отмена аутентификации
не завершает приложение: пользователь получает понятное сообщение в UI/логе
(«Не удалось установить привилегированный помощник Zapret-Zen через polkit…»),
а окно продолжает работать. Повторные запуски не спрашивают пароль; при
обновлении AppImage helper обновляется при изменении файлов.

Это работает на immutable Fedora Atomic/Bazzite, где `/usr` только для чтения,
а `/opt` (через `/var/opt`) и `/etc` доступны для записи. Установщик helper
делает `restorecon` для SELinux и учитывает канонический путь `/var/opt/...`
в правиле polkit. AppImage по-прежнему не получает root автоматически и не
обходит polkit. Встроенное самообновление для AppImage отключено — скачайте
новый файл AppImage и замените старый.

**Fedora Workstation, Fedora Atomic, Bazzite.** AppImage собирается со
статически слинкованным `type2-runtime` (musl, версия `20251108`), поэтому для
монтирования **не требуется `libfuse.so.2`/`fuse-libs`** на целевой системе;
нужен только `fusermount3` из базового пакета `fuse3` (он есть на Fedora
Workstation и Bazzite; в минимальном контейнере без `fuse3` выбирайте режим
ниже). Это важно для Fedora Atomic/Bazzite/Silverblue: не нужно выполнять
`rpm-ostree install fuse-libs` или иным образом менять immutable-систему.
Если FUSE недоступен по политике (контейнер, sandbox, `noexec`, нет
`fusermount3`), остаётся штатный режим распаковки без FUSE:

```bash
chmod +x Zapret-Zen-x86_64.AppImage
./Zapret-Zen-x86_64.AppImage --appimage-extract-and-run
# или:
APPIMAGE_EXTRACT_AND_RUN=1 ./Zapret-Zen-x86_64.AppImage
```

`AppRun` корректно работает и из распакованного `squashfs-root` (`APPDIR`
вычисляется от пути к `AppRun`). Права файлов в AppDir нормализуются при
сборке (`0755` каталоги/исполняемые, `0644` остальные), поэтому AppImage не
зависит от umask сборочного checkout. Системные библиотеки (glibc, libstdc++,
libGL/EGL/libdrm/libgbm/vulkan) берутся с хоста, остальные runtime-библиотеки
Qt/X11/GTK/dbus/wayland собраны в `usr/lib` из Ubuntu 22.04. Для Fedora
Atomic/Bazzite это означает отсутствие необходимости в `rpm-ostree override`
или установке пакетов ради запуска AppImage; `pkexec`/`polkit` входят в
базовую систему.

Проверка AppImage:

```bash
file release/Zapret-Zen-x86_64.AppImage
mkdir -p /tmp/appimage && cd /tmp/appimage
/path/to/Zapret-Zen-x86_64.AppImage --appimage-extract
./squashfs-root/usr/lib/zapret-zen/zapret-zen-core --self-test
# Запуск из другого каталога; без FUSE добавьте --appimage-extract-and-run.
cd /tmp && chmod +x /path/to/Zapret-Zen-x86_64.AppImage
QT_QPA_PLATFORM=offscreen /path/to/Zapret-Zen-x86_64.AppImage
```

`appimagetool` версии 1.9.1 при отсутствии в `PATH` скачивается в
`.build/appimage-tools` с проверкой SHA-256; нужен `mksquashfs`
(`squashfs-tools`).

Известные ограничения: AppImage собирается только для x86_64; RPM/DEB/tar/AUR
не заменяются AppImage; первый запуск AppImage без системного helper требует
однократной аутентификации polkit; установка RPM через `rpm-ostree` на Bazzite
проверяется пользователем на целевом хосте.

### Сборка Windows

```powershell
.\scripts\build_nuitka.ps1 -Version 3.1
.\scripts\build_inno_installer.ps1
```

Результат: `dist_nuitka\main.dist` и
`install_zapretzen_<version>_universal.exe`.

### Тесты и CI

```bash
python -m unittest discover -s tests -p "test_*.py"
QT_QPA_PLATFORM=offscreen python -m unittest tests.test_routing_ui \
  tests.test_smart_autoselect_ui tests.test_routing_api_ui \
  tests.test_general_test_progress_ui

cd core-rs
cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace

python3 scripts/check_licenses.py
python3 scripts/check_service_catalog.py
python3 scripts/check_service_rules.py
```

CI выполняет проверку лицензий, тесты и clippy ядра на Linux, macOS и Windows,
а также сборку Windows x64 и Linux-пакетов. Конфигурация —
[`.github/workflows/ci.yml`](.github/workflows/ci.yml).

### Обновление runtime-компонентов (только для разработчика)

```bash
./dev_run.sh --update-components
.venv/bin/python -m zapret_zen.dev_components --zapret --ref master
.venv/bin/python -m zapret_zen.dev_components --tg
```

## Документация

| Документ | Содержание |
| --- | --- |
| [Wiki: Linux-движок nfqws2](https://github.com/peshk0v/Zapret-Zen/wiki/Linux-движок-nfqws2) | сборка `nfqws2`, nftables, права, polkit, отладка |
| [Wiki: Доменная маршрутизация](https://github.com/peshk0v/Zapret-Zen/wiki/Доменная-маршрутизация) | модель правил, каталог сервисов, API v1 и хранение |
| [Wiki: Умный автоподбор](https://github.com/peshk0v/Zapret-Zen/wiki/Умный-автоподбор) | матрица проверок, предложения, антифлаппинг |
| [Wiki: Сервисы](https://github.com/peshk0v/Zapret-Zen/wiki/Сервисы) | каталог сервисов, части, provenance, импорт NetZapret |
| [Wiki: Обновление с 3.0](https://github.com/peshk0v/Zapret-Zen/wiki/Обновление-с-3.0) | миграция настроек и изменений поведения |
| [Wiki: Сборка Rust-ядра](https://github.com/peshk0v/Zapret-Zen/wiki/Сборка-Rust-ядра) | крейты, сборка и тесты Rust-ядра |
| [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) | сторонние компоненты и обязательства |
| [`third-party-licenses/NOTICE.md`](third-party-licenses/NOTICE.md) | соответствие файлов лицензий компонентам |
| [Wiki: Модификации](https://github.com/peshk0v/Zapret-Zen/wiki/Модификации) | установка и создание модов |
| [Wiki: Частые проблемы](https://github.com/peshk0v/Zapret-Zen/wiki/Частые-проблемы) | типовые ошибки и решения |

## Частые проблемы

- **Движок не запускается на Linux.** Проверьте, что установлены `nftables` и
  `polkit`, а в сессии доступен агент аутентификации. Логи — в
  `~/.zapret-zen/logs`.
- **YouTube загружается частично.** Запустите диагностику и проверьте
  выбранную стратегию; для проблемных провайдеров используйте умный автоподбор
  или отдельную YouTube-стратегию.
- **Антивирус удаляет файлы (Windows).** См. раздел про WinDivert выше.
- **Приложение не обновляется из AUR-пакета.** Это ожидаемо: обновляйте пакет
  через `yay` / `paru`, самообновление для AUR отключено.

## Обратная связь

- Ошибки и регрессии: [Issues](https://github.com/peshk0v/Zapret-Zen/issues/new)
- Вопросы и предложения: [Discussions](https://github.com/peshk0v/Zapret-Zen/discussions)
- Новости проекта: [Telegram](https://t.me/zapzen)

## Лицензия и компоненты

### Лицензия проекта

Zapret-Zen распространяется под лицензией [MIT](LICENSE).

### Сторонние компоненты

Полный перечень, обязательства и ссылки на исходники —
в [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). Канонические тексты
лицензий лежат в [`third-party-licenses/`](third-party-licenses/), соответствие
«файл ↔ компонент» — в
[`third-party-licenses/NOTICE.md`](third-party-licenses/NOTICE.md).

| Компонент | Назначение | Лицензия |
| --- | --- | --- |
| zapret2 (`winws2`, `nfqws2`, Lua) | движок обхода DPI | в upstream файл лицензии отсутствует; MIT не заявляется |
| Flowseal/zapret-discord-youtube | пак стратегий и runtime | MIT |
| RixyPow/netzapret | пресеты стратегий, Lua, списки | MIT |
| tg-ws-proxy-rs | Telegram WS-прокси | MIT |
| WinDivert | драйвер перехвата (Windows) | LGPLv3 или GPLv2 |
| Cygwin | POSIX-слой (Windows-runtime) | GPLv3 + исключение |
| PySide6 / Qt 6.12.1 | GUI | LGPLv3, динамическая линковка |
| certifi 2026.11.20 | корневые сертификаты Mozilla | MPL-2.0 |
| pypresence 4.6.2 | Discord Rich Presence | MIT |
| Крейты Rust (77 шт.) | ядро `core-rs/` | MIT OR Apache-2.0 и др. |
| Solar Icons (Bold Duotone) | иконки интерфейса | CC BY 4.0, © 480 Design |
| JetBrains Mono 1.0.3 / Space Grotesk 2.000 | шрифты интерфейса | Apache-2.0 / OFL-1.1 |

Тексты лицензий сторонних компонентов сохраняются рядом с их файлами
(`runtime/tg-ws-proxy/LICENSE`, `runtime/zapret-discord-youtube/LICENSE.txt`,
`strategies/zapret/LICENSE.txt`, `strategies/netzapret/LICENSE.txt`) и в
каталоге [`third-party-licenses/`](third-party-licenses/). Тот же перечень
доступен в приложении: Advanced Mode → «О программе».

### Происхождение

Zapret-Zen — модификация проекта Zapret Hub (автор goshkow; публичное зеркало:
<https://github.com/Jolids/Zapret-Hub>). Права авторов upstream-компонентов
сохраняются; приложение не присваивает себе авторство встроенных утилит,
оригинального интерфейса и менеджера.
