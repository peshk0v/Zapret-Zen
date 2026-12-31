# Canva Fix

Обход блокировок **Canva** и **Affinity**.

Для лучшей работы советуем включать [Xbox-DNS](https://xbox-dns.ru/#setup) в **Zapret-Hub** или параметрах браузера.

## Обновление 1.1.0

- Добавлены домены `www.canva.com`, `design.canva.com`, `elements.canva.com`, `marketplace.canva.com`,
  `static.canva.com`, `cdn.canva.com`, `affinity.studio`.
- Обновлены цели проверки (`www.canva.com`, `affinity.store`).
- Мод оптимизирован под `zapret2`: используются доменные списки без фильтрации всего трафика
  (`ipset_mode: none`, `game_mode: disabled`).
