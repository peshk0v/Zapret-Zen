# Faceit

Обход блокировок **Faceit** и подключения к серверам **CS2/Faceit**.

Мод создан на основе обсуждений Flowseal:
[#13764 — EU сервера на FACEIT](https://github.com/Flowseal/zapret-discord-youtube/discussions/13764),
[#15493 — Перестало конектить к европейским серверам на Фейсит](https://github.com/Flowseal/zapret-discord-youtube/discussions/15493) и
[#18421 — FACEIT EU](https://github.com/Flowseal/zapret-discord-youtube/discussions/18421).

### Что включено

- Домены Faceit и связанных сервисов, а также Steam/CS2: `faceit.com`, `api.faceit.com`,
  `faceit-cdn.net`, `steampowered.com`, `steamcommunity.com` и др.
- UDP-порты игровых серверов `27000-27150` в `--wf-udp-out` и отдельном профиле `Faceit UDP`.
- Стратегии:
  - `Faceit.bat` — `ACTIVE_GAME`, `repeats=12`, `out-range=-n2` (основной вариант);
  - `Faceit (ALT).bat` — `stun`, `repeats=8`, `ip_autottl=2,3-20`;
  - `Faceit (ALT 2).bat` — `quic_rutube`, `ip_ttl=5`, `ip6_ttl=5`, `repeats=1` (щадящий TTL5 из
    рекомендаций #18421 для `ACTIVE_GAME_UDP`);
  - `Faceit (ALT 3).bat` — `quic_lemana`, `ip_ttl=5`, `ip6_ttl=5`, `repeats=2`;
  - `Faceit (ALT 4).bat` — `stun2`, `repeats=6`, `ip_autottl=2,3-20`.
- Доменные TLS/QUIC-профили для платформы Faceit и голосовых/SFU-сервисов.

### Настройки

В моде уже заданы:

```json
{
  "ipset_mode": "any",
  "game_mode": "tcpudp"
}
```

Это соответствует рекомендациям для игровых серверов Faceit/CS2: обход по UDP-портам
`27000-27150` и TCP/TLS для сайта и API.

### Ограничения

- На части провайдеров UDP-трафик Faceit режется настолько жёстко, что ни один DPI-обход не помогает —
  в обсуждениях #13764 и #18421 в этом случае советуют VPN/WARP. Мод не заменяет VPN и не обходит
  блокировки античита.
- Если игра использует нестандартный диапазон портов, добавьте его в `--wf-udp-out` и в профиль
  `Faceit UDP` в выбранном `.bat` файле.
- После изменения стратегии перезапустите обход и игру.
