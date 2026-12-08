# ByteMoot Design System (V5)

## 1. Visual Philosophy & Brand Identity

ByteMoot is an infrastructure-focused Chinese geek discussion and escrow-backed resource trading community.
The visual language pairs **monochrome high-precision hierarchy** with **low-glare eye-care paper/slate surfaces**, keeping information density legible across desktop (`1240px`) and `320px` mobile screens without third-party font licensing, external image CDNs, or JavaScript framework bloat.

- **Brand Mark**: Geometric rounded node-frame monogram (`apps/web/templates/web/partials/brand_mark.html`, pure `stroke="currentColor"` SVG, zero external assets).
- **Accent Discipline**: One crisp semantic accent blue (`#2563eb` light / `#52a8ff` dark) reserved for links, active focus rings, and current progress steps; primary actions remain monochrome black-on-white / white-on-black for maximum contrast.
- **No Unlicensed Fonts**: Uses deterministic system sans + monospace stacks (`--font-sans`, `--font-mono`).

---

## 2. Color Tokens (3-State: Light / System Auto / Dark)

Source of truth: `apps/web/static/web/site.css` (`:root`, `@media (prefers-color-scheme: dark)`, and `html[data-theme="dark"]`). All foreground/background pairs maintain >= 4.5:1 WCAG AA contrast.

| Token | Light | Dark | Role |
|---|---|---|---|
| `--color-bg` | `#f4f5f7` | `#0f1117` | Page canvas |
| `--color-surface` | `#ffffff` | `#161922` | Cards, panels, topbar, footer |
| `--color-surface-subtle` | `#f8f9fb` | `#1b202b` | Inset containers, permission gates, code shell |
| `--color-surface-hover` | `#f1f3f6` | `#212735` | Row hover & active pill fill |
| `--color-border` | `#e5e7eb` | `#262c38` | Hairline 1px borders |
| `--color-border-strong` | `#d1d5db` | `#374151` | Card controls & dialog borders |
| `--color-text` | `#171717` | `#e6edf3` | Headings & high-contrast titles |
| `--color-body` | `#374151` | `#c9d1d9` | Prose & long-form body copy |
| `--color-muted` | `#525866` | `#8b949e` | Timestamps, secondary metadata |
| `--color-primary` | `#171717` | `#f3f4f6` | Primary monochrome CTA background |
| `--color-on-primary` | `#ffffff` | `#0f1117` | Primary monochrome CTA foreground |
| `--btn-secondary-bg` | `#ffffff` | `#222836` | Elevated secondary button surface |
| `--btn-secondary-bd` | `#d1d5db` | `#3a4356` | Secondary button crisp border |
| `--color-accent` | `#2563eb` | `#52a8ff` | Links, active focus rings, step highlight |
| `--color-danger` | `#dc2626` | `#f87171` | Destructive actions & violation alerts |
| `--color-success` | `#047857` | `#34d399` | Completion, verified states |

---

## 3. Typography, Radii, Layout & Motion Scales

### Type Scale
- `22px` (`1.375rem`, weight `650`, line-height `1.3`): Page & topic article titles (`h1`)
- `16px` (`1rem`, weight `600`): Section headings (`h2`, card titles, trade prices)
- `15px` (`0.9375rem`, weight `600`): Feed topic titles & panel headers
- `14.5px` (weight `400`, line-height `1.65`): Global body & Markdown prose
- `14px`: Form inputs, textareas, modal copy
- `13px` / `13.5px`: Buttons, compact prose, tables, account links
- `12px` / `12.5px`: Breadcrumbs, metadata, footer links, inline action pills
- `11px`: Badges, tags, code header metadata, counters

### Border Radius Scale
- `--radius-xs`: `4px` (badges, floor chips, inline code, file-selector)
- `--radius-sm`: `6px` (buttons, inputs, avatars, search box, sub-cards)
- `--radius-md`: `8px` (main panels, sidebar panels, code shells, trade cards)
- `--radius-lg`: `12px` (native `<dialog>` modals)
- `999px` (pill): reply count pills, status pills, IP footer badge, progress tracks

### Container & Grid Geometry
- **Global Max Width**: `--container-max: 1240px` across `.site-header-inner`, `.page-shell`, `.page-shell.layout-three-col` (`136px minmax(0,1fr) 288px`), `.page-shell.layout-with-sidebar` (`minmax(0,1fr) 312px`), `.site-footer-grid`, and `.site-footer-bottom`.
- **Auth & Narrow Shells**: `.layout-narrow` (`36rem`), `.layout-auth` (`430px`) with topbar hidden and single-row legal footer.

### Motion Tokens
- `--dur-fast`: `140ms`
- `--dur-base`: `200ms`
- `--ease-out`: `cubic-bezier(0.16, 1, 0.3, 1)`
- Modal entrance: `@keyframes bm-dialog-in` (`200ms` `--ease-out`); strictly honored `@media (prefers-reduced-motion: reduce)`.

---

## 4. Standardized Component Contracts

1. **Icons (`apps/web/static/web/icons.svg`)**:
   - 100% unified Lucide SVG sprite via `{% icon "name" size %}`; zero system emojis or raw text arrows (`🍗`, `🎁`, `🎉`, `↗`, `‹`, `›`) in product chrome.
2. **Buttons**:
   - Primitives: Primary (`button`, `.btn-link`), Secondary (`.btn-secondary`, elevated dark surface `--btn-secondary-bg`), Danger (`.btn-danger`), Sizes (`.btn-sm` `28px` / default `36px` / `.btn-full`).
   - `button:disabled` uses `cursor: not-allowed` (`wait` reserved for `.is-loading:disabled`).
   - Guest discussion CTA (`.reply-guest-cta`) uses a single primary action with `?next=` preservation rather than redundant split auth buttons.
3. **Tags & Badges**:
   - Unified `11px` padding `1px 7px` (`border-radius: var(--radius-xs)`).
   - Single readonly style (`.badge-readonly`) used consistently across topic feeds and topic detail headers.
4. **Code Blocks & Folding**:
   - CSP-safe DOM tokenization (`enhance.js`) without `innerHTML`; `#` comment highlighting scoped strictly to shell/config languages (`BASH`, `SH`, `PYTHON`, `YAML`, `TOML`, `NGINX`, `INI`, etc.).
   - Over-14-line fold uses clean linear gradient mask (`--code-fade-bg`) without blurry `backdrop-filter`.
5. **Dialogs & Confirmations**:
   - All native modals (`.bm-dialog` / `.announcement-dialog`) share backdrop dimming, `bm-dialog-in` entrance, Escape/outside-click dismissal, and keyboard focus hygiene.
6. **Transactional Emails (`apps/notifications/templates/emails/`)**:
   - Dual multipart HTML + plain-text layouts styled with monochrome card clarity matching light/dark email clients.
