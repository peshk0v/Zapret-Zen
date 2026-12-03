@echo off
chcp 65001 > nul
:: 65001 - UTF-8
::
:: Unified bundle - general (ALT11.1)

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

start "zapret: %~n0" /min "%BIN%winws2.exe" --wf-tcp-out=80,443,2053,2083,2087,2096,8443,%GameFilterTCP% --wf-udp-out=443,19294-19344,50000-50100,%GameFilterUDP% %YoutubeWSOptions% ^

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
--name="Discord Voice" ^
--filter-udp=19294-19344,50000-50100 ^
--filter-l7=discord,stun ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=6 ^
--new ^
--name="Discord Media" ^
--filter-tcp=2053,2083,2087,2096,8443 ^
--hostlist-domains=discord.media ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_onetrust:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=654:seqovl_pattern=tls_onetrust ^
--new ^
--name="Youtube" ^
--filter-tcp=443 ^
--hostlist="%LISTS%list-google.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_google:repeats=8:ip_id=zero ^
--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_google:ip_id=zero ^
--new ^
--name="Domain TLS" ^
--filter-tcp=80,443 ^
--hostlist="%LISTS%list-general.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_onetrust:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=654:seqovl_pattern=tls_onetrust ^
--new ^
--name="Profile 5" ^
--filter-udp=80,443,3478-3497,42377-62133 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=11 ^
--new ^
--name="GameFilter TCP" ^
--filter-tcp=80,443,3478-3497,42377-62133,%GameFilter% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_onetrust:repeats=8 ^
--lua-desync=multisplit:pos=1:seqovl=654:seqovl_pattern=tls_onetrust ^
--new ^
--name="Voice" ^
--filter-udp=3478-3497,42377-62133 ^
--filter-l7=stun ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=6 ^
--new ^
--name="Voice" ^
--filter-tcp=3478-3497,42377-62133 ^
--filter-l7=stun ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_onetrust:repeats=6 ^
--new ^
--name="GameFilter UDP" ^
--filter-udp=%GameFilter% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=quic_google:repeats=10:payload=all:ip_autottl=2,3-20 ^
--out-range=-n2
