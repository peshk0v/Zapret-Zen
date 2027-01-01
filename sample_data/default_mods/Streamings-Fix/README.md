# Streamings FIX

Обход блокировки сервиса [SoundCloud](https://soundcloud.com/) и Spotify. Списки взяты из [дисскуссии Zapret-Discord-Youtube](https://github.com/Flowseal/zapret-discord-youtube/discussions/10892)

## Обновление 1.3.0

- Добавлены домены API/bootstrap Spotify: `api-partner.spotify.com`, `sp-bootstrap.spotify.com`,
  `gabo-receiver-service.spotify.com`.
- Добавлены цели проверки `open.spotify.com` и `www.soundcloud.com`.
- В моде явно заданы `ipset_mode: none` и `game_mode: disabled`, чтобы обрабатывались только доменные
  списки Spotify/SoundCloud.
- Документация и списки актуализированы под `zapret2` (Flowseal 2.0.0).
