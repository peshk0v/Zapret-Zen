# Zapret-Zen — UI Structure Audit

> **Purpose.** This document describes the *current* Zapret-Zen desktop interface on the
> `feature/next-version-ui-improvements` branch before any major UX/UI redesign. It is an
> inventory and analysis of what exists today, written for an external reviewer who does not
> want to read the whole repository.
>
> **Scope of this stage.** No redesign of the Services catalog or Advanced Settings was done
> here. The only UI changes that pre-date this audit are the requested next-version changes:
> consolidated **Autostart** group in General Settings, **System / Light / Dark** theme selector
> (OLED removed), and the **Light Gray** accent with new-install default.
>
> **Method.** Static inspection of the PySide6 sources and catalog/settings data, plus
> offscreen UI checks. File/line references are to `src/zapret_zen/ui/main_window.py` unless
> another file is named. Line numbers refer to this branch.

---

## 1. Application shell and architecture (quick map)

- **Desktop UI:** Python + PySide6 (Qt 6), frameless main window, one `QStackedWidget` of three
  pages. No Tauri, no web UI. `src/zapret_zen/ui/main_window.py` is the main window and hosts
  almost all page builders; `src/zapret_zen/ui/advanced_settings.py` is the separate Advanced
  Settings window; `src/zapret_zen/ui/pages/logs.py` is the Logs page; `pages/components.py`
  is the scroll container for component cards; `ui/service_card_base.py` draws service cards;
  `ui/theme.py` contains theme CSS, theme registry, accent palette and stylesheet generation.
- **Core:** Rust (`core-rs/`, `zapret_zen_core` Python extension) provides settings, catalog,
  merge/strategy, firewall/capture and supervisor actions. Python uses a backend bridge and
  JSON/line-based requests; the UI keeps optimistic state and refreshes from payloads.
- **Window:** minimum 720×440, default/remembered size and position; frameless, custom title
  bar, rounded-corner support on Linux, custom edge resize handles. The sidebar auto-collapses
  below `_SIDEBAR_AUTO_COLLAPSE_WIDTH` and temporarily reveals on hover.
- **Three primary pages:** `Dashboard` (index 0), `Services` (index 1), `Settings` (index 2).
  There is no separate top-level Files, Logs, Mods, Components or Routing page in the main
  navigation; those live in the Services page details or inside Advanced Settings.

---

## 2. Main Window (per request §8.1)

### 2.1 Title bar (`_build_title_bar`, lines ~8176–8288)

| Element | Behaviour |
| --- | --- |
| `Zapret-Zen` title label | Brand text (not translated; proper name). |
| `by peshk0v` | Author label (not translated; proper name). |
| Restart capsule (`…Restarting Zapret…`) | Hidden by default. Shown while the backend reports `zapret_restart` progress; moves between title bar and dashboard status slot depending on page/state. |
| Minimise button | Minimises natively; `AppDialog` subwindows use their own title bars. |
| Close button | Runs `close()`; depending on `start_in_tray` / close-to-tray logic it hides to tray or starts exit flow (see `_should_background_on_close`, `closeEvent`). |
| Drag region | Entire title bar is draggable (native move on Linux/X11/Wayland where available). |

The title bar height adapts between full and compact variants when the window is low.

### 2.2 Sidebar (`_build_sidebar`, lines ~8595–8635)

- Vertical icons-only panel (`SidebarPanel`) with three checkable navigation buttons:
  **Dashboard** (`home.svg`), **Services** (`services.svg`), **Settings** (`settings.svg`).
  Tooltips and icons are localised/themed. Only one button is checked at a time.
- Bottom shortcut: **GitHub** button (`github.svg`) opens
  `https://github.com/peshk0v/Zapret-Zen/` in the system browser.
- When the window is narrow the sidebar collapses to a narrow strip; hovering the strip peeks
  the full sidebar; leaving collapses it again. Clicking a nav item animates a highlight.
- Below the sidebar is the page surface (`ContentSurface` → `PagesShell` → `PagesHost` →
  `pages` stack) plus the onboarding overlay widget.

### 2.3 Dashboard (`_build_dashboard_page`, lines ~9131–9260)

- **Quick Access card** (`#QuickAccess`/`DashboardTitle`):
  - Title: localised "Quick Access".
  - **Power button** (`AnimatedPowerButton`, 132×132): master runtime toggle. Enabled after
    the startup component snapshot is available. Clicking calls `_toggle_master_runtime`.
    Animated aura (`PowerAuraWidget`) and wave/spinner frames reflect idle, starting/loading,
    restarting and active states. A `PowerBlock` status capsule (`_toggle_status_card`) is
    present but hidden until a toggle/status message is active; it displays a dot and short
    status text.
  - The old hidden `general_combo` is not shown (general strategy moved into component cards).
- **Favorites panel** (`_refresh_dashboard_favorites`, lines ~10121–10167):
  - Hidden when `favorite_service_ids` is empty; otherwise shows a row of clickable chips
    `Name · selected/not selected · mode · availability`.
  - Each chip opens the same **service details dialog** as the Services page.
  - Favorites are managed only from the service details dialog's "Favorite" checkbox
    (`_set_service_favorite`); there is no dedicated favorites manager page.
- **Profile carousel:** hooks exist (`_profile_carousel_card`, `_profile_carousel_label`,
  `_update_profile_carousel`), but the current dashboard builder initialises both to `None`
  and does not create a visible carousel. Profile methods exist in the backend (`_create_profile`,
  `_switch_profile`, `_update_profile_card_selection`) and legacy profile-card layout hooks are
  present, but no profile manager controls are mounted in the current UI builders.
- **Status indicators:** dashboard exposes the power-button/aura state, the toggle status
  capsule, the restart capsule and the tray icon state. `_build_status_badge` exists as a
  helper (status badge "App / Zapret / TG Proxy / Mods / Theme" titles are referenced in
  `_retranslate_ui`), but no call site creates a persistent status-badge row in the current
  dashboard.
- **Pinned services:** there is no UI concept labelled "pinned services". Favorites are the
  user-facing pin-like feature; routing rules carry an internal `pinned` flag in the routing
  model but the current routing table does not expose a pin control.

### 2.4 Page transitions and overlays

- Navigation switches `pages` with a custom `PageTransitionOverlay` and opacity animation;
  dashboard/Services/Settings refresh on page changes.
- A loading overlay (`LoadingOverlay` / `LoadingCard`) covers startup/expensive actions.
- The onboarding overlay (`OnboardingPageWidget`) is a separate full-content layer shown on
  first run or from Advanced Settings → System → "Configure again".
- Toast notifications use the system tray icon (`_toast_notification`), gated by
  `tray_notifications_enabled`.

---

## 3. Services (per request §8.2)

### 3.1 Page layout and navigation

`_build_services_page`, lines ~9283–9390:

1. **Hero card:** title "Choose services", subtitle, selected-count chip
   (`Selected: X of Y`), hint paragraph, and the **Add mod** primary button in the same row.
   The Add mod button is the only mod-related button on this page (see §4).
2. **Scrollable category grid** (`QGridLayout` inside `ServicesScroll`):
   - One `ServiceCategoryCard` per category (built by `_create_category_cards`, line ~9533).
   - Card header: icon, title, description, selected checkmark. Clicking the header toggles
     the whole category (`toggled` → `_on_service_card_toggled` adds/removes all member ids,
     effectively selecting/deselecting the category).
   - Expand toggle (`ExpandToggleButton`) reveals a scrollable list of `ServiceToggleCard`
     rows (one per service known for the category), each with icon, title, background tint
     when selected, and a `⋯` **details** button (`ServiceToggleCard`, lines ~995–1060).
     Clicking a row toggles that single service; clicking `⋯` opens the details dialog.
   - The selected state of a category header is `any(member id selected)` (not "all"); a
     partially selected category therefore shows the full selected check visual.
3. **Floating Save button** (`_services_save_btn`): appears bottom-right only when the staged
   selection differs from the saved `selected_service_ids` (deferred selection mode); clicking
   saves. In non-deferred mode selection changes are saved immediately/optimistically and
   synced to the backend (`set_selected_services`).
4. **No search or filter on the main Services page.** A search field exists only inside the
   onboarding Services panel (`_build_onboarding_services_panel`).

**Service selection semantics**

- `selected_service_ids` stores service preset IDs; backend/runtime merges them into lists
  and routing. Selecting `fortnite` locally forces `zapret_ipset_mode=any` and
  `zapret_game_filter_mode=tcpudp`; selecting the generic `ai` service forces
  `selected_dns_preset="xbox-dns"` (`_apply_fortnite_service_preferences_locally`,
  `_restore_optimistic_service_selection_if_needed`).
- Category cards and service toggles are built from `_all_service_presets()`, which merges
  `SERVICE_PRESETS` (21 route-aware presets in `services/service_catalog.py`) with catalog
  entries loaded from `core-rs/data/service_catalog_netzapret.json` and installed mods
  (`_augment_services_with_mods`, `_sync_mod_services_from_mods`).
- The catalog uses eight categories defined in `SERVICE_CATEGORIES` (`services/service_catalog.py`);
  the catalog JSON also defines a `general` group and the code can create dynamic
  `clouds`/`mods` groups for labels/entries not covered by the static categories.

### 3.2 Service details dialog (`_show_service_details`, lines ~10169–10400)

Opened from the `⋯` button on a service toggle, from a dashboard favorite chip, or from the
Add-mod/install path. Contents top-to-bottom:

1. Localised title + description (preset description, or catalog service note). Domain list
   (up to 24 domains, `…` if longer), availability line ("Availability: …").
2. For a mod-backed service (`mod:<id>`): a "Community mod · enabled/disabled/not installed"
   line and mod actions:
   - installed: **Edit**, **Enable/Disable**, **Export**, **Delete**;
   - not installed: **Install mod**, **Close** (dialog closes and returns).
3. **Favorite** checkbox (`favorite_service_ids`), only for non-mod-install-pending flow.
4. **Route mode** segmented buttons: **Auto**, **General Route**, **Own Route**
   (`_service_mode_for` default is "auto"; mod services default to "own" when mode is auto).
5. **Strategy for Own Route** combo (strategy options from general/routing options cache);
   enabled conceptually for "Own Route" (combo is always visible).
6. **Check availability** button: calls `start_routing_check_via_api` with service strategy
   and test targets (targets come from catalog `test_targets`, falling back to HTTPS domains;
   `_service_check_params`); shows progress "Checking x/y: target", updates availability
   storage via `_set_service_availability`, and reports passed/failed/blocked counts.
7. **Save** button: for "own" requires a strategy; calls routing API `set_service_mode`
   (mode + strategy_id + sections + expected revision), updates local routing config and
   dashboard favorites; errors/status are shown in the dialog status label.

**Availability/status indicators in Services**

- The category/service cards themselves do not show a live availability badge; they show
  selected/unselected styling and icons.
- Availability appears in the details dialog (label and check progress/result) and in
  dashboard favorite chips (text + tooltip). Availability values are persisted in
  `data/service_availability.json` by the backend.
- Component/runtime status is shown in the hero count chip only for selection count; runtime
  on/off is controlled by the dashboard power button.

### 3.3 Categories and every service (catalog + category membership)

Source: `SERVICE_CATEGORIES` and `SERVICE_PRESETS` in
`src/zapret_zen/services/service_catalog.py`, catalog data in
`core-rs/data/service_catalog_netzapret.json` (schema 1, imported from
RixyPow/netzapret 1.11.3). Catalog goals are described below from the catalog notes; the
catalog note text itself is Russian-only metadata in the JSON, while display names/preset
descriptions have RU/EN pairs where present.

#### 3.3.1 Gaming (`gaming`) — 29 category members (27 catalog entries + D&D and League presets)

| Service (id) | Purpose / notes |
| --- | --- |
| Aion 2 и NCSoft Purple (`aion-2`) | Aion 2, Purple launcher, NCSoft sites (`plaync.com`, `nc.com`). |
| Albion Online (`albion-online`) | Login, server status, launcher, BattlEye; UDP 5055 game traffic; VPN noted for some routes. |
| ARC Raiders (`arc-raiders`) | Login, matchmaking, game site, Epic Online Services voice; some routes restricted, VPN noted for voice. |
| Arknights и Yostar (`arknights`) | Arknights global, Yostar, Hypergryph endpoints. |
| Battle.net и Blizzard (`battle-net`) | Battle.net launcher, Blizzard games, content delivery. |
| D&D (`dnd`) | Preset for D&D Beyond, Roll20, Foundry VTT and tools (category member; not in catalog JSON). |
| Dead by Daylight (`dead-by-daylight`) | Behaviour Interactive servers; anti-cheat handled separately by Easy Anti-Cheat. |
| EA и Origin (`ea-origin`) | EA, Origin, Apex Legends endpoints. |
| Easy Anti-Cheat (`easy-anti-cheat`) | Anti-cheat endpoints for Apex/Fortnite/DBD etc.; notes warn anti-cheats dislike desync/VPN. |
| Epic Games и Fortnite (`epic-games`) | Epic store/launcher/downloads; Fortnite/Unreal endpoints. |
| GOG (`gog`) | GOG services/domains. |
| Goose Goose Duck (`goose-goose-duck`) | Gaggle/Fun services. |
| HoYoverse (`hoyoverse`) | Genshin/Honkai, HoYoverse/HoYoLab. |
| itch.io (`itch-io`) | itch.io store/CDN/status. |
| LOL (`league-of-legends`) | Preset for League client and Riot game servers (category member; not in catalog JSON). |
| Minecraft (`minecraft`) | Minecraft/Mojang/Minecraft Services; note about offline-only launch when Mojang is unavailable. |
| MTG Arena (`mtg-arena`) | MTG Arena and Wizards of the Coast. |
| Nexon и Blue Archive (`nexon`) | Nexon/Blue Archive domains. |
| Nintendo (`nintendo`) | Nintendo services. |
| Photon (`photon`) | Photon name server and game servers (R.E.P.O. etc.). |
| PlayStation Network (`playstation-network`) | PSN/Sony services. |
| Riot Games и Valorant (`riot-games`) | Riot client/auth/shop/chat, Riot Direct, Valorant. |
| Roblox (`roblox`) | Roblox platform, CDN, UDP game traffic; note about thumbnails/pin fallback and error 279. |
| Rockstar (`rockstar`) | Rockstar Games/RSG. |
| Steam (`steam`) | Steam store/community/download content. |
| Ubisoft (`ubisoft`) | Ubisoft Connect/Uplay. |
| Valheim (`valheim`) | Valheim services. |
| Wardogs (`wardogs`) | Wardogs game domains; strategy caveats noted. |
| Xbox Live (`xbox-live`) | Xbox/Xbox Live services. |

#### 3.3.2 Social & Messaging (`socials`) — 13 services

| Service (id) | Purpose / notes |
| --- | --- |
| Bluesky (`bluesky`) | bsky.app/social CDN; note about dead nodes. |
| Discord (`discord`) | Chat, voice servers (UDP Cloudflare/Google), media/CDN; route modes noted. |
| Facebook (`facebook`) | Feed/login/media/CDN. |
| Instagram (`instagram`) | Feed/photos/Reels/CDN. |
| LinkedIn (`linkedin`) | LinkedIn/Licdn. |
| Pinterest (`pinterest`) | Pinterest domains; note that it is not in zapret lists, desync not applied. |
| Reddit (`reddit`) | Reddit, redd.it, static/API. |
| Signal (`signal`) | Signal/WhisperSystems. |
| Telegram (`telegram-desktop`) | Telegram desktop client (subnets noted because client uses direct IPs). |
| TikTok (`tiktok`) | TikTok feed/video/auth/CDN. |
| Viber (`viber`) | Viber/Viber domains. |
| WhatsApp (`whatsapp`) | WhatsApp/WhatsApp.net/wa.me. |
| Twitter / X (`x-twitter`) | X timeline/media/API/t.co. |

#### 3.3.3 Media & Streaming (`media`) — 11 services

| Service (id) | Purpose / notes |
| --- | --- |
| Crunchyroll (`crunchyroll`) | Crunchyroll/VRV. |
| DonationAlerts (`donationalerts`) | DonationAlerts/dalink. |
| Kick (`kick`) | Kick.com and live-video servers (shared with Twitch). |
| Netflix (`netflix`) | Netflix interface and streaming/CDN; stream separated from UI. |
| SeriesGraph (`seriesgraph`) | SeriesGraph; note default pass recipe because preset recipe broke page loading. |
| SoundCloud (`soundcloud`) | SoundCloud/CDN/status. |
| Spotify (`spotify`) | Spotify web player/auth/playlists and delivery CDN. |
| TMDB (`tmdb`) | TMDB metadata/posters and CDN. |
| Twitch (`twitch`) | Twitch site/playlists/video/CDN; note #2000 handling. |
| Vimeo (`vimeo`) | Vimeo/CDN. |
| YouTube (`youtube`) | YouTube page/search/comments and googlevideo playback. |

#### 3.3.4 AI (`ai`) — 8 catalog services + generic `ai` preset

| Service (id) | Purpose / notes |
| --- | --- |
| ChatGPT (`chatgpt`) | ChatGPT/OpenAI/static assets. |
| Claude (`claude`) | Claude/Anthropic; note about artifacts/previews. |
| DeepSeek (`deepseek`) | DeepSeek. |
| Gemini и Antigravity (`gemini`) | Gemini, Google AI/Gemini Code Assist/Antigravity. |
| Grok (`grok`) | Grok/x.ai. |
| Hugging Face (`huggingface`) | Model hub and library downloads. |
| Mistral (`mistral`) | Mistral. |
| Perplexity (`perplexity`) | Perplexity and upload/CDN endpoints. |
| AI (`ai`) | Generic preset/category entry for neural-network services; selecting it also switches DNS preset to Xbox DNS locally. |

#### 3.3.5 Development (`dev`) — 6 services

| Service (id) | Purpose / notes |
| --- | --- |
| Docker Hub (`docker`) | Docker Hub/registry/CDN. |
| GitHub (`github`) | GitHub website, raw files/assets/Pages. |
| JetBrains (`jetbrains`) | JetBrains sites/AI. |
| npm (`npm`) | npm registry (package install traffic, not only site). |
| PyPI и python.org (`pypi`) | PyPI/PythonHosted/python.org package downloads. |
| Stack Overflow (`stackoverflow`) | Stack Overflow/Stack Exchange. |

#### 3.3.6 Workplace (`workplace`) — 10 services

| Service (id) | Purpose / notes |
| --- | --- |
| Atlassian (`atlassian`) | Atlassian/Jira/Confluence/Trello tenant domains. |
| Fandom (`fandom`) | Fandom/CDN. |
| Figma (`figma`) | Figma files/CDN. |
| Medium (`medium`) | Medium. |
| Miro (`miro`) | Miro/realtimeboard. |
| Notion (`notion`) | Notion/Notionusercontent. |
| Obsidian (`obsidian`) | Obsidian. |
| Slack (`slack`) | Slack messaging/edge/uploads. |
| Википедия (`wikipedia`) | Wikipedia/Wikimedia/Wikidata. |
| Zoom (`zoom`) | Zoom. |

#### 3.3.7 Files & Torrents (`files`) — 5 services

| Service (id) | Purpose / notes |
| --- | --- |
| Интернет-архив (`archive-org`) | Internet Archive. |
| Dropbox (`dropbox`) | Dropbox web and file delivery/CDN. |
| Proton (`proton`) | Proton Mail/Drive domains. |
| Rutor (`rutor`) | Rutor tracker. |
| RuTracker (`rutracker`) | RuTracker tracker. |

#### 3.3.8 Platforms (`platform`) — 9 services

| Service (id) | Purpose / notes |
| --- | --- |
| Amazon (`amazon`) | Amazon/AWS/static assets. |
| Apple (`apple`) | Apple/iCloud/CDN. |
| Капчи (`captcha`) | reCAPTCHA.net/hCaptcha/BotStop fallback; main Google reCAPTCHA follows Google route. |
| Cloudflare (`cloudflare`) | Cloudflare sites/ECH/insights; note cautioned because many sites depend on it. |
| CloudFront (`cloudfront`) | CloudFront CDN. |
| Google (`google`) | Google accounts/services/CDN, separate from YouTube. |
| Microsoft Store (`microsoft-store`) | Microsoft Store/Microsoft domains. |
| Speedtest (`speedtest`) | Speedtest/Ookla/CDN. |
| VirusTotal (`virustotal`) | VirusTotal and Firebase login endpoints; notes about pin/VPN. |

**Dynamic/extra groups:** catalog `general` group is empty in the shipped JSON; the UI creates
`clouds` ("Clouds") and `mods` ("Mods") groups/labels when entries exist, plus a fallback
`general` ("Other") group for unknown catalog groups (`_service_categories`, lines ~9665–9708).
`ALWAYS_APPLY_SERVICE_IDS` contains `cloudflare` and `clouds` (always-applied service ids).

### 3.4 Service configuration options and activation

- Per-service selection is only a membership in `selected_service_ids`; service cards do not
  expose per-service engine arguments directly. The actual domain/IP lists and strategy args
  come from the catalog and from the selected Zapret strategy; service presets map to lists
  through `services/service_rules.py` and backend merge.
- Per-service options are in the **details dialog**: favorite checkbox; routing mode
  (Auto / General Route / Own Route); strategy for Own Route; availability check.
- "Auto" mode delegates to the routing engine; "General" uses the general/global strategy;
  "Own" writes a service-scoped routing rule through the routing API.
- Deactivation is toggling the service off in its category card (or the category toggle),
  then saving; runtime re-merge applies on selected services sync/restart.
- Mods are activated as services (see §4): only installed+enabled mods appear selectable.

---

## 4. Mods (per request §8.3)

### 4.1 Discovery and representation

- The backend supplies a mod catalog index and installed mods in the mods payload
  (`refresh_mods`, lines ~21402–21487): installed entries (with `mod.json` metadata read from
  disk) are merged with catalog index items; catalog-only items are state `"not installed"`.
- Installed mods are also injected into the service catalog as services with id
  `mod:<mod_id>` by `_augment_services_with_mods` / `_sync_mod_services_from_mods`. Their
  category comes from mod metadata (`_mod_category_group`, `_read_mod_metadata_category`),
  defaulting to `workplace`; their domains are read from the mod's lists/metadata
  (`_read_mod_service_domains`). Thus users primarily see mods as extra cards inside the
  Services category grid, not on a dedicated Mods page.
- **Important current-code caveat:** `refresh_mods` builds a full mod-card UI only if
  `self.mods_cards_layout` and `self.mods_scroll` exist (it returns early otherwise, lines
  ~21489–21490). A search of the current sources finds no builder that assigns those
  attributes (nor `mods_summary_chip`/`mods_enabled_chip`), and `_show_mods_catalog_dialog`
  and `_create_mod_dialog` have no call sites in the current UI. The mod-card layout, mod
  catalog dialog, create-mod dialog and related controls are therefore **present in code but
  not reachable from the current main window**; the reachable mod flows are Add Mod import,
  mod services in Services (details dialog), and mod editor via a mod service's "Edit".

### 4.2 Add mod button (`_import_mod_any`, lines ~15906–16008)

The "Add mod" primary button lives in the Services hero (`_build_services_page`, line ~9337)
and calls `_import_mod_any`. It opens an `AppDialog` titled **Add modification** with:

- text: choose source; hub will keep only compatible TXT, PS1 and BAT files;
- four primary buttons in a 2×2 grid: **Folder**, **ZIP archive**, **File(s)**, **GitHub**;
- **Cancel**.

Behaviour per source:

| Button | Action |
| --- | --- |
| Folder | `QFileDialog.getExistingDirectory` (localised "Select modification folder"), then backend task `import_mod_from_paths` with `[path]` and `previous_selected_general`. |
| ZIP archive | `QFileDialog.getOpenFileName` with localised ZIP filter, then `import_mod_from_paths`. |
| File(s) | `QFileDialog.getOpenFileNames` with platform mod file filter, then `import_mod_from_paths`. |
| GitHub | Modal text prompt (`_ask_text_value`, title "GitHub modification", hint/example), then backend task `import_mod_from_github` with `repo_url` and `previous_selected_general`. |
| Cancel | Closes without action. |

Errors are surfaced via `_show_error` with "Failed to import modification/repository"; a
loading action id `__mods_import__` is used.

### 4.3 Mod display, configuration, enable/disable, routing

- **Configuring/editing:** from a mod service's details dialog, **Edit** calls
  `_open_mod_editor` → `_show_mod_editor` (`Modification editor` dialog, lines ~16106–16295).
  It shows name, author, version, description, a files list, and editable text/controls; it
  also has save/close/delete-file or add-file actions (see `_show_mod_editor` source; saving
  writes through backend mod endpoints). A create-mod flow exists (`_create_mod_dialog`), but
  as noted above has no current UI call site.
- **Enable/disable:** from the mod service details dialog, Enable/Disable toggles the
  installed mod (`_toggle_mod_by_id`), updates installed cache, syncs mod services and
  refreshes Services. Enabling/disabling can also occur during install/welcome payloads.
  Disabled mod services are not selectable (clicking a toggle opens details and refreshes
  instead of selecting; `_on_service_card_toggled` guard).
- **Removal/export:** details dialog Delete (`_remove_mod_with_confirmation`, confirmation
  dialog) and Export (`_request_mod_export`, native save dialog / fallback dialog).
- **Routing:** mod services have the same details-dialog route modes (Auto/General/Own,
  strategy combo, availability check) as ordinary services; `_service_mode_for` returns
  `"own"` for `mod:` ids when no explicit mode is stored. Mod domains/rules are merged into
  runtime based on mod metadata/general scripts (`services/mods.py`, `services/merge.py`).
- **Emoji:** `_open_mod_emoji_menu`, `_set_mod_emoji_immediate` and related emoji helpers exist
  for mod cards, but are not reachable while the mod-card layout is not built.

### 4.4 How mods differ from ordinary services

- Ordinary services are catalog/preset definitions mapping ids to domain/IP/service rules
  and strategy sections; mods are user/community packages on disk (folder/ZIP/files/GitHub)
  with metadata (`mod.json`), files/general scripts, enable state and optional emoji.
- Mods can be installed/removed/exported and have an editor; ordinary services are only
  selected, favorited, routed and availability-checked.
- In the service UI both appear as `ServicePreset`/`ServiceToggleCard` entries; mod entries
  are distinguished by `mod:` id prefix and the community-mod line/actions in details.
- Mod enablement affects whether the mod service is selectable; service selection is an
  independent `selected_service_ids` membership.

### 4.5 Explicit confusing/ambiguous mod interactions

1. **"Add mod" is not a catalog browser or add-by-id action** — it immediately asks for an
   import source (folder/ZIP/files/GitHub). The string "mod" suggests a mod list/manager,
   but no mod list page is visible.
2. **Mods are hidden inside Services** — installed mods appear as cards/toggles mixed into
   category grids; users must open a mod service's `⋯` dialog to edit/enable/remove/route it.
   The "Mods" nav/status/badge wording in code is not backed by a visible Mods page.
3. **Code/UI mismatch** — mod-card rendering (`refresh_mods` cards, summary chips, emoji
   menu, catalog dialog, create-mod dialog, welcome dialog trigger) is dead or unreachable
   because `mods_cards_layout` is never constructed; the "Mod catalog" dialog cannot be
   opened from the current UI. This is a concrete maintainability/UX bug to address in the
   future redesign.
4. **Import hints are narrow** — dialog says only compatible TXT/PS1/BAT files are kept;
   users are not told where imported mods will appear or how to enable them, and the GitHub
   option is a raw URL prompt without validation feedback until backend response.
5. **Mod vs service categories** — mods default into "Workplace" (or metadata group), so a
   game mod may appear in an unexpected category unless metadata supplies a category;
   `_mod_category_group` fallback is `workplace`.
6. **Mod routing is discoverable only per-mod inside the service details dialog**, not in the
   Routing & Catalog page; routing rules for `mod:` services are represented as service
   rules rather than visible rows in the routing table.

---

## 5. General Settings (per request §8.4)

Main Settings page is a single scrollable page built by `_build_settings_page` →
`_build_app_settings_page` (lines ~11132–11435). There are no tabs in the main Settings
page (`_settings_tab_labels` returns one "Application" page; tab bar is not created).
Everything is one long scroll with sections and dividers.

### 5.1 Section "General / Основные"

| Control | Details / behaviour |
| --- | --- |
| **Theme** segmented control | Three exclusive buttons: **System** (`system`), **Light** (`light`), **Dark** (`dark`). Equalized to the widest label. Selecting a theme changes settings and applies it immediately (`_apply_theme`), rebuilding/repolishing the UI. `system` resolves via Qt `QStyleHints.colorScheme()` (fallback: GTK_THEME env, then dark) and reacts to `colorSchemeChanged` while System is selected. Legacy `oled` settings migrate to `dark`. |
| **Accent palette** | Row of 10 checkable colour swatch buttons: blue `#3b82f6`, indigo `#7380ff`, violet `#8b5cf6`, pink `#ec4899`, red `#ef4444`, orange `#f97316`, yellow `#eab308`, green `#22c55e`, cyan `#06b6d4`, and **Light Gray `#bfc3c9`** (new default for new installations). Selected swatch has a white border; clicking updates settings immediately and applies accent across the app (buttons, segments, check icons, highlights). No colour-name tooltips are shown. |
| **Language** segmented control | Two exclusive buttons shown as native language names ("Русский" / "English"); selecting changes `language` and retranslates/rebuilds the UI (`_retranslate_ui`, `_refresh_ui_after_locale_theme_change`). |
| **Options** heading | Subheading above option controls. |
| **Autostart group** (new) | A bordered `QFrame[class="autostartGroup"]` titled "Autostart" (localised) containing three **independent** checkboxes: **Launch at system startup** (`autostart_windows`), **Start minimized to system tray** (`start_in_tray`), **Automatically start application components** (`auto_run_components`). All three keep their existing settings keys/behaviour; the group is purely visual consolidation. |
| **Tray notifications** checkbox | `tray_notifications_enabled`; controls system tray toast notifications. |
| **Discord Rich Presence** checkbox | `discord_rpc_enabled`; enables/stops Discord RPC via `context.discord_rpc`. |
| **Connect Telegram** button | Primary/outlined button; calls `_prompt_tg_proxy_connect` and opens the Telegram connection dialog (proxy links, copy buttons, close). |

### 5.2 Section "Updates / Обновления"

Built with `_section("Updates")`:

- Conditional AUR notice banner when installed from AUR (`install_context.managed_by_package_manager`):
  explains in-app updater is disabled and tells which AUR helper to use.
- **Auto-update** checkbox (`auto_update_enabled`); disabled when managed by package manager.
- **Check for updates** checkbox (`check_updates_on_start`).
- **Update branch** segmented control: **Stable** (`release`) / **Beta** (`prerelease`).
- **Backups to keep:** horizontal slider 1–5 (`update_backup_keep_count`), live numeric
  value, and an estimated total size label (`context.update_backups.estimate_total_size`).
- No "check now"/"install" button here; those live in Advanced Settings → Updates & Backups.

### 5.3 Section "Advanced Settings / Расширенные настройки"

- Hint text explaining technical settings (engine, DNS, TG Proxy, catalog, mods, files, logs)
  open in a separate window.
- **Open Advanced Settings** button (`_open_advanced_settings_window`) opens/shows the
  separate `AdvancedSettingsWindow`.

### 5.4 Save behaviour / persistence

- Theme, accent and language changes are applied immediately on control activation and sent
  to settings/backend through `_apply_settings_payload` (theme/language trigger full UI
  refresh and retranslation).
- Checkboxes/sliders in the page are persisted through the settings page save path
  (`_reload_settings_page` / `_save_settings_page`, component settings wiring). The page has
  no explicit bottom Save button; the Advanced Settings window has its own Save button for
  dirty advanced/component controls. There is no profile manager UI mounted in the current
  main Settings builder (profile handlers/props exist in code).

---

## 6. Advanced Settings (per request §8.5)

Opened as a separate frameless, resizable window (`AdvancedSettingsWindow` in
`ui/advanced_settings.py`; built lazily by `_build_advanced_settings_window`, lines
~11865–11960). It has:

- custom title bar, sidebar `QListWidget` of page labels, a `QStackedWidget` of pages,
  an edge/corner resize grip helper, a **Save** button shown when the window is dirty
  (dirty tracking wires text edits, checkboxes, combos, sliders, spin boxes, checkable
  buttons), close button and Esc both hide the window; geometry is saved to
  `advanced_window_geometry`; theme/accent/stylesheet are applied via `apply_appearance`.
- Page list labels (`_advanced_settings_labels`):
  **Zapret**, **DNS**, **TG Proxy**, **Routing & Catalog**, **System**,
  **Updates & Backups**, **Diagnostics**, **Files & Hosts**, **Logs**.
- Page change callback `_on_advanced_settings_page_changed` refreshes components for
  Zapret/DNS/TG Proxy, reloads routing snapshots for Routing & Catalog, enables logs live
  updates for Logs and requests file/log refreshes.

### 6.1 Zapret page

`_build_components_group_page("zapret")` → `ComponentsPage` (scrollable card list) populated
by `refresh_components` (lines ~20527–20887).

- **Component card header:** display name "Zapret", status badge/heading
  (`_add_component_card_heading`), description ("classic DPI-based bypass method"), author
  "Flowseal", status, version.
- **Zapret Configuration** (`general` strategy): `ClickSelectComboBox` of general
  configurations (`_sorted_general_options`), loading placeholder if empty, favourite star
  button next to the combo (persisted `favorite_zapret_generals`), inline status label for
  selection updates.
- **Settings (`_build_zapret_card_settings`, lines ~11659–11735):**
  - **IPSet mode** segmented: `loaded` / `none` / `any`.
  - **Gaming mode** segmented: disabled / tcp + udp / tcp only / udp only.
  - **Exclude UDP ports** line edit (default `51820`).
  - **Block QUIC (UDP 443)** checkbox (`zapret_block_quic`, controls firewall QUIC block).
  - **Youtube WS** combo: Disabled / WS Fake / WS Disorder / WS Disorder 2 + long tooltip/hint
    explaining upstream default and video buffering trade-off.
- **Bottom actions:** Enable/Disable component button; error label if component state has
  `last_error`. (Component status/start/stop are also driven by the master power toggle.)

### 6.2 DNS page

Same component card container (`ComponentsPage`, key `"dns"`); card contents built in
`refresh_components` lines ~20789–20866:

- Header/description: "DNS Manager", "Configure DNS servers and pick a provider for stable
  access to websites.", author peshk0v, status/version.
- **DNS Server** label + `ClickSelectComboBox` of DNS presets (label shows `Name — DoH URL`
  when available, data = preset id; default first preset if none selected; shows/enables
  custom state).
- **Custom server** checkbox (`dns_custom_server`): disables the preset combo and reveals
  the DoH field.
- **DNS-over-HTTPS address** label + line edit (`dns_custom_doh`, placeholder
  `https://…/dns-query`).
- **Enable/Disable component** button + error label when present.
- Component toggling/selection writes settings and backend; DNS presets loaded from cache or
  `core_bridge.dns_presets_json`.

### 6.3 TG Proxy page

`ComponentsPage` key `"proxy"`; card built in `refresh_components` +
`_build_tg_card_settings` (lines ~11692–11835):

- Header/description: "TG Proxy", local Telegram Proxy description, author Flowseal,
  status/version.
- **Download Telegram Desktop** rich-text link (opens external URL via link handler).
- **Connect to Telegram** button → `_prompt_tg_proxy_connect` (proxy links dialog).
- **Host** line edit (`tg_proxy_host`), **Port** line edit (`tg_proxy_port`), **Secret**
  line edit (`tg_proxy_secret`).
- **Media mode** segmented: Default (`default`) / Media fix (`media_fix`) / No DC override
  (`empty`); selecting Media fix sets DC→IP to `4:149.154.167.220`, No DC override clears it,
  Default sets `2:149.154.167.220\n4:149.154.167.220`.
- **DC -> IP** multi-line `QTextEdit` (`tg_proxy_dc_ip`, 72px high).
- **Cloudflare fallback** checkbox (`tg_proxy_cfproxy_enabled`).
- **Try Cloudflare first** checkbox (`tg_proxy_cfproxy_priority`).
- **CF domain** line edit (`tg_proxy_cfproxy_domain`).
- **Fake TLS domain** line edit (`tg_proxy_fake_tls_domain`).
- **Buffer, KB** line edit (`tg_proxy_buf_kb`).
- **Pool size** line edit (`tg_proxy_pool_size`).
- Two Beta tuning buttons side-by-side: **Pick bridge fast [Beta]** (`fast`) and
  **Pick best settings [Beta]** (`full`) → `_start_tg_proxy_tuning_from_settings`.
- **Enable/Disable component** button + error label.
- All widgets are wired to component settings save (`_wire_component_settings_widgets`).

### 6.4 Routing & Catalog page

Built by `_build_routing_settings_page` (lines ~4326–4534), scrollable, two sections:

- **Routing section:**
  - Title "Routing"; hint text (each row sends its domains to a selected strategy; engine
    checks top-down; narrow domain lists should be above broad ones).
  - **General strategy:** combo of available strategies (`_routing_strategy_options` /
    general options cache); selection calls routing API `set_global` (fallback updates
    `selected_zapret_general`).
- **Checks & optimization section:**
  - Checkboxes: **Check on startup** (`schedule.run_on_startup`),
    **Periodic checks** (`schedule.periodic_enabled`).
  - **Check interval, minutes:** spin box range 5–1440, suffix " min"
    (`schedule.interval_minutes`).
  - **Periodic optimization** (`periodic_optimization_enabled`).
  - **Automatically apply safe improvements** (`auto_apply`).
  - Action buttons: **Check now** (`_routing_manual_check`), **Optimize now**
    (`_routing_manual_optimize`), **Roll back to last stable** (`_routing_rollback`).
  - Status label (`_routing_controls_status`) and availability label
    (`_routing_availability_label`, updated from routing API state).
- **Routing rules table** (`_RoutingTable`):
  - 3 columns: **Rule**, **Domains (comma separated)**, **Strategy**.
  - Rule column shows enabled checkbox/id; domains editable comma-separated; strategy cell is
    an editable combo of strategies (with "(direct)"/"(VPN)" labels and "(missing) id" fallback).
  - Rows support drag/drop reordering (`rows_dropped`), item edits (`_on_routing_item_changed`),
    debounced save (400 ms timer), and manual add/remove via buttons **Add rule**,
    **Remove**.
  - **Export** and **Import** buttons open file dialogs; import shows a preview dialog
    (`_show_import_preview` → routing/catalog diff: +added / ~changed / -removed and warnings);
    export writes JSON via file dialog, with status feedback.
  - Bottom status label and note: routing changes apply immediately; a running Zapret engine
    may restart briefly.
- **Catalog controls:** despite the page label "Routing & Catalog", the current page builder
  contains no visible catalog-import controls; preview/import API helpers exist in code
  (`preview_routing_import_from_file`, `preview_catalog_import_from_file`) but are not
  exposed as widgets on this page.

### 6.5 System page

`_build_advanced_system_page` (lines ~12099–12190):

- Title "System".
- Buttons (each updates status label, catches errors):
  - **Rebuild merged** → `_rebuild_runtime` ("Rebuild started").
  - **Refresh all** → `_refresh_all_from_advanced` (refresh all + components/routing/logs/files).
  - **Reset window size** → `_reset_window_size` ("Window size reset").
  - **Configure again** (special `RestartOnboardingButton`) → hides Advanced Settings and
    restarts onboarding from settings.
  - **Exit** → hides window and exits application.
- Status label; credits line: "This application is a fork version of Zapret-Hub by goshkow."
  (localised pair).

### 6.6 Updates & Backups page

`_build_advanced_updates_page` (lines ~12090–12098): title "Updates & Backups" and four tool
buttons: **Check updates** (`_check_updates_popup`), **Install from file** (`_update_from_file`),
**Rollback to backup** (`_show_rollback_backup_dialog`), **Update Manager**
(`_show_update_manager`).

**Rollback to backup dialog** (`_show_rollback_backup_dialog`, line ~16320): `AppDialog`
"Rollback to backup" with backup combo/list and Start/Cancel; Start calls
`_start_manual_rollback(backup_id)`. **Update prompt/manager** dialogs show release notes,
changelog, version info, update channel notes, install/cancel actions and hotfix/update
warnings (lines ~16630–17380).

### 6.7 Diagnostics page

`_build_advanced_diagnostics_page` (lines ~12081–12089): title "Diagnostics" and four
buttons: **Find best configuration** (`_run_general_tests_popup`), **Smart auto-select**
(`_run_smart_autoselect_popup`), **Find best settings** (`_run_settings_diagnostics_popup`),
**Run diagnostics** (`_run_diagnostics_popup`). Progress/results appear in dedicated
`AppDialog`s with progress bars/charts (SmartAutoselectChart), lists of tested
configurations/targets, working/failed notes, and auto-apply result.

### 6.8 Files & Hosts page

`_build_files_settings_page` returns `_build_files_page` (lines ~10744–11130). It is a
3-screen stack (`QStackedWidget`) with a card-based chooser and advanced editor:

- **Chooser screen** (8 cards in 2-column grid):
  - **Domains** (`domains`) — add services to the general bypass list.
  - **Exclude domains** (`exclude_domains`) — domains excluded from rules.
  - **IP lists** (`all_ips`) — manual IPs/subnets added to main IPSet.
  - **Exclude IPs** (`ips`) — IPs/subnets excluded from IPSet.
  - **General** (`generals`) — edit available Zapret general configurations.
  - **Hosts** (`hosts`) — open local `.service/hosts` from bundled Zapret runtime.
  - **System Hosts** (`system_hosts`) — add mod entries to the platform system hosts file.
  - **Advanced editor** (`advanced`) — full file list + text editor.
  - Bottom danger button: **Reset all changes** (`_reset_all_file_overrides`).
- **Tags screen** (for list modes): back button, title/subtitle, tag input/filter grid of
  selectable entries (domain/IP tags from catalog), search, **Open file editor** button;
  selection changes save through the backend.
- **Advanced editor screen:** back button, **Files list** (QListWidget + loading state),
  **Editor** pane: selected path label, **Rename selected file** button
  (`_rename_current_file` via QInputDialog), search inside file, read-only/edit text area,
  **Save file** button. For system hosts mode, extra **Apply to system hosts** and
  **Revert system hosts** buttons appear conditionally; platform paths/rules differ per OS.
  File changes are overrides stored by backend/services; reset action clears overrides.

### 6.9 Logs page

`src/zapret_zen/ui/pages/logs.py`:

- Toolbar: **Source:** combo with options All / App / Zapret / TG WS Proxy (localised labels,
  internal keys `all`, `app`, `zapret`, `tg-ws-proxy`); **Export logs** button
  (`_export_logs_json`).
- Log text view (read-only `QTextEdit`) with loading stack ("Loading logs..."), scroll fade
  and smooth scrolling helpers; live updates are enabled when the Logs advanced page is
  active (`_set_logs_live_enabled`), disabled on leaving; payload applies joined lines; search
  in logs? (no dedicated log search control in this page; text selection/scroll only).
- Logs page can also be hosted inside the main window? `_build_logs_page` is used only by
  `_build_logs_settings_page` (Advanced Settings) in current builder; the main nav has no Logs
  item.

### 6.10 Dialogs and secondary windows reachable from Advanced Settings

- AppDialog styling is themed via `context.settings` and the window appearance; close/min
  buttons use themed icons.
- Update dialogs: update check results, update manager, update prompt (hotfix/normal),
  preparing/installing overlays, rollback picker, success/error toasts.
- Diagnostics dialogs: best configuration, smart auto-select, settings diagnostics,
  test results, working configuration found, routing/catalog import preview.
- Files dialogs: native folder/file/save dialogs; rename file text input; reset confirmation.
- Routing dialogs: import/export file pickers, import preview, error/status messages.
- TG tuning writes status/result dialog and progress (`_run_tg_proxy_tuning_popup`).
- Settings/edit prompts use `_ask_text_value`, `_ask_yes_no`, `_show_info/warning/error`.

### 6.11 Dependencies between settings

- Theme ↔ accent: both are applied together via `_apply_theme`; changing accent or theme
  re-styles all windows, dialogs, cards and charts; checkmark icon changes based on accent
  contrast.
- Language change rebuilds/retranslates pages and advanced settings labels; some service
  catalog notes are Russian-only metadata (see §8).
- DNS custom checkbox disables the DNS preset combo and toggles DoH field visibility.
- TG media mode preset rewrites the DC→IP text; all TG fields are sent together on
  component settings save.
- Routing general strategy also updates `selected_zapret_general`; checks/interval controls
  save through routing controls; rules save via debounced timer/API and may restart Zapret.
- Component Enable/Disable and Routing/System actions can restart/merge runtime; Advanced
  Save button is present only when dirty; closing without saving hides the window and doesn't
  discard dirty controls until the next save? (dirty tracking remains; Save handler persists).
- Advanced Settings is lazy-built; opening refreshes components/routing depending on current
  page; closing saves geometry.

---

## 7. Navigation and interactions (per request §8.6)

### 7.1 Window and page transitions

- Main page switching: sidebar buttons → `_switch_page(index)` → `pages.setCurrentIndex` with
  animated overlay; page refresh hooks per index (dashboard refresh, services refresh/fit,
  settings components sync). Onboarding replaces the content surface as an overlay; closing
  onboarding restores main pages.
- Service card expansion animates the toggles container height; save button floats over the
  Services page and appears only with unsaved staged selection.
- Files page transitions animate opacity between chooser/tags/editor screens; back buttons
  return to home; tag/editor search panels animate open.
- Advanced Settings window has its own sidebar navigation; page switches call refresh
  callbacks; Esc/close hides instead of destroying; window geometry persists.

### 7.2 Dialogs and menus

- **AppDialog**: reusable themed modal/non-modal dialog with custom title bar, min/close,
  body layout; used by Telegram connect, status/error/info, confirmation, text prompts,
  update dialogs, mod editor/add-mod chooser, rollback, diagnostics/test results, service
  details, routing import preview, mod welcome.
- **Native dialogs**: `QFileDialog` for folders/ZIP/files/update files/log export? (logs
  export uses save dialog in `_export_logs_json`), `QInputDialog` for rename file.
- **System tray menu** (`_setup_tray`, `_rebuild_tray_menu`): actions **Open**, **Components**
  (toggles master runtime), separator, **Exit**; left/double click restores window
  (`_on_tray_activated`); tooltip "Zapret-Zen"; icon colour follows accent/active state and
  system dark/light preference; tray theme watcher refreshes every 4s and on system scheme
  change. Tray notifications can be disabled in General Settings.
- **Tools menu** (`_build_tools_menu`, lines ~8558+): QMenu with actions Find best
  configuration, Smart auto-select, Find best settings, Run diagnostics, Check updates,
  Update Manager (and likely further entries); no call site was found in the current main
  window for showing this menu — diagnostics entry points are exposed in Advanced Settings
  instead. Treat this as a code-level menu that is not wired into the visible UI.
- **Error/info pattern:** `_show_error` routes through `_show_info` (AppDialog with OK);
  `_friendly_ui_error_text` translates common JSON parse failures; warnings use same info
  dialog; toasts via tray icon.
- **Onboarding / setup wizard:** full-content overlay with stages:
  1. **Intro** — app icon, "Welcome" title, description, **Run initial setup**, **Skip**
     (secondary hidden initially; back button appears depending on stage), back cancels quick
     onboarding.
  2. **Services** — title "Choose services", description, reusable services panel with search
     and category cards, minimum 1 category required; progress counter/action button
     ("Continue") reflects selection count; back button available.
  3. **Running** — title "Selecting configuration", description, progress label + rounded
     progress bar, optional `SmartAutoselectChart`; status updates while smart autoselect /
     setup runs.
  4. **Result** — result card/title/description, found/best label, primary/secondary action
     buttons; success/failure handling; marks onboarding seen (`.services_onboarding_seen_v2`).
  Re-entered from Advanced Settings → System → **Configure again** (`_restart_onboarding_from_settings`).
  First-run state primes missing TG secret/ipset/game defaults (`_prime_first_run_state`).
- **Context-dependent actions:**
  - Service category header toggles whole category; individual toggle toggles service;
    `⋯` opens details; mod service toggle without enabled mod redirects to details.
  - Favorite chip on dashboard opens service details.
  - Advanced component card Enable/Disable toggles component; general strategy favorite star
    toggles favorite strategy.
  - Routing table selection enables Remove; table edits save automatically; import preview
    has apply/cancel actions (via API callbacks).
  - Files mode cards open corresponding screen; back returns to chooser; system hosts apply
    and revert buttons show conditionally in advanced editor.
- **Keyboard/window interactions:** drag title bar to move window; edge resize handles;
  Escape hides Advanced Settings; app quit shortcut (`QShortcut` Quit); close-to-tray
  behaviour depends on settings; onboarding back button; text dialogs accept Enter/Esc as
  QDialog defaults.

---

## 8. UX problems and observations (per request §8.7 — problems only, no solutions applied)

### 8.1 Services catalog density and discoverability

1. **Too many categories and services for one grid.** Eight category cards each with an
   expandable list of up to ~29 services (89 catalog services + 21 presets/mod services)
   make the Services page very long. Expanding a category inside a small card turns the
   card into a scrollable mini-list, so users scroll inside a card inside a page scroll.
2. **No search/filter on the main Services page.** Search exists only in the onboarding
   services panel; returning users looking for a specific service must remember its category
   and expand cards. This makes less-popular services hard to discover.
3. **Category as both selection control and expandable container.** Clicking the header
   selects/deselects all members; clicking the expand button is a separate small target.
   The selected check means "any member selected", so a partially selected category appears
   fully selected; users can accidentally toggle all services in a category and not realize
   the exact state.
4. **Service rows carry minimal information.** Toggle rows show icon + title only; purpose,
   domains, availability and routing mode are hidden in a dialog behind the tiny `⋯` button
   (`22×22`). "Details" icon is an unlabeled ellipsis, which is easy to miss.
5. **Mixed catalog metadata quality/language.** Many catalog notes are only Russian in the
   JSON and become the service description; English users see Russian notes for many
   services, and notes include strategy-specific caveats that may be irrelevant to the
   selected configuration. Some services have no note at all.
6. **Selection side effects are invisible.** Selecting Fortnite silently changes IPSet/game
   modes; selecting the generic AI service silently changes DNS preset to Xbox DNS. No UI
   message explains these automatic preference changes.

### 8.2 Mods — unclear and partially unreachable management

1. **"Add mod" opens an import chooser, not a mod catalog.** The label suggests adding from a
   list; users get Folder/ZIP/File(s)/GitHub choices and no preview of what will be installed
   or where it will appear.
2. **No visible Mods page.** Installed mods are merged into Services and appear as toggles
   inside categories (often "Workplace"/"Other"); users cannot see a dedicated list of
   installed/disabled/catalog mods. The code contains a complete mod-cards layout and
   dialogs, but `mods_cards_layout` is never constructed, so `refresh_mods` returns early;
   `_show_mods_catalog_dialog` and `_create_mod_dialog` are not wired to any visible control.
   This is confusing both as UX and as an apparent dead feature.
3. **Mod actions are scattered.** Edit/Enable/Export/Delete live in the service details
   dialog; import via hero button; welcome dialog; catalog dialog unreachable. A user cannot
   tell the difference between selecting a mod service and enabling the mod itself.
4. **Mod routing is not in the Routing page.** Users must open each mod service's details
   dialog to set Auto/General/Own route; the Routing & Catalog table shows only regular
   rules (mod service rules may not be visible as rows).
5. **Unclear import restrictions.** The import dialog only says compatible TXT/PS1/BAT files
   are kept; unsupported formats, archive layout, GitHub repository expectations, and
   conflicts/dependencies are not explained before the operation.

### 8.3 Excessive navigation depth and repetitive controls

1. **Technical settings are two levels deep.** Settings → Open Advanced Settings → choose a
   page (Zapret/DNS/TG Proxy/Routing/System/Updates/Diagnostics/Files/Logs) → scroll/card;
   related concepts are split between General Settings (auto-update, branch, backups) and
   Advanced Settings → Updates & Backups (check/install/rollback/manager), between General
   Settings (Connect Telegram) and Advanced Settings → TG Proxy (all proxy fields/tuning).
2. **Service routing is hidden behind per-service dialogs**, while global routing has a
   separate Advanced Settings page; there is no single place showing service selections,
   service-specific rules, and mod routing together.
3. **Repeated "save" semantics.** Theme/accent/language save immediately; services stage a
   floating Save button only in deferred mode; component settings save via timers/widget
   wiring; routing edits debounce-save; Advanced Settings has a dirty-state Save button;
   closing Advanced Settings hides it without a discard prompt. Users cannot predict when
   changes persist.
4. **Bonus/duplicate entry points.** Diagnostics actions exist both in Advanced Settings →
   Diagnostics and in an unwired tools menu; service details availability check overlaps
   with diagnostics; "Refresh all"/"Rebuild merged"/"Configure again" are buried under
   System; "Configure again" launches the full onboarding flow rather than a settings reset.

### 8.4 Unclear button purposes and labels

1. **"⋯" details icon** has only a tooltip ("Details"); keyboard/screen-reader discoverability
   is weak.
2. **"Add mod"** (import source) and **"Add modification"** dialog title vs "Mod catalog"
   dialog (unreachable) imply different models; "Mod" is used for both installed packages
   and catalog entries.
3. **"Auto" / "General Route" / "Own Route"** have no explanation of precedence or what
   happens when a strategy is missing; the strategy combo is visible even for Auto/General.
4. **"Block QUIC (UDP 443)"** does not state it toggles a system firewall rule/QUIC block;
   "IPSet mode" values `loaded/none/any` are unexplained technical terms.
5. **Routing labels** "Rule" column is an enabled checkbox/id; domain format is only in the
   header "Domains (comma separated)"; "(missing) id" fallback appears after strategy
   deletion; export/import preview wording is dense.
6. **Files modes:** "General" and "Hosts" are ambiguous (general configuration files vs
   bundled `.service/hosts` vs "System Hosts"); "Reset all changes" has no scope indicator;
   "Save file" vs auto-save in tag screens is inconsistent; system hosts apply/revert are
   hidden until the advanced editor/system-hosts mode is entered.
7. **Advanced Settings "Save"** saves settings page/routing but not all actions (many buttons
   act immediately); the relationship between Save, auto-save fields, and the persistent
   status labels is unclear.

### 8.5 Overloaded pages and technical vocabulary

1. **Files & Hosts page** mixes three conceptual tools (tag-based list editing, file editor,
   system hosts management) behind a card chooser; the advanced editor has many controls
   (file list, rename, search, save, apply/revert hosts) and no explanation of overrides or
   merge precedence.
2. **Zapret/TG Proxy cards** expose many low-level fields (IPSet mode, gaming mode, UDP
   exclude ports, YouTube WS modes, DC→IP, CF domain, fake TLS domain, buffer, pool size)
   with only some hints/tooltips; "Pool size", "DC -> IP", "CF domain", "Fake TLS domain"
   are jargon for typical users; the tuning buttons are marked Beta.
3. **Routing page** combines strategy selection, schedule/check/optimize controls, a mutable
   table with drag-drop, import/export and status/availability in one long scroll.
4. **General Settings** places appearance, language, autostart, notifications, Discord RPC,
   Telegram connect, updates/backups and the Advanced Settings link in one long scroll; the
   "Advanced Settings" section is only a single button with a long explanation paragraph.
5. **No in-app search/help** across settings; many labels are only explained by tooltips on
   some controls (YouTube WS has a long tooltip; others do not).

### 8.6 Features difficult to discover

- Favorite services exist but are discovered only inside the service details dialog; the
  dashboard favorites panel is hidden when empty and gives no hint how to add favorites.
- The "System Hosts" mode in Files & Hosts is one of eight cards with no prominence; its
  apply/revert buttons are hidden until that mode.
- Logs are only in Advanced Settings (no main-nav Logs entry); live logs toggle implicitly
  when the Logs advanced page is active.
- Profile machinery exists in code (`_create_profile`, `_switch_profile`, profile card
  classes) but no visible profile controls are mounted; users cannot create/switch profiles
  from the current interface even though profile-related status/props are present.
- Tools menu/diagnostics also exist in code but are not wired to a visible menu; users find
  diagnostics only through the Advanced Settings Diagnostics page.
- Unwired mod catalog/create/mod-card UI hides capabilities that code suggests exist.
- Onboarding search/category selection is separate from the main Services selection UI; the
  "Configure again" flow is buried in Advanced Settings → System.

### 8.7 Ordinary vs advanced settings boundary

- **Ordinary settings** (General Settings) mix appearance, startup, notifications, updates
  and the Telegram connect shortcut. **Advanced Settings** contains everything technical,
  including engine/DNS/proxy configuration, routing, diagnostics, files/hosts and logs.
- Several concepts straddle the boundary: update settings are split across General
  (auto-update/check/branch/backups) and Advanced → Updates & Backups (check/install/rollback/
  manager); Telegram proxy connection link is in General but all proxy settings/tuning are in
  Advanced → TG Proxy; service selection is in Services but service routing is in Advanced
  → Routing & Catalog and per-service details.
- Because Advanced Settings is a separate window with its own Save button, users may not know
  whether a setting belongs to the main Settings page, a component card in Advanced Settings,
  or a service details dialog.

### 8.8 Additional consistency/accessibility observations

- Mixed localisation: most UI strings go through `_t`/`_tr.t`, but service catalog notes are
  Russian-only metadata (see above); file-mode labels including "General" and "Hosts" now
  go through the existing localization mechanism; brand names ("Zapret-Zen", "by peshk0v")
  are intentionally untranslated.
- Theme: System/Light/Dark is now consistent across main window, dialogs, Advanced Settings,
  logs and cards; OLED was removed. The accent palette uses unlabeled colour swatches; Light
  Gray is low-contrast as a primary fill, so the stylesheet switches foreground text/check
  icon for light accents. There are no per-window theme overrides, but several widgets use
  paint-time colours rather than the stylesheet, so future theme additions must update those
  drawing paths as well.
- Many icon-only controls (`⋯`, back arrows, window buttons, favourite star, GitHub button)
  rely on tooltips or icon shape; there is no documented keyboard navigation for the sidebar
  or cards; QDialog defaults (Esc/Enter) apply.
- The main window is frameless with custom drag/resize; users on unusual Linux desktops may
  find resize hit areas narrower than native window borders.
- Dead/unwired code paths (tools menu, profile UI, mod cards/catalog dialogs, legacy status
  badges) can mislead reviewers and create maintenance risk; they should be classified as
  intentional legacy or removed/wired during the future redesign.

---

## 9. Source reference map

| Area | Primary source |
| --- | --- |
| Main window, title bar, sidebar, pages, dialogs, onboarding | `src/zapret_zen/ui/main_window.py` |
| Theme CSS, theme registry, accent palette, stylesheets | `src/zapret_zen/ui/theme.py` |
| Advanced Settings window shell/sidebar/save/dirty | `src/zapret_zen/ui/advanced_settings.py` |
| Service card base / category cards | `src/zapret_zen/ui/service_card_base.py`, `main_window.py` (`ServiceCategoryCard`, `ServiceToggleCard`, `ServicePresetCard`) |
| Logs page | `src/zapret_zen/ui/pages/logs.py` |
| Component page scroll container | `src/zapret_zen/ui/pages/components.py` |
| Service categories/presets | `src/zapret_zen/services/service_catalog.py` |
| Extended service catalog | `core-rs/data/service_catalog_netzapret.json` |
| Settings model/migrations/defaults | `src/zapret_zen/domain/models.py`, `src/zapret_zen/services/settings.py`, `core-rs/crates/zen-core/src/settings.rs` |
| Localization dictionary and loader | `src/zapret_zen/translations/ru.json`, `src/zapret_zen/services/translation.py` |
| App startup/icon/hydration | `src/zapret_zen/app.py`, `src/zapret_zen/bootstrap.py`, `scripts/sync_app_icon.py` |
| Packaging/desktop entry | `packaging/linux/zapret-zen.desktop`, `scripts/package_linux.py`, `packaging/aur/` |

*End of audit — description of the current implementation, not a redesign proposal.*
