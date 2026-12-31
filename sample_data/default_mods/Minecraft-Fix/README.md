# Minecraft Fix

Модификация для обхода замедлений и блокировок Minecraft, Hypixel и связанных сервисов.

## Что исправляет

- Подключение к серверам Minecraft Java Edition (включая Hypixel, TCP 25565)
- Доступ к серверам Minecraft Bedrock Edition
- Доступ к платформам Modrinth, CurseForge, Forge, NeoForged, PrismLauncher и другим Minecraft-связанным ресурсам
- Поддержку Game Filter для дополнительных игровых портов
- Работу модов Essential и e4mc (автор фикса [kinlay0](https://github.com/kinlay0), взято из [discussions](https://github.com/Flowseal/zapret-discord-youtube/discussions/5585))
- Актуальные стратегии Minecraft/Hypixel из [обсуждения #6453](https://github.com/Flowseal/zapret-discord-youtube/discussions/6453)

## Обновление 2.2.1

- Синхронизированы документация и каталог модов после обновления набора модов под Flowseal 2.0.0.
- Стратегии `Minecraft.bat` и ALT1–ALT8 из версии 2.2.0 оставлены без изменений.

Встроенный сервис **Minecraft** в Zapret Zen включать не нужно: мод уже содержит нужные домены и правила для порта 25565. Если сервис Minecraft включён одновременно с модом, выключите сервис — оставьте только мод.

## Варианты запуска

| Файл | Описание |
|------|----------|
| `Minecraft.bat` | Основная стратегия: `multisplit` с `tls_4pda`, `payload=all`, `out-range=-n4` (актуальная схема для zapret2), плюс Fake для QUIC/UDP. Поддерживает пользовательские списки. |
| `Minecraft (ALT).bat` | `fake+multisplit` с `tls_clienthello_max_ru` (`seqovl=654`), `payload=all` и пользовательскими списками. |
| `Minecraft (ALT 2).bat` | `hostfakesplit` для доменных профилей и `multisplit` `tls_4pda` для Minecraft. |
| `Minecraft (ALT 3).bat` | `fake+multisplit` с `tls_clienthello_max_ru` (`seqovl=664`), включая Minecraft. |
| `Minecraft (ALT 4).bat` | Упрощённый `fake` с blob `stun` для неизвестного payload Minecraft-рукопожатия. |
| `Minecraft (ALT 5).bat` | `fake+multisplit` с `tls_clienthello_www_google_com` и модификацией TLS для Minecraft. |
| `Minecraft (ALT 6).bat` | Вариант без пользовательских списков; для Minecraft — `multisplit` `tls_4pda` с `payload=all`. |
| `Minecraft (ALT 7).bat` | Минимальный скрипт: только Minecraft на TCP 25565, стратегия `multisplit` `tls_4pda` с `payload=all`. |
| `Minecraft (ALT 8).bat` | Смешанный `fake+multisplit` вариант с отдельным профилем Minecraft на TCP 25565 и IPv4/IPv6 L3-фильтром. |

## Структура файлов

```
Minecraft-Fix/
├── lists/
│   ├── ipset-all.txt           — IP-адреса заблокированных ресурсов
│   ├── list-general.txt        — Домены Modrinth, CurseForge, Forge и др.
│   ├── list-general-user.txt   — Пользовательский список доменов
│   └── list-exclude-user.txt   — Исключения (Microsoft, Xbox, minecraft.net)
├── utils/
│   └── game_filter.enabled     — Конфигурация игрового фильтра
├── Minecraft.bat               — Основной скрипт
├── Minecraft (ALT).bat         — Альтернатива 1
├── Minecraft (ALT 2).bat       — Альтернатива 2
├── Minecraft (ALT 3).bat       — Альтернатива 3
├── Minecraft (ALT 4).bat       — Альтернатива 4
├── Minecraft (ALT 5).bat       — Альтернатива 5
├── Minecraft (ALT 6).bat       — Альтернатива 6
├── Minecraft (ALT 7).bat       — Альтернатива 7
└── Minecraft (ALT 8).bat       — Альтернатива 8
```

## Используемые DPI-стратегии

- **multisplit** — разбиение пакетов с наложением последовательности
- **fake** — отправка поддельных пакетов для обхода DPI
- **hostfakesplit** — подмена имени хоста при разбиении
- **fake+multisplit** — комбинированная стратегия
- **fake+multidisorder** — комбинированная стратегия с перемешиванием сегментов

## Пользовательские списки

Для добавления своих доменов отредактируйте файлы:
- `list-general-user.txt` — домены, к которым нужно обеспечить доступ
- `list-exclude-user.txt` — домены, которые нужно исключить из обработки
