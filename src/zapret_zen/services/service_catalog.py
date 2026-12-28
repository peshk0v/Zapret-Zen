from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ServicePreset:
    id: str
    title_ru: str
    title_en: str
    description_ru: str
    description_en: str
    icon_file: str
    accent: str
    short_description_ru: str = ""
    short_description_en: str = ""


@dataclass(frozen=True, slots=True)
class ServiceCategory:
    id: str
    title_ru: str
    title_en: str
    description_ru: str
    description_en: str
    icon_file: str
    member_ids: tuple[str, ...]


SERVICE_CATEGORIES: tuple[ServiceCategory, ...] = (
    ServiceCategory(
        id="gaming",
        title_ru="Игры",
        title_en="Gaming",
        description_ru="Игры, лаунчеры и игровые платформы",
        description_en="Games, launchers, and gaming platforms",
        icon_file="gaming.svg",
        member_ids=(
            "aion-2", "albion-online", "arc-raiders", "arknights", "battle-net",
            "dead-by-daylight", "dnd", "ea-origin", "easy-anti-cheat", "epic-games",
            "gog", "goose-goose-duck", "hoyoverse", "itch-io", "league-of-legends",
            "minecraft", "mtg-arena", "nexon", "nintendo", "photon",
            "playstation-network", "riot-games", "roblox", "rockstar", "steam",
            "ubisoft", "valheim", "wardogs", "xbox-live",
        ),
    ),
    ServiceCategory(
        id="socials",
        title_ru="Соцсети и общение",
        title_en="Social & Messaging",
        description_ru="Соцсети, мессенджеры и видеозвонки",
        description_en="Social networks, messengers, and video calls",
        icon_file="socials.svg",
        member_ids=(
            "discord", "telegram-desktop", "signal", "viber", "whatsapp",
            "facetime", "facebook", "instagram", "tiktok", "x-twitter",
            "reddit", "bluesky", "pinterest", "linkedin", "wplace",
        ),
    ),
    ServiceCategory(
        id="media",
        title_ru="Медиа и стриминг",
        title_en="Media & Streaming",
        description_ru="Видео, музыка, стриминг и медиасервисы",
        description_en="Video, music, streaming, and media services",
        icon_file="media.svg",
        member_ids=(
            "youtube", "twitch", "kick", "netflix", "crunchyroll",
            "vimeo", "spotify", "soundcloud", "tmdb", "seriesgraph",
            "donationalerts",
        ),
    ),
    ServiceCategory(
        id="ai",
        title_ru="Нейросети",
        title_en="AI",
        description_ru="Нейросети и AI-сервисы",
        description_en="Neural networks and AI services",
        icon_file="ai.svg",
        member_ids=(
            "ai", "chatgpt", "claude", "deepseek", "gemini",
            "grok", "huggingface", "mistral", "perplexity",
        ),
    ),
    ServiceCategory(
        id="dev",
        title_ru="Разработка",
        title_en="Development",
        description_ru="Код, репозитории, пакеты и инструменты разработчика",
        description_en="Code, repositories, packages, and developer tools",
        icon_file="dev.svg",
        member_ids=("github", "jetbrains", "stackoverflow", "npm", "pypi", "docker"),
    ),
    ServiceCategory(
        id="workplace",
        title_ru="Работа и документы",
        title_en="Workplace",
        description_ru="Документы, совместная работа и справочные ресурсы",
        description_en="Documents, collaboration, and reference resources",
        icon_file="workplace.svg",
        member_ids=(
            "figma", "notion", "obsidian", "miro", "atlassian",
            "slack", "zoom", "medium", "wikipedia", "fandom",
        ),
    ),
    ServiceCategory(
        id="files",
        title_ru="Файлы и торренты",
        title_en="Files & Torrents",
        description_ru="Облачные хранилища, архивы и торрент-трекеры",
        description_en="Cloud storage, archives, and torrent trackers",
        icon_file="files.svg",
        member_ids=("dropbox", "proton", "archive-org", "rutor", "rutracker"),
    ),
    ServiceCategory(
        id="platform",
        title_ru="Платформы и сервисы",
        title_en="Platforms",
        description_ru="Базовые платформы, облака, проверка сети и безопасности",
        description_en="Core platforms, clouds, network and security checks",
        icon_file="services.svg",
        member_ids=(
            "amazon", "apple", "google", "microsoft-store", "cloudflare",
            "cloudfront", "speedtest", "captcha", "virustotal",
        ),
    ),
)


SERVICE_CATEGORY_MEMBER_IDS: set[str] = set()
for _cat in SERVICE_CATEGORIES:
    SERVICE_CATEGORY_MEMBER_IDS.update(_cat.member_ids)


def service_category_for_id(service_id: str) -> str | None:
    for _cat in SERVICE_CATEGORIES:
        if service_id in _cat.member_ids:
            return _cat.id
    return None


def service_ids_in_categories() -> set[str]:
    return set(SERVICE_CATEGORY_MEMBER_IDS)


ALWAYS_APPLY_SERVICE_IDS: tuple[str, ...] = ("cloudflare", "clouds")


SERVICE_PRESETS: tuple[ServicePreset, ...] = (
    ServicePreset("discord", "Discord", "Discord", "Голосовой чат, сообщения и медиа Discord", "Voice chat, messaging, and Discord media", "discord.png", "#5865f2", "Голосовой чат, сообщения и медиа", "Voice chat, messages, and media"),
    ServicePreset("youtube", "YouTube", "YouTube", "Видео, превью, Shorts и CDN Google", "Video playback, thumbnails, Shorts, and Google CDN", "youtube.png", "#ff0033"),
    ServicePreset("telegram-desktop", "Telegram", "Telegram", "Десктопное приложение Telegram для ПК", "Telegram desktop app for PC", "telegram-desktop.png", "#26a5e4", "Десктопное приложение Telegram", "Telegram desktop app"),
    ServicePreset("roblox", "Roblox", "Roblox", "Игровая платформа и CDN Roblox", "Roblox platform and CDN", "roblox.png", "#d8dde8"),
    ServicePreset("dnd", "D&D", "D&D", "D&D Beyond, Roll20, Foundry VTT и инструменты", "D&D Beyond, Roll20, Foundry VTT, and tools", "dnd.png", "#9b2335", "D&D Beyond, Roll20, Foundry VTT", "D&D Beyond, Roll20, Foundry VTT"),
    ServicePreset("tiktok", "TikTok", "TikTok", "Лента, видео, авторизация и CDN TikTok", "Feed, video playback, auth, and TikTok CDN", "tiktok.png", "#25f4ee", "Лента, видео, авторизация и CDN", "Feed, video, auth, and CDN"),
    ServicePreset("instagram", "Instagram", "Instagram", "Лента, фото, Reels и CDN Instagram", "Feed, photos, Reels, and Instagram CDN", "instagram.png", "#e4405f"),
    ServicePreset("epic-games", "Epic Games", "Epic Games", "Магазин, лаунчер, загрузки и сервисы Epic", "Store, launcher, downloads, and Epic services", "epic-games.png", "#eef2f8", "Магазин, лаунчер, загрузки и сервисы", "Store, launcher, downloads, and services"),
    ServicePreset("battle-net", "Battle.net", "Battle.net", "Лаунчер, игры Blizzard и загрузка контента", "Launcher, Blizzard games, and content delivery", "battle-net.png", "#148eff"),
    ServicePreset("spotify", "Spotify", "Spotify", "Веб-плеер, авторизация и музыкальный CDN", "Web player, auth, and music delivery CDN", "spotify.png", "#1ed760", "Веб-плеер и авторизация", "Web player and auth"),
    ServicePreset("reddit", "Reddit", "Reddit", "Форумы, медиа, API и статические файлы Reddit", "Communities, media, API, and Reddit static files", "reddit.png", "#ff4500", "Форумы, медиа, API и файлы Reddit", "Forums, media, API, and Reddit files"),
    ServicePreset("x-twitter", "X / Twitter", "X / Twitter", "Лента, медиа, API и короткие ссылки X", "Timeline, media, API, and X short links", "x-twitter.png", "#f2f6ff"),
    ServicePreset("github", "GitHub", "GitHub", "Сайт, raw-файлы, ассеты и GitHub Pages", "Website, raw files, assets, and GitHub Pages", "github.png", "#f0f6fc"),
    ServicePreset("riot-games", "Riot Games", "Riot Games", "Клиент Riot, авторизация и игровые сервисы", "Riot client, authentication, and game services", "riot-games.png", "#d32936", "Клиент, авторизация и игровые сервисы", "Client, auth, and game services"),
    ServicePreset("league-of-legends", "LOL", "LOL", "Клиент League и игровые серверы Riot", "League client and Riot game servers", "league-of-legends.png", "#c89b3c"),
    ServicePreset("figma", "Figma", "Figma", "Файлы, макеты и CDN Figma", "Files, projects, and Figma CDN", "figma.png", "#a259ff"),
    ServicePreset("ai", "AI", "AI", "Нейросети и AI-сервисы", "Neural networks and AI services", "ai.png", "#7c3aed", "Нейросети и AI-сервисы", "Neural networks and AI services"),
    ServicePreset("netflix", "Netflix", "Netflix", "Стриминг, постеры и CDN Netflix", "Streaming, artwork, and Netflix CDN", "netflix.png", "#e50914"),
    ServicePreset("facebook", "Facebook", "Facebook", "Лента, вход, медиа и CDN Facebook", "Feed, login, media, and Facebook CDN", "facebook.png", "#1877f2"),
    ServicePreset("wplace", "WPlace", "WPlace", "Виртуальные рабочие пространства", "Virtual workspaces", "wplace.png", "#4f73d9"),
    ServicePreset("facetime", "FaceTime", "FaceTime", "Видеозвонки Apple FaceTime", "Apple FaceTime video calls", "facetime.png", "#30d158"),
)


SERVICE_PRESET_IDS = {item.id for item in SERVICE_PRESETS}
