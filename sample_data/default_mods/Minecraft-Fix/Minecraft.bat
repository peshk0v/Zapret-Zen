@echo off
chcp 65001 > nul
:: 65001 - UTF-8
::
:: Minecraft Fix - main strategy (zapret2 multisplit 4pda, payload=all, out-range n4)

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
--out-range=-n4 ^
--payload=all ^
--lua-desync=multisplit:pos=1:seqovl=582:seqovl_pattern=tls_4pda:payload=all ^
--new ^
%YoutubeWSProfile% ^
--name="Domain Quic" ^
--filter-udp=443 ^
--hostlist="%LISTS%list-general.txt" ^
--hostlist="%LISTS%list-general-user.txt" ^
--import=h ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=6 ^
--out-range=-n2 ^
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
--lua-desync=multisplit:pos=1:seqovl=568:seqovl_pattern=tls_4pda ^
--new ^
--name="Youtube" ^
--filter-tcp=443 ^
--hostlist="%LISTS%list-google.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_google:ip_id=zero ^
--new ^
--name="Domain TLS" ^
--filter-tcp=80,443 ^
--hostlist="%LISTS%list-general.txt" ^
--hostlist="%LISTS%list-general-user.txt" ^
--import=h ^
--payload=tls_client_hello ^
--lua-desync=multisplit:pos=1:seqovl=568:seqovl_pattern=tls_4pda ^
--new ^
--name="IP Quic" ^
--filter-udp=443 ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=quic_initial ^
--lua-desync=fake:blob=quic_google:repeats=6 ^
--out-range=-n2 ^
--new ^
--name="IP TLS" ^
--filter-tcp=80,443,%GameFilter% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=tls_client_hello ^
--lua-desync=multisplit:pos=1:seqovl=568:seqovl_pattern=tls_4pda ^
--new ^
--name="GameFilter UDP" ^
--filter-udp=%GameFilter% ^
--ipset="%LISTS%ipset-all.txt" ^
--import=i ^
--payload=all ^
--lua-desync=fake:blob=quic_google:repeats=12:ip_autottl=2,3-20:payload=all ^
--out-range=-n2 ^
--new
