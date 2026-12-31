# Dota 2 FIX

Обход блокировки игры Dota 2 и связанных страниц Steam.

А именно решения проблемы [Не грузятся гайды игроков, страницы гильдий и некоторые фишки Dota Plus](https://github.com/Flowseal/zapret-discord-youtube/issues/5997).

### Что изменено в 1.1.0

- Исправлен `lists/list-general.txt`: вместо посторонних доменов Ubisoft/Cloudflare/Discord добавлены
  домены Dota 2, Steam и CDN Steam.
- В основной стратегии `Dota.bat` в UDP-фильтры добавлен диапазон игровых портов `27000-27150`.
- Обновлены цели проверки `lists/targets.txt` (Dota 2 и Steam).
- Все стратегии совместимы с ядром `zapret2` (`winws2.exe`, Lua-функции и блобы из `zapret2`).

### Рекомендации

- Используйте `ipset_mode: any` и `game_mode: tcpudp` (уже настроено в моде).
- Если `Dota.bat` не подходит, переберите ALT-стратегии мода.
