# Zapret Zen Website Audit & Consolidation Plan

Date: 2026-12-26

This audit covers the GitHub repository `peshk0v/Zapret-Zen` and the live Neocities site
`https://zapret-zen.neocities.org/` before any consolidation or redesign work.

## 1. Audit method and limitations

- GitHub was inspected from the local checkout (`main`, commit `80b816a`) and the remote
  branch list (`main`, `beta`).
- The Neocities management API was called with the supplied API key, but the API
  responded with `invalid_auth` ("invalid credentials - please check your username and
  password (or your api key)"). No live modification was attempted.
- Because the API rejected the key, the Neocities site was audited read-only through its
  public HTTP interface: all HTML pages, CSS, JavaScript, fonts, and screenshots were
  fetched and archived in a temporary directory for comparison.
- The GitHub secret `NEOCITIES_API_KEY` was not inspected or printed. No credential was
  written into the repository or into this report.

> Note: the manual deployment workflow will still authenticate with
> `${{ secrets.NEOCITIES_API_KEY }}`. The key value must be checked/re-set by the
> repository owner if the API continues to reject it during a manual deploy.

## 2. GitHub repository website inventory

Tracked web-related files on `main`:

| Path | Size / dimensions | Role |
| --- | --- | --- |
| `docs/index.html` | 1,264 B | Minimal HTTP refresh + JS redirect to `https://zapret-zen.neocities.org/` (GitHub Pages entry) |
| `assets/screenshot_dashboard_light.png` | 860 × 520 | README screenshot |
| `assets/screenshot_services_light.png` | 860 × 520 | README screenshot |
| `assets/screenshot_mods_light.png` | 860 × 520 | README screenshot |

Commit `56ad2d2` ("docs: move site redirect from website/base branch to docs/") records
that the old `website/base` branch only contained the redirect page. That branch is no
longer present locally or on `origin`.

There is **no complete website source** (HTML pages, CSS, JavaScript, fonts, site
screenshots) in the GitHub repository or in its current branches/tags.

## 3. Neocities live site inventory

Publicly reachable files discovered by crawling the site:

### Pages

| File | Size (HTML) | Notes |
| --- | --- | --- |
| `index.html` | 25,706 B | Home, hero, dashboard/services shots, feature list, download CTA |
| `downloads.html` | 19,717 B | Download page, installer, portable builds, mirror modal |
| `interface.html` | 16,634 B | Interface gallery page |
| `about.html` | 23,875 B | About page, capabilities, credits, license, docs links |

Observed behaviour: requesting `/downloads.html`, `/interface.html`, `/about.html`
returns HTTP 301 to the extensionless Neocities URL (`/downloads`, `/interface`,
`/about`). Internal links still use the `.html` filenames; stored source files should
therefore keep their `.html` names when deploying.

### Assets

| File | Size | Notes |
| --- | --- | --- |
| `assets/site.css` | 52,340 B | Complete design system, light/dark CSS variables, gallery, lightbox, responsive rules |
| `assets/js/theme-init.js` | 553 B | Early theme application before paint |
| `assets/js/core.js` | 6,944 B | Theme UI, mobile menu, sticky header, reveal animations |
| `assets/js/release.js` | 7,132 B | GitHub latest-release fetch with static fallback (2.9) |
| `assets/js/downloads.js` | 22,720 B | Download mirror probing, countdown, modal |
| `assets/js/gallery.js` | 11,963 B | Gallery tabs, shot theme switch, accessible lightbox |
| `assets/ds_icon.png` | 189,909 B | Site logo / app icon |
| `assets/logo.svg` | 499 B | Favicon SVG |
| `assets/font/Unbounded-Regular.ttf` | 364,892 B | Font weight 400 |
| `assets/font/Unbounded-Medium.ttf` | 368,608 B | Font weight 500 |
| `assets/font/Unbounded-SemiBold.ttf` | 370,168 B | Font weight 600 |
| `assets/font/Unbounded-Bold.ttf` | 371,320 B | Font weight 700 |
| `assets/screenshots/dashboard-light.png` | 202,681 B, 1045 × 636 | Home panel, light |
| `assets/screenshots/dashboard-dark.png` | 179,346 B, 1045 × 636 | Home panel, dark |
| `assets/screenshots/services-light.png` | 236,463 B, 1045 × 636 | Services, light |
| `assets/screenshots/services-dark.png` | 204,802 B, 1045 × 636 | Services, dark |
| `assets/screenshots/mods-light.png` | 262,287 B, 1045 × 636 | Mods, light |
| `assets/screenshots/mods-dark.png` | 237,800 B, 1045 × 636 | Mods, dark |

All CSS `url(...)` references resolve to the four font files above. All internally
referenced HTML/assets exist.

## 4. Comparison: GitHub vs Neocities

| Area | GitHub | Neocities | Conclusion |
| --- | --- | --- | --- |
| Site HTML pages | Absent | Present (4 pages) | Preserve Neocities version |
| CSS / JS / fonts / site images | Absent | Present | Preserve Neocities version |
| GitHub Pages redirect | `docs/index.html` present (Dec 3, 2026) | N/A | Keep; already matches required architecture |
| README screenshots | `assets/screenshot_*_light.png` (860 × 520) | Different site screenshots under `assets/screenshots/` (1045 × 636) | Different purpose; keep both, do not overwrite README assets |
| Download mechanism | Links in README to releases | `downloads.js` mirror probe + `release.js` GitHub API + static fallback | Preserve as-is |
| Gallery | None | 3 section tabs + light/dark shot switch + lightbox | Preserve identity; expand |
| Theme system | None | Light/dark CSS variables + early init + two-state switch | Preserve design; extend to Auto/Light/Dark |

### Newer / additional changes

- **Neocities** contains all independently edited website content: pages, design system,
  scripts, fonts, and current site screenshots. These changes exist only on Neocities
  and must be preserved.
- **GitHub** contains the newer redirect decision (`docs/index.html`, commit `56ad2d2`,
  Dec 3, 2026) and README-specific screenshots.

### Conflicts detected

1. **Two unrelated screenshot sets with similar names** (`assets/screenshot_*_light.png`
   in GitHub vs `assets/screenshots/*-light.png` on Neocities). They differ in
   resolution and naming. No content overwrite is needed: keep README assets in place
   and copy Neocities screenshots under `docs/website/assets/screenshots/`.
2. **API key rejected** when auditing via the Neocities API. This does not block the
   read-only audit (public HTTP crawl was used), but live deploy validation could not be
   performed in this environment.
3. **Old gallery "mods" category**: the live gallery exposes a `mods` section using
   `mods-light.png` / `mods-dark.png`. The current application no longer has a separate
   4th top-level page; mods are handled from the Services page/catalog dialog. The
   existing screenshots are preserved for now; new screenshots will be captured from the
   current application for the new sections. If a current Mods dialog capture is
   available it can replace them later without removing the category.

No other file-level conflicts were found because the two sides do not share any website
source file paths.

## 5. Existing gallery limitations

Implementation: `docs/website/assets/js/gallery.js` + gallery markup in
`interface.html` + CSS in `site.css`.

Working already:
- Accessible tabs (`role="tablist"`, arrow/Home/End keyboard navigation).
- Light/dark screenshot toggle tied to the site theme.
- Lightbox: click to open, previous/next, Escape close, backdrop close, focus trap,
  background `inert`, focus restore, hash deep-link (`#dashboard` etc.).
- Prevent layout stretch with fixed screenshot aspect ratio and `object-fit: contain`.

Limitations / required improvements:
- Only three hardcoded sections (`dashboard`, `services`, `mods`); no main settings,
  advanced settings, routing, DNS, diagnostics or other current areas.
- No responsive thumbnail grid/overview; layout is a fixed left tab rail + single stage.
  It is appropriate but should remain usable on mobile and get a compact section grid.
- Hardcoded section array in JS and hardcoded tab buttons in HTML must stay in sync.
- Existing screenshot set was captured before current settings/routing features were
  present; new screenshots must come from the current application, not fabricated.
- Gallery lightbox navigation currently wraps; keep this behaviour.
- Mobile polish: controls must remain reachable, touch-friendly and readable.

## 6. Existing theme implementation and required improvements

Current implementation:
- CSS variables in `:root` (light) and `:root[data-theme="dark"]` (dark). Good contrast
  and component coverage already exist; the dark theme is intentionally designed, not
  inverted.
- `theme-init.js` reads `localStorage['zz-theme']` and applies `data-theme` +
  `color-scheme` before first paint (prevents flicker).
- `core.js` handles a two-state switch (`role="switch"`), stores only `light`/`dark`,
  follows `prefers-color-scheme` changes only while no manual value is stored.
- `meta[name="theme-color"]` is updated; `zz:themechange` event updates themed screenshots.

Gaps against requirements:
- No persisted **Automatic** state: once the user toggles manually there is no way to
  return to automatic browser preference through the UI.
- Switcher has only two states and a binary switch; requirement is three explicit states
  (Automatic / Light / Dark), keyboard accessible, clearly indicating the active mode.
- `prefers-color-scheme` change while `Auto` is active must keep working; manual Light
  and Dark must override it.
- `localStorage` must be accessed safely in all paths (keep try/catch).
- Need ensure all controls and components (header, buttons, cards, gallery, lightbox,
  forms, footer, hover/active/focus) are reviewed with CSS variables in both themes.
- Keep SVG icons (no emoji), minimal transitions, no new dependencies, and preserve
  existing typography/design language.

## 7. Consolidation strategy

1. Copy the complete Neocities source tree into `docs/website/`
   (`index.html`, `downloads.html`, `interface.html`, `about.html`, `assets/**`).
   Keep paths identical so all relative links and JS asset URLs continue to work.
2. Keep `docs/index.html` as the minimal GitHub Pages redirect; never deploy it to
   Neocities.
3. Preserve all existing Neocities text, links, download handling, release metadata and
   README screenshot assets in the repository root.
4. Add the expanded gallery using real screenshots captured from the current Zapret-Zen
   application for new areas (main settings, advanced settings, routing, DNS,
   diagnostics, etc.), keeping existing screenshots and visual identity.
5. Upgrade `theme-init.js`, `core.js`, the header switcher markup on all pages and CSS
   to support Auto / Light / Dark with persistence and `prefers-color-scheme` reactivity.
6. Add a manual `workflow_dispatch` GitHub Actions workflow that deploys only
   `docs/website/` to Neocities using the existing `NEOCITIES_API_KEY` secret, handles
   additions/modifications/deletions safely, validates results, and never logs the key.
7. Verify all links/assets/themes/gallery locally before any deployment. Do not publish
   to live Neocities without owner confirmation.

## 8. Screenshots captured from the current application

Existing on Neocities (preserved): dashboard, services, mods — light and dark.

Additional captures from the current application (1045 × 636, light/dark, copied to
`docs/website/assets/screenshots/`):
- `settings-light.png` / `settings-dark.png` — main settings page.
- `advanced-light.png` / `advanced-dark.png` — Advanced Settings window (Zapret page).
- `routing-light.png` / `routing-dark.png` — routing configuration page.
- `dns-light.png` / `dns-dark.png` — DNS settings page.
- `diagnostics-light.png` / `diagnostics-dark.png` — diagnostics page.

All captures were produced from the current repository application UI (Qt offscreen
render with a temporary profile), not from mock-ups. The existing dashboard/services/mods
screenshots were kept to preserve existing content and visual identity.

## 9. Deployment note

The manual GitHub Actions workflow and `deploy_neocities.py` were validated against a
local mock of the Neocities API (additions, hash-based skip, modifications, deletion,
protected `.well-known/` preservation, verification and auth failures). A live deployment
to the real Neocities account was **not** run from this environment because the supplied
API key was rejected by the Neocities API and the repository secret cannot be read from
the local checkout.
