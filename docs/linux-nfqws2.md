# Linux backend: nfqws2 + nftables/iptables

Этап 6 (`docs/rust-core-migration.md`) делает Linux полноценной платформой
Rust-ядра. Windows-путь не меняется: `winws2.exe` и WinDivert остаются как были,
а выбор движка идёт через `PlatformCapabilities`.

## Что где лежит

| Слой | Файл |
| --- | --- |
| Выбор runtime-пака | `zen-core::paths::{WINDOWS_RUNTIME_PACK, LINUX_RUNTIME_PACK}`, `PlatformCapabilities.runtime_pack` |
| Linux-процессы (process group) | `zen-platform/src/linux/process.rs` |
| Firewall-контроллер и Drop-guard | `zen-platform/src/linux/firewall.rs` |
| nftables (основной) | `zen-platform/src/linux/nftables.rs` |
| iptables (fallback) | `zen-platform/src/linux/iptables.rs` |
| euid / CAP_NET_ADMIN | `zen-platform/src/linux/privileges.rs` |
| `/var/cache/zapret`, `o+x`, 0755/0644 | `zen-platform/src/linux/cache.rs` |
| systemd unit и XDG autostart | `zen-platform/src/linux/service.rs`, `zapret-zen-core --service` |
| Linux `PlatformSystem` | `zen-platform/src/linux/mod.rs` |
| Пак | `runtime/zapret2-linux/` |
| Сборка движка | `scripts/build_nfqws2.sh` |

## Запуск

1. Собрать движок на целевой машине:

   ```bash
   sudo apt-get install -y build-essential git pkg-config \
     libnetfilter-queue-dev libnfnetlink-dev libmnl-dev libcap-dev \
     libluajit-5.1-dev zlib1g-dev
   scripts/build_nfqws2.sh
   ```

   Скрипт печатает версию zapret2, путь `nfqws2` и строки `--help` для
   использованных флагов. Готовых бинарей в релизах zapret2 нет, поэтому
   `runtime/zapret2-linux/bin/nfqws2` не коммитится.

2. `start_component "zapret"` собирает runtime из `runtime/zapret2-linux`,
   компилирует стратегию в `Dialect::Linux`, выбирает свободный `--qnum`
   (200–299) и ставит правила NFQUEUE до запуска процесса.
3. Readiness: процесс жив и в `logs/zapret.log` есть привязка очереди
   (`queue`/`qnum`/`nfqueue`). Если движок не привязался к очереди, старт
   завершается ошибкой и правила снимаются.
4. `stop_component "zapret"` завершает process group, снимает правила и
   удаляет активный runtime.

## Правила перехвата

nftables (основной) повторяет схему upstream:

```
table inet zapret_zen
  chain post       { type filter hook postrouting priority 101; }
  chain pre        { type filter hook prerouting  priority -101; }
  chain predefrag  { type filter hook output      priority -401; }

  predefrag: mark & 0x40000000 != 0x00000000 notrack
  post: meta mark and 0x40000000 == 0 <loopback/local exclusion>
        tcp dport {80,443} ct original packets 1-12 queue num N bypass
  pre:  meta mark and 0x40000000 == 0 <loopback/local exclusion>
        tcp sport {80,443} ct reply packets 1-12 queue num N bypass
```

- обратное направление (`pre`) заполняется всегда: `--wf-tcp-in`/`--wf-udp-in`
  в стратегиях нет, а на Windows входящие `SYN+ACK`/`FIN`/`RST` добавляет сам
  конструктор фильтров WinDivert. `nfqws2` получает только то, что поставил
  netfilter, поэтому `dialect::capture_reply_direction` зеркалит каждый
  исходящий порт во входящий — как `NFQWS2_TCP_PKT_IN`/`NFQWS2_UDP_PKT_IN` в
  `config.default` upstream. Без этого `--in-range` по байтам сервера,
  `wssize_first_retry` и `wssize_compensate` работать не могут;
- `mark 0x40000000` не даёт обработать пакет дважды;
- `ct original/reply packets 1-12` не гоняет через userspace всё соединение;
- `queue ... bypass` отпускает пакет, если `nfqws2` не успел/упал;
- loopback (`oifname/iifname != "lo"`) и локальные адреса (RFC1918,
  link-local, loopback, `::1`, `fe80::/10`) исключены;
- `sysctl -w net.netfilter.nf_conntrack_tcp_be_liberal=1` выполняется
  best-effort;
- apply идемпотентен: таблица удаляется и создаётся заново;
- teardown удаляет таблицу.

iptables fallback использует `mangle`-цепочки `ZAPRET_ZEN_OUT` /
`ZAPRET_ZEN_PRE`, `raw`-цепочку `ZAPRET_ZEN_RAW` для `CT --notrack`,
`multiport` и `connbytes --connbytes 1:12 --connbytes-dir original|reply`.
`ip6tables` добавляется, если он есть.

Если нет ни `nft`, ни `iptables`, возвращается явная ошибка
`no capture backend: install nftables or iptables`.

## YouTube WS-профиль включается только на Windows

`nfqws2` применяет к потоку ровно один профиль — первый, чьи фильтры совпали.
Профиль `GooglevideoWS` (`%YoutubeWSProfile%`) в стратегиях стоит *перед*
общими профилями, поэтому на Linux он забирал себе весь
`*.googlevideo.com:443` и отбирал трафик у профиля `Youtube` с
`multisplit:seqovl=681:seqovl_pattern=tls_google`, который и обходит DPI на
видео-CDN. `www.youtube.com` при этом продолжал работать из общего профиля —
отсюда «сайт открывается, видео не грузится».

Поэтому `command::resolve_youtube_ws_args` для POSIX-диалекта оставляет только
`--ipcache-hostname` (полезен сам по себе — hostlist может матчиться по IP), а
сам профиль и `wssize-*.lua` не разворачивает; в `warnings` стратегии попадает
пометка `Windows-only`. На Windows argv `winws2` не меняется.

## Диагностика запуска

- `logs/zapret.log` — перед маркером сессии пишется баннер: capture-backend,
  номер очереди, план захвата (все четыре направления), путь к `nfqws2`,
  полный argv и предупреждения стратегии. Баннер начинается с `[` и попадает
  *до* маркера, поэтому ни проверка готовности (она читает только байты после
  маркера), ни поиск ошибки его не учитывают;
- `logs/zapret-capture.log` — каждая команда `nft`/`iptables`/`sysctl` с
  результатом и `stderr`. Ведёт `zen_platform::LoggedCommandRunner`, включается
  через `zen_platform::system_with_command_log`; на не-Linux платформах файл не
  создаётся;
- привилегированный helper пишет в `zapret.log` фактическую команду запуска
  `nfqws2` и весь nft-скрипт, который применяет, — иначе отклонённое правило
  выглядит как «движок не стартовал» с пустым логом;
- оба файла показывает вкладка логов (`logging_service`).

## Права и кэш
- `privileges::require_net_admin()` проверяет `euid == 0` или бит 12
  (`CAP_NET_ADMIN`) в `CapEff`. Ядро не вызывает `pkexec`/`sudo`; elevation —
  задача Python-bootstrap.
- root-сессия: `/var/cache/zapret`; пользовательская:
  `$XDG_CACHE_HOME/zapret` или `~/.cache/zapret`.
- для системного режима каждый родитель кэша обязан иметь `o+x`; иначе
  возвращается ошибка с путём и подсказкой `chmod o+x`.
- каталоги `0755`, списки `0644`, `nfqws2` — `0755`. Это позволяет движку
  читать файлы после сброса привилегий.

## Запуск без повторного пароля

- GUI никогда не работает от root. Единственная привилегированная точка —
  `zapret-zen-privileged serve-privileged`, запускаемая через `pkexec`; она
  открывает Unix-сокет `0600` и проверяет `SO_PEERCRED` на каждом запросе.
- Воркер не завершается вместе с GUI: он следит за процессом-родителем
  (`--parent-pid`) и при его исчезновении — в том числе после краха — гасит
  `nfqws2` и снимает nft-правила, но продолжает слушать сокет. Следующий
  запуск переиспользует его без окна polkit. Бездействующий воркер
  завершается по `--idle-timeout` (по умолчанию 2 часа,
  `ZAPRET_ZEN_PRIV_IDLE_TIMEOUT`, `0` — никогда) и при выходе из сессии, когда
  systemd удаляет `/run/user/<uid>`.
- `packaging/linux/49-zapret-zen.rules` разрешает беспарольный старт
  установленного helper для групп `wheel` (Arch, Fedora) и `sudo`
  (Debian, Ubuntu): эти пользователи и так могут получить root. Остальные
  проходят обычную аутентификацию по `org.zapretzen.policy`; удаление файла
  правила возвращает запрос пароля для всех.
- `pkexec` запускается в отдельной группе процессов, но в той же сессии
  logind: `setsid` заставил бы polkit считать запрос неактивным и спрашивать
  пароль каждый раз.
- `setcap` на `nfqws2`/`nft` сознательно не используется: движку нужен root
  ещё и для `/etc/hosts`, `sysctl`, `modprobe` и staging в
  `/var/cache/zapret-zen`, а capabilities слетают при каждом обновлении файлов.

## Очистка после падения

- `CaptureGuard` снимает правила при обычном `Drop` (ошибка, паника).
- На каждый apply запускается `sh`-watchdog, который держит pipe. При смерти
  sidecar (включая `SIGINT`/`SIGKILL`) pipe закрывается, watchdog убивает
  process group `nfqws2` и удаляет таблицу/цепочки. Поэтому `kill -9` не
  оставляет правил и процессов.
- `FirewallController::Drop` и `stop_component` снимают правила штатно.

## Ручной root-тест

Выполнять на Linux (WSL/VM/отдельная машина) под root:

```bash
# 1. исходное состояние
sudo nft list ruleset > /tmp/nft-before.txt

# 2. старт
printf '%s\n' '{"id":"1","action":"start_component","payload":{"component_id":"zapret"}}' \
  | sudo ./zapret-zen-core --install-root /opt/zapret-zen
sudo nft list table inet zapret_zen
pgrep -a nfqws2

# 3. stop
printf '%s\n' '{"id":"2","action":"stop_component","payload":{"component_id":"zapret"}}' \
  | sudo ./zapret-zen-core --install-root /opt/zapret-zen
sudo nft list table inet zapret_zen   # ожидается "No such file or directory"
pgrep -a nfqws2                        # пусто

# 4. kill -9
printf '%s\n' '{"id":"3","action":"start_component","payload":{"component_id":"zapret"}}' \
  | sudo ./zapret-zen-core --install-root /opt/zapret-zen &
sleep 5
kill -9 <pid sidecar>
sleep 2
sudo nft list table inet zapret_zen   # таблицы быть не должно
pgrep -a nfqws2                        # процесса быть не должно
```

Проверить путь кэша:

```bash
# системный путь
ls -ld /var/cache/zapret /var/cache/zapret/_active_*
# домашний путь в системном режиме должен дать ошибку про o+x
ZAPRET_ZEN_ALLOW_HOME_CACHE=0 sudo ./zapret-zen-core --install-root /opt/zapret-zen
```

## Версия и флаги

`scripts/build_nfqws2.sh` печатает:

```
zapret2 version: <git describe / nfqws2 --version>
nfqws2 path:     <repo>/runtime/zapret2-linux/bin/nfqws2
architecture:    <uname -m>
nfqws2 --help (flags used by the Rust core):
  ...
```

Ядро использует `--qnum`, `--lua-init=@...`, `--filter-tcp`, `--filter-udp`,
`--filter-l7`, `--hostlist*`, `--ipset*`, `--payload`, `--template`,
`--import`, `--new`, `--lua-desync`, `--blob`, `--in-range`, `--out-range`.
Их наличие проверяется `--help` при сборке пака; при отсутствии печатается
предупреждение и ссылка на upstream manual.

## CI

`.github/workflows/ci.yml`:

- `core-linux` — `cargo fmt --check`, `cargo clippy -D warnings`,
  `cargo test --workspace` и `scripts/build_nfqws2.sh` на `ubuntu-latest`;
- `core-windows` — те же Rust-проверки и
  `python -m unittest discover -s tests -p "test_*.py"`;
- `build-windows-x64` — существующая Nuitka-сборка, не изменена.
