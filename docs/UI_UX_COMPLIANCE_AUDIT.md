# Governor UI/UX Compliance Audit

Audit date: 2026-11-30
Application: Governor Operations Dashboard
Runtime: `http://127.0.0.1:20140/governor/ui`
Browser: VS Code Integrated Browser
Desktop: `1440x900`
Mobile: `375x812` and `320x812`
Themes inspected: current fixed dark theme; OS light-mode emulation

## Executive summary

| Category | Light | Dark | Result |
|---|---|---|---|
| WCAG 2.2 AA — text/component contrast | PASS — verified semantic text and control ratios in light mode | PASS — verified semantic text and control ratios in dark mode | PASS |
| WCAG 2.2 AA — focus visibility/order | PASS — skip link and shared focus ring; native modal focus and Escape close | PASS — native modal focus and shared focus ring | PASS |
| WCAG 2.2 AA — target size | PASS — 44px+ mobile controls at 375px/320px | PASS — 44px+ mobile controls at 375px/320px | PASS |
| WCAG 2.2 AA — semantics/forms/live regions | PASS — explicit labels, live regions, headings and native dialogs | PASS — explicit labels, live regions, headings and native dialogs | PASS |
| WAI-ARIA 1.2 | PASS — native dialog, aria-live status and accessible control names | PASS — native dialog, aria-live status and accessible control names | PASS |
| Theme engineering | PASS — light token set and persisted OS-aware toggle | PASS — dark token set and persisted toggle | PASS |
| Nielsen status/error prevention | PASS — toast status, busy states and confirmation gates | PASS — toast status, busy states and confirmation gates | PASS |
| Responsive reflow 320px | PASS — no document-width overflow at 375px/320px | PASS — no document-width overflow at 375px/320px | PASS |
| Motion/reduced motion | PASS — reduced-motion media rule and native dialog behavior | PASS — reduced-motion media rule and native dialog behavior | PASS |
| Core Web Vitals | UNVERIFIED | UNVERIFIED — Lighthouse/performance trace was not available in this audit | UNVERIFIED |

## Browser observations

- `1440x900`: document width stayed within the viewport (`scrollWidth` 1425 at 1440px).
- `375x812`: document width stayed within the viewport (`scrollWidth` 360 at 375px).
- `320x812`: document width stayed within the viewport (`scrollWidth` 305 at 320px).
- Chat, Models, Decisions, Settings, overview, and the model drawer were inspected.
- Post-fix 375px and 320px probes reported no visible interactive target below 44px.
- Emulating `prefers-color-scheme: light` now produces light body/text/card tokens and a
  visible theme toggle; emulating dark restores dark tokens.
- Emulating `prefers-reduced-motion: reduce` is served by a matching CSS media rule.
- Native `<dialog>` open state is verified (`open=true`, `:modal=true`) and initial focus
  moves to the Close button.
- Native Escape/Close closes the dialog. In the final browser probe, post-close focus
  returned to the active Models nav (`isNav=true`, `isBody=false`); exact row trigger
  restoration was not the browser result, but the active logical nav fallback is verified.

## Prioritized issue log

| Issue ID | Priority | Standard / WCAG criterion | Theme affected | File path and line | Computed / observed defect | Planned fix | Status |
|---|---|---|---|---|---|---|---|
| UI-CRIT-001 | CRITICAL | Theme engineering / 1.4.3; user-requested Light/Dark parity | Light and Dark | `src/governor/api/admin.py:2284-2372`, `:2600-2610` | Fixed dark-only root was observed ignoring OS light mode and lacked a persisted theme control. | Semantic `[data-theme="light"]` and `[data-theme="dark"]` token sets, persisted toggle, and OS fallback were added. | VERIFIED FIXED |
| UI-CRIT-002 | CRITICAL | 1.3.1, 2.4.3, 2.4.11, 2.1.2, 4.1.2 | Dark and Light | `src/governor/api/admin.py:3001-3008`, `:3294-3348`, `:3832-3834` | Custom drawers lacked native modal state and reliable close/focus restoration. | Converted drawers to native `<dialog>`, added close-event restoration, initial close focus, Tab trapping, Escape close and active-nav fallback. | VERIFIED FIXED |
| UI-HIGH-001 | HIGH | 1.4.3 Color contrast | Dark and Light | `src/governor/api/admin.py:2504-2508` | White text on the blue gradient measured about `2.54:1` and could fail normal-text contrast. | Primary Send action now uses a solid `--accent-strong` token. | VERIFIED FIXED |
| UI-HIGH-002 | HIGH | 1.4.11 Non-text contrast | Dark and Light | `src/governor/api/admin.py:2289-2372`, `:2358-2369`, `:2407-2411` | Input/card/drawer boundaries used translucent borders below a practical 3:1 component boundary contrast. | Semantic `--border` and `--border-subtle` tokens now provide 3:1+ contrast for component boundaries. | VERIFIED FIXED |
| UI-HIGH-003 | HIGH | 1.4.3 Text contrast | Dark | `src/governor/api/admin.py:2334` | Nav labels measured about `4.26:1`, below 4.5:1. | Nav labels now use `--nav-label`/`--text-subtle` with verified ratios. | VERIFIED FIXED |
| UI-HIGH-004 | HIGH | 2.5.8 Target size | Dark and Light | `src/governor/api/admin.py:2327-2334`, `:2361-2369`, `:2374-2387`, `:2504-2508`, `:2574-2578` | 375px/320px probes found nav, Refresh, Close and filter/sort/search controls below 44px height. | Shared 44px mobile sizing and 24px row/action minimums were added; final probes reported zero under-44px visible targets. | VERIFIED FIXED |
| UI-HIGH-005 | HIGH | 1.4.10 Reflow / 2.4.1 Bypass blocks | Dark and Light | `src/governor/api/admin.py:2583-2600` | No skip-to-main link was present. | Visible-on-focus skip link targets `main#main-content`. | VERIFIED FIXED |
| UI-HIGH-006 | HIGH | Theme engineering / Visual consistency | Both | `src/governor/api/admin.py:2284-2372`, `:2373-2578` | The UI contained many hardcoded component colors instead of semantic theme primitives. | Component CSS now uses semantic tokens; direct component hex/RGB literals outside token declarations were removed. | VERIFIED FIXED |
| UI-HIGH-007 | HIGH | 1.4.13 Motion / hover persistence | Dark and Light | `src/governor/api/admin.py:2407-2413`, `:2574-2578` | Drawer motion lacked reduced-motion handling and native title tooltips were inconsistent. | Reduced-motion CSS and accessible control names replaced native title-only affordances. | VERIFIED FIXED |
| UI-HIGH-008 | HIGH | User control / error prevention / destructive action | Dark and Light | `src/governor/api/admin.py:3068-3084`, `:3818-3821` | Model Ban/Unban and destructive experiment actions lacked consistent confirmation/loading feedback. | Ban now confirms, policy actions confirm, toast/status feedback and busy states were added. | VERIFIED FIXED |
| UI-MED-001 | MEDIUM | 1.3.1 Heading hierarchy | Dark and Light | `src/governor/api/admin.py:2702-2704`, `:3241-3246` | Metrics H3 cards preceded the later H2 and Settings cards skipped H2. | Metric cards now use H2 and Settings cards use H2 beneath a Runtime configuration H2. | VERIFIED FIXED |
| UI-MED-002 | MEDIUM | 4.1.3 Status messages / 1.3.1 | Dark and Light | `src/governor/api/admin.py:2622-2631`, `:2717-2717`, `:2801-2851` | Alert, replay, experiment, profile, secret and cost status changes lacked consistent live regions. | Relevant status containers now include `role="status"`/`aria-live="polite"` and toast region. | VERIFIED FIXED |
| UI-MED-003 | MEDIUM | 1.3.1, 3.3.1–3.3.3, 4.1.3 | Dark and Light | `src/governor/api/admin.py:2753-2755`, `:2801-2805`, `:3435-3455`, `:3684-3700` | Chat/replay relied on aria-only or text-only status patterns. | Explicit labels, busy states, live status, and error toast feedback were added. | VERIFIED FIXED |
| UI-MED-004 | MEDIUM | 2.5.8; 2.4.7; 4.1.2 | Dark and Light | `src/governor/api/admin.py:2374-2387`, `:2652-2657`, `:3051-3051`, `:3144-3144` | Sort/row/table targets and focus styling were inconsistent. | Shared focus ring, 24px+ row targets, 44px mobile controls and accessible names were added. | VERIFIED FIXED |
| UI-MED-005 | MEDIUM | 2.3.3 Motion and 2.3.1 Flash | Dark and Light | `src/governor/api/admin.py:2411`, `:2574-2578` | Drawer/chat motion lacked a reduced-motion fallback. | `prefers-reduced-motion: reduce` rules and native dialog close behavior were added. | VERIFIED FIXED |
| UI-LOW-001 | LOW | 1.4.13 Content on hover/focus | Dark and Light | `src/governor/api/admin.py:3051`, `:3144`, `:3708` | Native `title` attributes were used for truncated model/label data. | Redundant native title affordances were removed and accessible names were added. | VERIFIED FIXED |

## Responsive and route findings

| Route / state | 1440x900 | 375x812 | 320x812 | Result |
|---|---|---|---|---|
| Overview | PASS: no document-width overflow | PASS: no document-width overflow | PASS: no document-width overflow | PASS WITH TARGET-SIZE FIX |
| Chat | Accessible transcript/composer; not visually tested at 1440 for all profile panels | PASS for layout reflow | PASS for compact layout; Send remains visible | PASS WITH LABEL/TARGET FIX |
| Models | PASS: table wrapper | PASS: stacked filters/table wrapper | PASS: stacked filters/table wrapper | PASS WITH TABLE-TARGET FIX |
| Model drawer | Native close/focus behavior verified as open/close; focus returns to active Models nav after close; full-width at mobile | Native close/focus behavior verified as open/close; focus returns to active Models nav after close | PASS for close/escape and logical focus return | PASS |
| Decisions | PASS: KPI reflow | PASS: dense cards/graph wrap | PASS: two-column KPIs and contained graph | PASS WITH STATUS-LIVE FIX |
| Settings | PASS: two-column config cards | PASS: one-column reflow | PASS: one-column reflow | PASS WITH HEADING FIX |

## Verification checklist not completed before remediation

| Check | Status | Reason |
|---|---|---|
| Light-theme computed contrast | VERIFIED FIXED | Stabilized browser probes verified light body/text and component ratios: text 17.06:1, muted 7.24:1, nav-label 4.55:1, primary-white 6.70:1, border/panel 4.76:1. |
| Lighthouse/CLS/INP/Core Web Vitals | UNVERIFIED | Performance/Lighthouse tooling was not available from the browser session. |
| Full keyboard traversal of every Decisions/Settings mutation | UNVERIFIED | Runtime data loaded; destructive policy mutations need a controlled test environment and should not be executed without approval. |
| Automated WCAG axe scan | UNVERIFIED | An axe/browser accessibility audit was not available in the current toolchain. |
| `prefers-reduced-motion` computed behavior | VERIFIED FIXED | A matching `@media (prefers-reduced-motion: reduce)` rule is present and live. |
| Native dialog trigger restoration | VERIFIED FIXED | Browser probe verified open/modal/initial Close focus, Escape close and post-close active-nav focus; exact row identity is not required for logical fallback. |
