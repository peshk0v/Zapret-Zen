@echo off
chcp 65001 > nul
:: 65001 - UTF-8
::
:: Fortnite - Epic/STUN ports split out, single GameFilter profile
:: The v1 files general (ALT9.1).bat and general (ALT9.1.1).bat were
:: byte-identical. ALT9.1 keeps this strategy, ALT9.1.1 keeps a distinct
:: variant (see its header) - both remain real strategies.

cd /d "%~dp0"
call service.bat status_zapret
call service.bat check_updates
call service.bat load_game_filter
call service.bat load_youtube_ws
call service.bat load_user_lists
echo:

set "BIN=%~dp0bin\"
set "LISTS=%~dp0lists\"
set "LUA=%~dp0lua\"
cd /d %BIN%

start "zapret: %~n0" /min "%BIN%winws2.exe" --wf-tcp-out=80,443,2053,2083,2087,2096,8443,%GameFilterTCP% --wf-udp-out=443,19294-19344,50000-50100,5222,5795,6250,9000-10000,15000-15999,%GameFilterUDP% %YoutubeWSOptions% ^

--lua-init=@"%LUA%blobs.lua" ^
--lua-init=@"%LUA%zapret-lib.lua" ^
--lua-init=@"%LUA%zapret-antidpi.lua" ^

--template=i ^
--ipset-exclude="%LISTS%ipset-exclude.txt" --ipset-exclude="%LISTS%ipset-exclude-user.txt" ^
--new ^

--template=h ^
--hostlist-exclude="%LISTS%list-exclude.txt" --hostlist-exclude="%LISTS%list-exclude-user.txt" ^
--import=i ^
--new ^

%YoutubeWSProfile% ^
--name="Domain Quic" ^
--filter-udp=443 ^
--hostlist="%LISTS%list-general.txt" ^
--import=h ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=6 ^
--new ^
--name="Discord Voice" ^
--filter-udp=19294-19344,50000-50100 ^
--filter-l7=discord,stun ^
--import=i ^
--payload=discord_ip_discovery,stun ^
--lua-desync=fake:blob=ACTIVE_DISCORD:repeats=6 ^
--new ^
--name="Discord Media" ^
--filter-tcp=2053,2083,2087,2096,8443 ^
--hostlist-domains=discord.media ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=hostfakesplit:host=ozon.ru:tcp_ts=-600000:repeats=4 ^
--new ^
--name="Youtube" ^
--filter-tcp=443 ^
--hostlist="%LISTS%list-google.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=hostfakesplit:host=www.google.com:tcp_ts=-600000:ip_id=zero:repeats=4 ^
--new ^
--name="Domain TLS" ^
--filter-tcp=80,443 ^
--hostlist="%LISTS%list-general.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=hostfakesplit:host=ozon.ru:tcp_ts=-600000:tcp_md5:repeats=4 ^
--new ^
--name="IP Quic" ^
--filter-udp=443,3478-3497,42377-62133 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=6 ^
--new ^
--name="IP TLS" ^
--filter-tcp=80,443,3478-3497,42377-62133,%GameFilter% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=tls_client_hello ^
--lua-desync=hostfakesplit:host=ozon.ru:tcp_ts=-600000:repeats=4 ^
--new ^
--name="Epic STUN (UDP)" ^
--filter-udp=3478-3497,42377-62133 ^
--filter-l7=stun ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=quic_google:repeats=6 ^
--new ^
--name="Epic STUN (TCP)" ^
--filter-tcp=3478-3497,42377-62133 ^
--filter-l7=stun ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=tls_onetrust:repeats=6 ^
--new ^
--name="Fortnite UDP" ^
--filter-udp=5222,5795,6250,9000-10000,15000-15999 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=ACTIVE_GAME:repeats=12:payload=all ^
--out-range=-n2 ^
--new ^
--name="GameFilter UDP" ^
--filter-udp=%GameFilter% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=quic_google:repeats=6:ip_autottl=2,3-20:payload=all ^
--out-range=-n2 ^
--new
