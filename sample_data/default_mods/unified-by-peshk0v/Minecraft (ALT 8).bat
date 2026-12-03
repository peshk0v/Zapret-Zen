@echo off
chcp 65001 > nul
:: 65001 - UTF-8
::
:: Unified bundle - Minecraft (ALT 8)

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

start "zapret: %~n0" /min "%BIN%winws2.exe" --wf-tcp-out=80,443,25565 --wf-udp-out=443,50000-65535,25565 %YoutubeWSOptions% ^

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
--name="Profile 1" ^
--filter-udp=50000-65535 ^
--payload=all ^
--lua-desync=fake:blob=stun:payload=all ^
--new ^
--name="Minecraft" ^
--filter-tcp=80,443,25565 ^
--hostlist="%~dp0lists\list-general.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=fake:blob=tls_google:repeats=6:tcp_md5:ip_autottl=2,3-20 ^
--lua-desync=fake:blob=tls_google:tcp_md5:ip_autottl=2,3-20 ^
--lua-desync=multisplit:pos=2:tcp_md5:ip_autottl=2,3-20
