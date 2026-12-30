@echo off
chcp 65001 > nul
:: 65001 - UTF-8
::
:: Minecraft Fix - mixed fake/split2 variant, IPv4+IPv6 L3 filter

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
--wf-l3=ipv4,ipv6 ^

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
--out-range=-n4 ^
--payload=all ^
--lua-desync=multisplit:pos=1:seqovl=582:seqovl_pattern=tls_4pda:payload=all ^
--new ^
%YoutubeWSProfile% ^
--name="Domain Quic" ^
--filter-udp=443 ^
--hostlist="%LISTS%list-general.txt" ^
--import=h ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=6 ^
--lua-desync=udplen:increment=-2 ^
--new ^
--name="Discord Voice" ^
--filter-udp=50000-65535 ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=ACTIVE_GAME:repeats=1:payload=all ^
--new ^
--name="Domain TLS" ^
--filter-tcp=80,443 ^
--hostlist="%LISTS%list-general.txt" ^
--import=h ^
--payload=all ^
--lua-desync=fake:blob=tls_google:ip_autottl=2,3-20:tcp_md5:repeats=6:payload=all ^
--lua-desync=multisplit:pos=2:repeats=6:tcp_md5 ^
--new
