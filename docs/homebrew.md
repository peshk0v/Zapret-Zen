# Homebrew (Linux и macOS)

Официальный Homebrew tap для Zapret-Zen:
[`peshk0v/homebrew-zapret-zen`](https://github.com/peshk0v/homebrew-zapret-zen).

## Состав поставки

| Канал | Компонент | Файл в tap | Назначение |
| --- | --- | --- | --- |
| stable | Formula `zapret-zen` | `Formula/zapret-zen.rb` | Linux-бандл stable (приложение + `zapret-zen` в `PATH`) |
| stable | Cask `zapret-zen` | `Casks/zapret-zen.rb` | `Zapret-Zen.app` в `/Applications` на macOS |
| beta | Formula `zapret-zen-beta` | `Formula/zapret-zen-beta.rb` | Linux-бандл beta (приложение + `zapret-zen-beta` в `PATH`) |
| beta | Cask `zapret-zen-beta` | `Casks/zapret-zen-beta.rb` | `Zapret-Zen Beta.app` в `/Applications` на macOS |

Исходные шаблоны и генератор находятся в этом репозитории:
`packaging/homebrew/Formula/zapret-zen.rb.in`,
`packaging/homebrew/Casks/zapret-zen.rb.in`,
`packaging/homebrew/Formula/zapret-zen-beta.rb.in`,
`packaging/homebrew/Casks/zapret-zen-beta.rb.in` и
`scripts/update_homebrew_tap.py`. Job `publish-homebrew` в
`.github/workflows/release.yml` обновляет соответствующие файлы из релиза:
stable-релизы пишут только `zapret-zen`, beta pre-release — только
`zapret-zen-beta`; файлы разных каналов не перезаписывают друг друга.
Генератор проверяет, что stable не получает beta-версию/prerelease, а beta —
только prerelease с версией вида `X.YbN`. Tap дополнительно проверяет
стабильные релизы по расписанию через
`.github/workflows/update-zapret-zen.yml` в репозитории tap.

## Поддерживаемые платформы

| ОС | Архитектура | Команда | Артефакт релиза |
| --- | --- | --- | --- |
| macOS | ARM64 (Apple Silicon) | `brew install --cask zapret-zen` | `zapret-zen-v<version>-macos-arm64.zip` |
| macOS | x86_64 (Intel) | `brew install --cask zapret-zen` | `zapret-zen-v<version>-macos-x86_64.zip` |
| Linux | ARM64 / aarch64 | `brew install zapret-zen` | `zapret-zen-v<version>-linux-aarch64.tar.gz` |
| Linux | x86_64 | `brew install zapret-zen` | `zapret-zen-v<version>-linux-x86_64.tar.gz` |

Пользователю не нужно выбирать архитектурный пакет: формула проверяет
`Hardware::CPU.arm?`, а Cask использует блоки `on_arm` / `on_intel`.

### Бета-канал

```bash
# Linux
brew install zapret-zen-beta
# macOS
brew install --cask zapret-zen-beta
```

Beta-пакеты используют отдельные имена (`zapret-zen-beta`), точки входа
(`zapret-zen-beta`, `Zapret-Zen Beta.app`) и каталоги данных/идентификаторы
(`com.peshkov.zapret-zen.beta`, `~/Library/Application Support/Zapret-Zen Beta`,
`~/.zapret-zen-beta`), поэтому не конфликтуют со stable. Артефакты beta берутся
из beta GitHub pre-release с корректными URL и SHA-256 в metadata; встроенный
канал beta сохраняется и не переключается на stable.

## Установка

```bash
brew tap peshk0v/zapret-zen
brew trust --tap peshk0v/zapret-zen
```

Homebrew 7 требует явно доверять сторонним taps перед загрузкой формул и
cask из них.

### Linux

```bash
brew install zapret-zen
```

Формула устанавливает бандл в `libexec` Homebrew и создаёт обёртку
`bin/zapret-zen`. Приложение при первом запуске регистрирует `.desktop` и
иконки в пользовательском `~/.local/share`. Требуются `nftables` (или
`iptables` как fallback) и `polkit` с `pkexec` — Homebrew их не ставит.
Первый привилегированный запуск запрашивает аутентификацию polkit.

### macOS

```bash
brew install --cask zapret-zen
```

Cask устанавливает `Zapret-Zen.app` в `/Applications`. Он требует macOS 12
Monterey или новее. На macOS нужен именно `--cask`: Homebrew Cask — штатный
механизм установки `.app`-бандлов, тогда как одноимённая формула предназначена
только для Linux (`depends_on :linux`) и не устанавливает GUI-приложение.
Приложение подписано/нотаризовано, если релиз собран с соответствующими
секретами; ad-hoc сборки могут потребовать стандартного подтверждения
Gatekeeper (Control-click → Open).

## Обновление

```bash
brew update
brew upgrade zapret-zen            # Linux stable
brew upgrade --cask zapret-zen     # macOS stable
brew upgrade zapret-zen-beta       # Linux beta
brew upgrade --cask zapret-zen-beta # macOS beta
```

Встроенное самообновление для Homebrew-установок отключено: пакетом управляет
Homebrew. Если релиз ещё не содержит всех четырёх артефактов (Linux
x86_64/ARM64 и macOS ARM64/x86_64), tap не обновляется и остаётся на ранее
проверенной версии; дождитесь полного релиза нужного канала или используйте
ручную установку из Releases. Каналы в tap разделены: stable и beta не
меняют пакет и канал друг друга.

## Удаление

```bash
# Linux stable / beta
brew uninstall zapret-zen
brew uninstall zapret-zen-beta
rm -rf ~/.zapret-zen ~/.zapret-zen-beta   # при необходимости удалить профили и логи

# macOS stable / beta
brew uninstall --cask zapret-zen
brew uninstall --cask zapret-zen-beta
brew uninstall --zap --cask zapret-zen
brew uninstall --zap --cask zapret-zen-beta   # также удалить Application Support, кэш, логи и LaunchAgent
```

Перед удалением на macOS отключите автозапуск в приложении либо удалите
`~/Library/LaunchAgents/com.peshkov.zapret-zen.plist` (stable) или
`~/Library/LaunchAgents/com.peshkov.zapret-zen.beta.plist` (beta).

## Диагностика

- **`Refusing to load ... from untrusted tap`** — выполните
  `brew trust --tap peshk0v/zapret-zen`.
- **`brew install zapret-zen` на macOS сообщает, что формула только для Linux**
  — используйте `brew install --cask zapret-zen`.
- **`No Cask` / `No available formula`** — tap ещё не получил полный
  стабильный релиз либо кэш Homebrew устарел: выполните `brew update` и
  проверьте [релизы](https://github.com/peshk0v/Zapret-Zen/releases).
- **Linux: движок не запускается** — установите `nftables` и `polkit`,
  проверьте наличие агента polkit и логов в `~/.zapret-zen/logs`.
- **macOS: приложение не открывается** — проверьте архитектуру Mac (Apple
  Silicon → ARM64, Intel → x86_64), версию macOS (12+) и статус подписи в
  релизе; для ad-hoc сборок используйте Control-click → Open.
- **Иконка/пункт меню не появились после установки** — запустите
  `zapret-zen` (Linux) один раз: регистрация desktop-интеграции выполняется
  при старте приложения.

## Известные ограничения

- В tap публикуются оба канала: stable (`zapret-zen`) и beta
  (`zapret-zen-beta`) как отдельные formula/cask. Системный helper и polkit
  файлы в Linux у Homebrew-установок пользовательские и ленивые; глобальные
  системные пакеты (AUR/deb/rpm) с Homebrew одновременно не разделяются.
- На macOS в текущем релизе 3.3 нет перехвата пакетов (нет `nfqws2`/Network
  Extension); запись/маршрутизация/DNS работают через запрос прав
  администратора. Это ограничение приложения, а не Homebrew.
- На Linux формула не устанавливает системный привилегированный helper и
  polkit-правила от root: Homebrew владеет только пользовательским префиксом.
  Helper устанавливается лениво при первом привилегированном действии в
  соответствии с `platform_compat.py`.
- Homebrew не поддерживает установку `.app`-бандлов формулой; поэтому на
  macOS требуется команда `--cask`.
