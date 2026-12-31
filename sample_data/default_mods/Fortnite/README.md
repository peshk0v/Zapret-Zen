# Fortnite

Обход блокировок **Fortnite**, **Epic Games Store**, лаунчера и сервисов Epic Games.

При установке автоматически создаётся изолированный профиль для тестирования стратегий Fortnite.

### Что изменено в 1.1.0

Основано на обсуждениях Flowseal:
[#19837 — Фикс разных проблем с Fortnite](https://github.com/Flowseal/zapret-discord-youtube/discussions/19837) и
[#15498 — фортнайт фикс](https://github.com/Flowseal/zapret-discord-youtube/discussions/15498).

- В `--wf-udp-out` и игровые UDP-профили добавлены порты Fortnite:
  `5222,5795,6250,9000-10000,15000-15999`.
- Добавлен отдельный профиль `Fortnite UDP` с `ACTIVE_GAME:repeats=12`, `payload=all` и `out-range=-n2`
  (щадящий обход первых двух пакетов).
- В `lists/list-general.txt` добавлены `awsglobalaccelerator.com` и
  `fortnite-storage-live.s3.amazonaws.com`.
- Добавлена стратегия `general (ALT9.2).bat` с QUIC-фейком `quic_rutube`, `ip_ttl=5`, `ip6_ttl=5`
  и `repeats=1` — вариант для провайдеров, где `ACTIVE_GAME x12` не проходит.
- В README зафиксировано ограничение EAC: если Easy Anti-Cheat остановил `winws2.exe`/WinDivert,
  закройте игру и остановите службу `WinDivert` (или службу EAC), затем запустите обход снова.

### Что включено

- Матчмейкинг, лаунчер, загрузки и сервисы Epic
- Epic Games Store, CDN, библиотека
- Discord-интеграция (STUN/UDP порты)
- Серверы матчей Fortnite по UDP-портам `5222,5795,6250,9000-10000,15000-15999`

### Рекомендации

- Используйте `ipset_mode: any` и `game_mode: tcpudp` (уже настроено автоматически).
- Начните с `general (ALT9).bat`; если провайдер режет соединение после первых пакетов, попробуйте
  `general (ALT9.2).bat` (QUIC TTL5) или `general (ALT9.1).bat` / `general (ALT9.1.1).bat`.
- WinDivert и EAC могут конфликтовать: если после запуска игры обход пропал, перезапустите обход
  после остановки службы `WinDivert`/EAC.
- Если ни один конфиг не помогает, проблема может быть на стороне провайдера или EAC — в этом случае
  помогает только VPN/WARP; мод не обходит блокировки античита и не вмешивается в процесс игры.
