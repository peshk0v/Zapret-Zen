# Multiplayer and EA Fix
Модификация для Zapret, позволяющая обходить блокировки игр.

## Что исправляет
- Доступ к играм принадлежащим `EA`.
- Доступ к: `REPO`, `PEAK`, `Stumble Guys`, `Phasmophobia`, `Albion Online`, `VR Chat`, `Content Warning` и `Geometry Dash`.
- Настройку портов Game Filter.

## Обновление 1.3.0

- Мод переведён и проверен под `zapret2` (`winws2.exe`, Lua-профили, `load_youtube_ws`).
- В `lists/list-general.txt` добавлены актуальные домены EA (`www.ea.com`, `eastore.com`, `api.ea.com`).
- Доступны основная стратегия `EA.bat` и альтернативы `EA (ALT).bat`, `EA (ALT 2).bat`, `EA (ALT 3).bat`.
- Уже включены `ipset_mode: any` и `game_mode: tcpudp` для игровых портов.

## Рекомендации

- Если игра не подключается, переберите ALT-стратегии мода.
- Для игр с античитом EAC учитывайте возможный конфликт WinDivert с античитом: после выхода из игры
  может потребоваться перезапуск обхода или остановка службы `WinDivert`.
