-- Подделка QUIC v2 перед первым исходящим QUIC v1 Initial.
--
-- Взято из Flowseal/zapret-discord-youtube 2.0.0 (lua/quic-upgrade.lua, MIT,
-- © 2024–2026 Flowseal, © 2016–2026 bol-van). Поставляется в бандл как
-- engines/zapret/lua/nz-quic-upgrade.lua через build.cmd и pack.cmd.
--
-- Зачем: на первом исходящем пакете QUIC v1 (версия 00 00 00 01) берёт
-- настоящие DCID/SCID соединения и шлёт перед ним 1200-байтный пакет
-- с заголовком QUIC v2 (0xd0 0x6b 0x33 0x43 0xcf, RFC 9369) и нулями.
-- Работает только В ПАРЕ после fake (в одиночку без fake — 0 из 30).
-- Замер A/B/A 07.12 (SevenSky, Universal V13 YT FIX, 10 зарубежных узлов
-- googlevideo): с fake + quic_upgrade 120 из 120 (100 %) против 127 из 150
-- (84,7 %) на базе; потоковая загрузка 10 МБ по HTTP/3 — 6 из 6 (~110–136 Мбит/с),
-- поток после v2-пакета сервер не рвёт и не замедляет.

local quic_v1 = string.char(0, 0, 0, 1)
local quic_v2_long_header = string.char(0xd0, 0x6b, 0x33, 0x43, 0xcf)

function quic_upgrade(ctx, desync)
    if not desync.outgoing or not desync.dis.udp or not replay_first(desync) then
        return
    end

    local payload = desync.dis.payload
    if #payload < 7 or payload:sub(2, 5) ~= quic_v1 then
        return
    end

    local dcid_length = payload:byte(6)
    local scid_length = payload:byte(7 + dcid_length)
    if dcid_length < 8 or dcid_length > 20 or not scid_length or scid_length > 20 then
        return
    end

    local header_end = 7 + dcid_length + scid_length
    if #payload < header_end then
        return
    end

    local header = quic_v2_long_header .. payload:sub(6, header_end)
    rawsend_payload_segmented(desync, header .. string.rep("\0", 1200 - #header))
end
