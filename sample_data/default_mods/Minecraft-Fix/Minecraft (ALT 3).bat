@echo off
chcp 65001 > nul
:: 65001 - UTF-8
::
:: Minecraft Fix - fake + multisplit with max.ru pattern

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

start "zapret: %~n0" /min "%BIN%winws2.exe" --wf-tcp-out=80,443,2053,2083,2087,2096,8443,25565,%GameFilterTCP% --wf-udp-out=443,19294-19344,50000-50100,%GameFilterUDP% %YoutubeWSOptions% ^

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

--name="Minecraft" ^
--filter-tcp=25565 ^
--import=i ^
--out-range=-n5 ^
--payload=all ^
--lua-desync=fake:blob=tls_onetrust:tcp_ts=-600000:repeats=8:payload=all ^
--lua-desync=multisplit:pos=1:seqovl=654:seqovl_pattern=tls_onetrust:payload=all ^
--new ^
%YoutubeWSProfile% ^
--name="Domain Quic" ^
--filter-udp=443 ^
--hostlist="%LISTS%list-general.txt" ^
--hostlist="%LISTS%list-general-user.txt" ^
--import=h ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=11 ^
--new ^
--name="Discord Voice" ^
--filter-udp=19294-19344,50000-50100 ^
--filter-l7=discord,stun ^
--import=i ^
--payload=discord_ip_discovery,stun ^
--lua-desync=fake:blob=ACTIVE_DISCORD:repeats=3 ^
--new ^
--name="Discord Media" ^
--filter-tcp=2053,2083,2087,2096,8443 ^
--hostlist-domains=discord.media ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_google:tcp_ts=-600000:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_google ^
--new ^
--name="Youtube" ^
--filter-tcp=443 ^
--hostlist="%LISTS%list-google.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=hostfakesplit:host=www.google.com:tcp_ts=-600000:ip_id=zero ^
--new ^
--name="Domain TLS" ^
--filter-tcp=80,443 ^
--hostlist="%LISTS%list-general.txt" ^
--hostlist="%LISTS%list-general-user.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_onetrust:tcp_ts=-600000:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=664:seqovl_pattern=tls_onetrust ^
--payload=http_req ^
--lua-desync=fake:blob=tls_onetrust:tcp_ts=-600000:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=664:seqovl_pattern=tls_onetrust ^
--new ^
--name="IP Quic" ^
--filter-udp=443 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=11 ^
--new ^
--name="IP TLS" ^
--filter-tcp=80,443,8443 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_onetrust:tcp_ts=-600000:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=664:seqovl_pattern=tls_onetrust ^
--payload=http_req ^
--lua-desync=fake:blob=tls_onetrust:tcp_ts=-600000:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=664:seqovl_pattern=tls_onetrust ^
--new ^
--name="GameFilter TCP" ^
--filter-tcp=%GameFilterTCP% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_onetrust:tcp_ts=-600000:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=664:seqovl_pattern=tls_onetrust ^
--payload=http_req ^
--lua-desync=fake:blob=tls_onetrust:tcp_ts=-600000:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=664:seqovl_pattern=tls_onetrust ^
--payload=all ^
--lua-desync=fake:blob=tls_onetrust:tcp_ts=-600000:repeats=8:payload=all ^
--lua-desync=multisplit:pos=1:seqovl=664:seqovl_pattern=tls_onetrust ^
--out-range=-n4 ^
--new ^
--name="GameFilter UDP" ^
--filter-udp=%GameFilterUDP% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=quic_google:repeats=10:payload=all ^
--out-range=-n4 ^
--new
