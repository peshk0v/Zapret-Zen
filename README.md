<div align="center">

<picture>
  <img alt="Zapret-Zen banner" src="ui_assets/icons/app_large.png" width="200">
</picture>

# Zapret Zen

**Кроссплатформенная утилита для быстрого обхода замедлений на Windows и Linux**

<a href="https://peshk0v.github.io/Zapret-Zen/">
  <img src="https://img.shields.io/badge/Официальный_Сайт-Zapret--Zen-42a5f5?style=for-the-badge&logo=github" alt="Официальный сайт проекта" />
</a>

[![Version](https://img.shields.io/github/v/release/peshk0v/Zapret-Zen?style=for-the-badge&logo=github&color=5865F2&label=Версия)](https://github.com/peshk0v/Zapret-Zen/releases)
[![Views](https://img.shields.io/endpoint?url=https://hits.dwyl.com/peshk0v/Zapret-Zen.json&style=for-the-badge&color=42a5f5&label=Просмотров)](https://github.com/peshk0v/Zapret-Zen)
[![Downloads](https://img.shields.io/github/downloads/peshk0v/Zapret-Zen/total?style=for-the-badge&color=2ea44f&label=Скачиваний)](https://github.com/peshk0v/Zapret-Zen/releases)
[![License](https://img.shields.io/github/license/peshk0v/Zapret-Zen?style=for-the-badge&color=E0A96D&label=Лицензия)](LICENSE)

[![SourceForge](https://img.shields.io/badge/SourceForge-Download-FF6600?style=for-the-badge&logo=sourceforge&logoColor=white)](https://sourceforge.net/projects/zapret-zen/files/latest/download)
[![Komi Store](https://img.shields.io/badge/Komi_Store-Download-red?style=for-the-badge)](https://github-store.org/app?repo=peshk0v/Zapret-Zen)
[![Codeberg](https://img.shields.io/badge/Codeberg-Releases-2185D0?style=for-the-badge&logo=codeberg&logoColor=white)](https://codeberg.org/peshk0v/Zapret-Zen/releases)
[![GitHub](https://img.shields.io/badge/GitHub-Releases-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/peshk0v/Zapret-Zen/releases)

</div>

## 🖼️ Скриншоты

<div align="center">

| Главная | Сервисы | Модификации |
| :---: | :---: | :---: |
| <picture><source media="(prefers-color-scheme: dark)" srcset="assets/screenshot_dashboard_dark.png"><source media="(prefers-color-scheme: light)" srcset="assets/screenshot_dashboard_light.png"><img src="assets/screenshot_dashboard_light.png" width="280" alt="Главная"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="assets/screenshot_services_dark.png"><source media="(prefers-color-scheme: light)" srcset="assets/screenshot_services_light.png"><img src="assets/screenshot_services_light.png" width="280" alt="Сервисы"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="assets/screenshot_mods_dark.png"><source media="(prefers-color-scheme: light)" srcset="assets/screenshot_mods_light.png"><img src="assets/screenshot_mods_light.png" width="280" alt="Модификации"></picture> |

</div>

---

## ⚙️ Возможности

| Функция | Описание |
| :--- | :--- |
| 🛡️ **Обход** | Управление компонентами `zapret` и `tg-ws-proxy`: запуск, остановка, просмотр статуса, фоновый автозапуск |
| 👤 **Профили настроек** | Быстрое переключение между готовыми конфигурациями и пресетами под разные задачи и сети |
| 🎛️ **Пресеты сервисов** | Быстрый и удобный выбор сервисов, разбитых по категориям |
| 🧩 **Система модов** | Установка, обновление и отключение пользовательских модов сообщества для расширения правил |
| 🎨 **Динамические темы** | Кастомизация интерфейса: Light, Dark, OLED темы и настраиваемые акцентные цвета |
| 🩺 **Диагностика** | Встроенный модуль проверки системы: тест связности, проверка DNS и целостности компонентов |
| ⚙️ **Автоконфигурация** | Автоматический подбор оптимальной стратегии на основе выбранных сервисов |
| 🔔 **Уведомления** | Нативная система информирования о событиях, ошибках и выходе обновлений |
| 📥 **Системный трей** | Работа в фоновом режиме, сворачивание и тихий запуск при старте ОС |
| 🔄 **Автообновления** | Автоматическая проверка свежих релизов приложения и модов прямо с GitHub |
| 🌐 **Локализация** | Полная поддержка русского и английского языков |

---

## 🖥️ Платформы

| Платформа | Статус | Движок |
| --- | --- | --- |
| **Windows** | полностью поддерживается | `winws2` + WinDivert |
| **Linux** | поддерживается | `nfqws2` + netfilter (NFQUEUE) |
| **macOS** | каркас, без движка | — |

- **Windows** — рабочий движок `winws2` и драйвер WinDivert.
- **Linux** — движок `nfqws2` поверх netfilter (NFQUEUE).
- **macOS** — только каркас. В upstream-проекте `zapret2` **нет поддержки macOS**,
  поэтому приложение на macOS работает как интерфейс + `tg-ws-proxy-rs`, а движок
  обхода отображается как неподдерживаемый. Поддержка движка на macOS не заявлена.

---

## 🧩 Доверенные моды сообщества

Готовые модификации для Zapret-Zen от сообщества: обход замедлений Fortnite, Minecraft, Roblox, SoundCloud, Canva и других сервисов.

> Подробная инструкция по установке, созданию и публикации собственных модов — в **[документации по модам](https://github.com/peshk0v/Zapret-Zen/wiki/%D0%9C%D0%BE%D0%B4%D0%B8%D1%84%D0%B8%D0%BA%D0%B0%D1%86%D0%B8%D0%B8#13-доверенные-каталоги-модов-от-сообщества)**.

<a href="https://github.com/peshk0v/Zapret-Mods/">
  <img src="https://img.shields.io/badge/Скачать_моды-Zapret--Mods-fc428?style=for-the-badge&logo=github" alt="Скачать моды" />
</a>

---

## 💻 Установка

### 📦 Портативная версия (Рекомендуется)

1. Скачайте архив `zapret_zen_<version>_portable_win_<architecture>.zip` со страницы [Releases](https://github.com/peshk0v/Zapret-Zen/releases) под вашу архитектуру CPU.
2. Распакуйте содержимое в удобную папку.
3. Запустите `zapret_zen.exe`.

### 💿 Инсталлятор

1. Скачайте файл `install_zapretzen_<version>_universal.exe` со страницы [Releases](https://github.com/peshk0v/Zapret-Zen/releases).
2. Запустите мастер установки — он развернёт программу и добавит запись в стандартный список приложений Windows.

---

## 🛠️ Вики для разработчиков

У проекта есть *полноценный* wiki, в котором подробно расписаны детали для разработки проекта.

<a href="https://github.com/peshk0v/Zapret-Zen/wiki">
  <img src="https://img.shields.io/badge/Открыть_Wiki-Zapret--Zen-2ea44f?style=for-the-badge&logo=github" alt="GitHub Wiki" />
</a>

### Запуск из исходников (Linux)

```bash
./dev_run.sh          # меню: запуск, зависимости, пересборка Rust, компоненты
./dev_run.sh --auto   # сразу собрать Rust и запустить приложение
./dev_run.sh --check  # проверить окружение и ядро
```

Обновления runtime-компонентов (zapret, tg-ws-proxy) намеренно убраны из
приложения: они часто ломают совместимость и требуют правок. Для разработчика
они доступны отдельно:

```bash
./dev_run.sh --update-components
# или точечно
.venv/bin/python -m zapret_zen.dev_components --zapret --ref master
.venv/bin/python -m zapret_zen.dev_components --tg
```

---

## 🧲 Используемые компоненты

| Инструмент | Автор / Проект |
| --- | --- |
| **zapret-discord-youtube** 2.0.0 (ядро `winws2`) | [Flowseal](https://github.com/Flowseal/zapret-discord-youtube) |
| **tg-ws-proxy-rs** (tg-ws-proxy) | [Flowseal](https://github.com/Flowseal/tg-ws-proxy), Rust-порт — [valnesfjord](https://github.com/valnesfjord/tg-ws-proxy-rs) |
| **zapret ecosystem** | [bol-van](https://github.com/bol-van/zapret-win-bundle) |
| **NetZapret** 1.8.0 (пресеты стратегий, Lua, списки) | [RixyPow](https://github.com/RixyPow/netzapret) |

> [!CAUTION]
> ### Авторство и правовая информация
> 
> 
> **Zapret Zen** является модификацией проекта **[Zapret Hub](https://github.com/goshkow/Zapret-Hub)** от [goshkow](https://github.com/goshkow), ныне поддерживающийся [klondike0x](https://github.com/klondike0x).
> Приложение не присваивает себе авторство встроенных утилит, оригинального интерфейса и менеджера. Пользователь вправе модифицировать файлы самостоятельно, однако авторские права оригинальных разработчиков сохраняются.
> В графическом интерфейсе используются иконки Uicons, права на которые принадлежат [Flaticon](https://www.flaticon.com/uicons).

---

> [!WARNING]
> ### Антивирус сообщает об угрозе
>
> Приложение использует WinDivert — драйвер для перехвата и фильтрации трафика. Без него локальная обработка трафика невозможна. Это вызывает срабатывание эвристик антивирусов.
>
> Загружайте приложение **только** из раздела [Releases](https://github.com/peshk0v/Zapret-Zen/releases). Если антивирус удалил файл — восстановите его из карантина или переустановите приложение. Проверьте файл на [VirusTotal](https://www.virustotal.com/) для дополнительного спокойствия.

---

## 🆘 Частые проблемы

YouTube грузится частично или зависает, превью не открываются, антивирус блокирует файлы, проверка конфигураций выдаёт ошибки — решения типовых проблем собраны в wiki.

<a href="https://github.com/peshk0v/Zapret-Zen/wiki/%D0%A7%D0%B0%D1%81%D1%82%D1%8B%D0%B5-%D0%BF%D1%80%D0%BE%D0%B1%D0%BB%D0%B5%D0%BC%D1%8B">
  <img src="https://img.shields.io/badge/Решения_проблем-Открыть_Wiki-42a5f5?style=for-the-badge&logo=github" alt="Частые проблемы" />
</a>

---

## 📞 Обратная связь

| Назначение | Ссылка |
| --- | --- |
| 🐛 **Проблема** | [Сообщить об ошибке](https://github.com/peshk0v/Zapret-Zen/issues/new) |
| 💬 **Обсуждения** | [Задать вопрос или предложить идею](https://github.com/peshk0v/Zapret-Zen/discussions) |
| 📢 **Новости** | [Telegram-канал проекта](https://t.me/zapzen) |

---

## ©️ Лицензия

Распространяется под лицензией [MIT](LICENSE).

---

## 📜 Лицензии и сторонние компоненты

Полный перечень сторонних компонентов, их лицензий и выполняемых обязательств — в
**[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**, канонические тексты лицензий —
в каталоге **[LICENSES/](LICENSES/)** (с пояснением «файл ↔ компонент» в
[LICENSES/NOTICE.md](LICENSES/NOTICE.md)).

Кратко:

- **Zapret Zen** — MIT (сохраняется [`LICENSE`](LICENSE));
- **zapret2** (`winws2`/`nfqws2`) — в upstream **нет файла лицензии**, поэтому он
  не называется MIT; условия запрашиваются у автора upstream;
- **Flowseal/zapret-discord-youtube** — MIT (текст пака);
- **RixyPow/netzapret** — MIT (пресеты стратегий, Lua-модули, блобы и списки
  в `strategies/netzapret/`, текст — [`LICENSES/MIT.txt`](LICENSES/MIT.txt));
- **WinDivert** — LGPLv3 или GPLv2 (без изменений, ссылка на исходники);
- **Cygwin** (`cygwin1.dll` 3.4.10) — GPLv3 + исключение;
- **tg-ws-proxy-rs** — MIT;
- **PySide6/Qt** — LGPLv3 (динамическая линковка, заменяемость).

---

## ℹ️ О проекте

Zapret Zen — десктопная утилита для настройки обхода замедлений через движок
`zapret2`: удобный запуск/остановка, профили, пресеты сервисов, темы,
диагностика и система модов комьюнити. Продукт является модификацией проекта
[Zapret Hub](https://github.com/goshkow/Zapret-Hub) и не присваивает себе авторство
встроенных утилит — документация и исходники сторонних компонентов остаются у
их авторов.
