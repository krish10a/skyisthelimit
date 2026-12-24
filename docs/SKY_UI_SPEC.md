# Sky is the Limit UI, Animation & Hotkey Spec (`SKY_UI_SPEC.md`)

> Extracted read-only from the local Sky is the Limit **v0.9.3** installation at `C:\Users\ASUS\AppData\Local\Programs\skyisthelimit\resources\app.asar`.
> Files inspected: `app/tokens.css`, `app/ui.css`, `app/bar.css`, `app/bar.html`, `app/bar-bounds.js`, `app/controls/review.css`, `app/controls/review.html`, `app/controls/review.js`, `app/label.css`, `app/menu.css`, `app/wave.js`, `app/hotkey.js`, `app/shortcuts.js`, `app/commands.js`, `app/windows-apps.js`, `app/main.js`.

---

## 1. Floating Pill / Command Bar Geometry

### Window Behavior (`app/main.js`, `app/bar-bounds.js`)
- Frameless, transparent, non-resizable, `hasShadow: false`, `alwaysOnTop: true`, `skipTaskbar: true`.
- Anchored to **top-center** of the active display's `workArea`:
  - `center = area.x + area.width / 2`
  - `top = area.y + 7`
  - Expanding near a screen edge shifts the window into bounds; collapsing restores the original anchor.
- Clamp bounds (`BarBounds.place`):
  - Width: `min 180 px`, `max min(area.width, 480 px)`
  - Height: `min 42 px`, `max area.height - 24 px`

### State Dimensions (`app/bar.js`, `app/bar.css`, `app/controls/review.css`)

| State | Width | Height | Notes |
| --- | --- | --- | --- |
| **Idle (collapsed)** | `240 px` | `42 px` | Default rest pill (`compact`) |
| **Idle (expanded: hover / typing / settings)** | `320 px` | `42 px` | Reveals `#gear` button (`0 → 30 px`) |
| **Listening (no speech yet)** | `190 px` | `42 px` | `#wave` flexes to fill remaining space |
| **Listening (with transcript)** | `clamp(220, textWidth + 180, 400)` | `42 px` | `#wave` narrows to `56 × 26 px` |
| **Paused (`Carry on`)** | `clamp(220, textWidth + 88 + carryWidth, 400)` | `42 px` | Shows `Carry on` primary button |
| **Working / Done** | `clamp(220, textWidth + 118, 400)` | `42 px` | Shows `20 × 20 px` status ring |
| **Sheet / Reply / Settings Drawer** | `352 px` | dynamic (`max room - 42 px`) | `.head` height `46 px`, `.reply` `max-height: 262 px` |
| **Review Confirmation Card (`Allow once / Cancel`)** | `352 px` | dynamic | Header `42 px`, `#picture` preview `104 px`, `#details` `max-height: 160 px` |

### Inner Command Row (`#command`)
- `display: flex; align-items: center; gap: 9px; height: 42px; padding: 0 6px 0 7px;`
- App icon (`img`): `28 × 28 px` (draggable handle)
- Wave canvas (`#wave`): `104 × 26 px` (idle listening) / `56 × 26 px` (heard)
- Recording dot (`#rec`): `9 × 9 px`, circle, `margin: 0 2px`
- Round action buttons (`.rnd` — mic/send/stop/gear): `30 × 30 px` circle, icon `16 px`
- Status circle (`.st`): `20 × 20 px` circle (`1.5 px` ring)
- Sheet / Settings padding: `4px 16px 16px` (`#settings` bottom padding `8px`)
- Two-button footer (`.two`): `gap: 9px`, equal flex, `min-height: 36px`, `padding: 7px 12px`

### Corner Radii (`app/tokens.css` — `.win` Windows Override vs Default)

| Token | Windows (`.win`) | macOS Default |
| --- | --- | --- |
| `--radius-window` | `8 px` | `24 px` |
| `--radius-sheet` | `12 px` | `22 px` |
| `--radius-card` | `8 px` | `20 px` |
| `--radius-tile` | `8 px` | `14 px` |
| `--radius-control` | `6 px` | `10 px` |
| `--radius-small` | `4 px` | `6 px` |
| `--radius-pill` | `8 px` | `999 px` |

### Spacing & Typography Scale
- Spacing: `4 / 8 / 12 / 16 / 20 / 24 / 40 px` (`--space-1..8`).
- Font sizes: display `36`, title `26`, heading `17`, lead `16`, body `15`, label `14`, caption `13`, system `12 px`.
- Surface border: `1 px` inset stroke (`box-shadow: inset 0 0 0 1px var(--color-line)`). Solid fallback under `prefers-reduced-transparency` / `prefers-contrast: more`.

### Overlay Labels & Pointer (`app/label.css`)
- Target ring (`.box` / `#ring`): `3 px` accent border + `2 px` primary outer ring + glow.
- Review preview ring: `40 × 40 px` centered at target coordinate.
- Number badge (`.number`): `27 × 27 px` rounded control, `tabular-nums`, weight `700`.
- Pointer (`.pointer`): `34 × 34 px`, rotated `-38deg`, origin `50% 20%`.

---

## 2. UI States, Animations & Easing Curves

### Core Timing Tokens (`app/tokens.css`)
- **Easing:** `--ease-out: cubic-bezier(0.2, 0.8, 0.2, 1)`
- **Durations:**
  - `--motion-quick`: `200 ms`
  - `--motion-move`: `400 ms`
  - `--motion-arrive`: `700 ms`
  - `--motion-climb`: `1400 ms`

### Transitions & Keyframes
- **Pill width resize:** `width 400ms cubic-bezier(0.2, 0.8, 0.2, 1)`. Window grows immediately before animating larger; shrinking waits `430 ms` so edges never clip mid-animation.
- **Gear icon reveal (`.wide #gear`):** `margin`, `opacity`, `width` over `200ms cubic-bezier(0.2, 0.8, 0.2, 1)`.
- **Button hover / press:** `background 200ms`, `transform 200ms cubic-bezier(0.2, 0.8, 0.2, 1)`; `:active` scales to `0.97`.
- **Working spinner (`.st.go`):** conic-gradient ring rotated `0.9s linear infinite`.
- **Overlay mark arrive (`.mark`):** `500ms cubic-bezier(0.2, 0.8, 0.2, 1)` from `opacity: 0; transform: scale(0.96)`.
- **Pointer move / tap:** `200ms cubic-bezier(0.2, 0.8, 0.2, 1)` (`.slow` = `700ms`); tap scales down to `0.78`.
- **Reduced motion:** All keyframes and transitions disabled under `@media (prefers-reduced-motion: reduce)`.
- **Live waveform (`app/wave.js`):** Dual layered ridge waveform (6-octave 1D noise) modulated by live mic amplitude (accent translucent pass at `1.7×` pace, primary pass at `1.0×` pace).

---

## 3. Global Hotkeys (`app/hotkey.js`, `app/main.js`)

- **Toggle Command Bar fallback order:**
  1. `Control+Space`
  2. `Alt+Space`
  3. `Control+Alt+Space`
  *(Rejects bare `Shift+<key>` and `Super` combos on Windows.)*
- **Abort / Stop (`Escape`):** Registered dynamically as a global shortcut **only while `busy || voice`**. Immediately unregistered when idle or right before injecting a synthetic Escape keypress so normal app Escape behavior is never hijacked.

---

## 4. Local-Router Command Patterns Worth Porting (`app/commands.js`, `app/shortcuts.js`, `app/windows-apps.js`)

- **Polite prefix stripping:** `"hey skyisthelimit/winskydive"`, `"please"`, `"can/could you"`, trailing `", please"`.
- **Single-intent app launch:** `/^open (?:up )?(?:(?:my|the) )?([a-z ]+?)(?: (app|folder))?$/`
- **Alias normalization:** `"vs code"` / `"visual studio code"` → `"vscode"`, `"google chrome"` → `"chrome"`, `"microsoft edge"` → `"edge"`, `"file explorer"` → `"files"`, `"system settings"` → `"settings"`.
- **Known Windows UWP/MSIX AppIDs observed:**
  - `WhatsApp`: `5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App` (verified live on this PC)
  - `Teams`: `MSTeams_8wekyb3d8bbwe!MSTeams`
- **Navigation / shortcut patterns (for M2/M3):** `scroll up/down`, `go to tab [1-9]`, `next/previous/last tab`, `a little more` (15s follow-up context after local scroll only).
- **WinSkydive Advantage:** Sky is the Limit hardcodes only 6 Windows apps (`edge`, `word`, `excel`, `vscode`, `whatsapp`, `teams`). WinSkydive dynamically indexes **all** installed Win32 + UWP/MSIX apps via `Get-StartApps` (cached in `%LOCALAPPDATA%\WinSkydive\apps_cache.json`) and adds real DOM-level Chrome/Edge automation via our MV3 extension (`:18790`).

---

## 5. Milestone 2 WPF Customization Strategy

- Preserve Sky is the Limit's exact **layout geometry** (`240×42` collapsed, `320×42` expanded, `352px` sheet/review card, `.win` corner radii, top-center anchor logic, `430ms` shrink delay) and **easing curves** (`CubicEase` / `SplineDoubleKeyFrame(0.2, 0.8, 0.2, 1)` matching `200ms` / `400ms` / `700ms`).
- Customize **colors, glass tint, borders, and fonts solely through `win-driver/Themes/Theme.xaml`** (`Graphite / Electric Cyan` palette + `Segoe UI Variable Display` / `Cascadia Code` fonts) — zero hardcoded hex colors inside WPF views.
