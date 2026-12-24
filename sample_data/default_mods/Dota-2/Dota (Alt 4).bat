@echo off
chcp 65001 > nul
:: 65001 - UTF-8
::
:: Dota 2 - alternative strategy (mixed fake/multisplit, game ports split out)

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

start "zapret: %~n0" /min "%BIN%winws2.exe" --wf-tcp-out=80,443,2053,2083,2087,2096,8443,13000,14000,14008,14020,14021,14022,14023,14024,%GameFilter% --wf-udp-out=443,19294-19344,50000-50100,3074,3478-3480,3659,1000-20000,%GameFilter% %YoutubeWSOptions% ^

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
--lua-desync=fake:blob=quic_google:repeats=8 ^
--out-range=-n2 ^
--new ^
--name="Discord Voice" ^
--filter-udp=19294-19344,50000-50100 ^
--filter-l7=discord,stun ^
--import=i ^
--payload=discord_ip_discovery,stun ^
--lua-desync=fake:blob=ACTIVE_DISCORD:repeats=6 ^
--out-range=-n2 ^
--new ^
--name="Domain HTTP" ^
--filter-tcp=80 ^
--hostlist="%LISTS%list-general.txt" ^
--import=h ^
--payload=http_req ^
--lua-desync=fake:blob=tls_google:tcp_ts=-600000:tcp_md5:repeats=4 ^
--lua-desync=multisplit:pos=2 ^
--new ^
--name="Discord Media" ^
--filter-tcp=2053,2083,2087,2096,8443 ^
--hostlist-domains=discord.media ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_4pda ^
--new ^
--name="Domain TLS" ^
--filter-tcp=443 ^
--hostlist="%LISTS%list-general.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_google:repeats=3 ^
--new ^
--name="IP Quic" ^
--filter-udp=443 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=8 ^
--out-range=-n2 ^
--new ^
--name="IP HTTP" ^
--filter-tcp=80 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=http_req ^
--lua-desync=fake:blob=tls_google:tcp_ts=-600000:tcp_md5:repeats=4 ^
--lua-desync=multisplit:pos=2 ^
--new ^
--name="IP TLS" ^
--filter-tcp=443 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=tls_client_hello ^
--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_google:repeats=4 ^
--new ^
--name="Game TLS" ^
--filter-tcp=13000,14000,14008,14020-14024 ^
--import=i ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_google:repeats=8 ^
--new ^
--name="GameFilter TCP" ^
--filter-tcp=%GameFilter% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=tls_client_hello ^
--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_4pda ^
--new ^
--name="Game UDP STUN" ^
--filter-udp=3074,3478-3480,3659 ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=ACTIVE_GAME:repeats=6:ip_autottl=2,3-20:payload=all ^
--out-range=-n2 ^
--new ^
--name="Game UDP" ^
--filter-udp=1000-20000,%GameFilter% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=quic_google:repeats=8:ip_autottl=2,3-20:payload=all ^
--out-range=-n2 ^
--new
