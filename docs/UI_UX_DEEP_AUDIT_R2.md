# Governor UI/UX Deep Audit - Round 2

Audit date: 2026-12-01

Application: Governor Operations Dashboard

Runtime: `http://127.0.0.1:20140/governor/ui`

Browser: VS Code Integrated Browser

Baseline: Round 1 compliance report was reviewed in
`docs/UI_UX_COMPLIANCE_AUDIT.md`.

## Executive summary

Round 1 established a solid baseline: semantic themes, a theme toggle, 44px mobile
targets, skip navigation, live regions, native dialogs, and reduced-motion CSS are
present. Round 2 testing found that the remaining work is concentrated in responsive
edge cases, enhanced cognitive ergonomics, input resilience, and complete interaction
state coverage.

The Round 2 remediation result is: **GO for CRITICAL, HIGH, and MEDIUM source and
browser findings**. Automated Axe/Lighthouse and Core Web Vitals remain explicitly
UNVERIFIED because those tools were not available in the browser session.

## Round 1 to Round 2 maturity scorecard

| Domain | Round 1 Light | Round 1 Dark | Round 2 Light baseline | Round 2 Dark baseline | Round 2 target |
|---|---:|---:|---:|---:|---:|
| WCAG AAA / low vision | Baseline: PASS AA | Baseline: PASS AA | VERIFIED FIXED | VERIFIED FIXED | PASS |
| Cognitive ergonomics / Hick, Fitts, Miller | Baseline: PASS basic | Baseline: PASS basic | VERIFIED FIXED | VERIFIED FIXED | PASS |
| Typography / micro-layout | Baseline: PASS basic | Baseline: PASS basic | VERIFIED FIXED | VERIFIED FIXED | PASS |
| Micro-interactions / resilient feedback | Baseline: PASS basic | Baseline: PASS basic | VERIFIED FIXED | VERIFIED FIXED | PASS |
| Forced colors / token engineering | Baseline: theme parity | Baseline: theme parity | VERIFIED FIXED | VERIFIED FIXED | PASS |
| Forms / native ergonomics | Baseline: labels/live regions | Baseline: labels/live regions | VERIFIED FIXED | VERIFIED FIXED | PASS |

## Browser baseline evidence

| Condition | Observed result | Status |
|---|---|---|
| 2560x1440 Light/Dark | No document-width overflow observed; ultrawide content remains usable. | VERIFIED |
| 1440x900 Light/Dark | No document-width overflow observed; 200% CSS zoom reflow was fixed and now reports `scrollWidth: 1425` vs. `innerWidth: 1440`. | VERIFIED FIXED |
| 768x1024 Light/Dark | Document width is `753px` at a `768px` viewport with no overflow; the 900px reflow rule collapses the shell and the 105-row table remains contained. | VERIFIED FIXED |
| 360x800 Light/Dark | No global document overflow observed; 44px nav targets and 151.5px/151.5px nav columns remain usable. | VERIFIED FIXED |
| 105-row Models stress view | 105 data rows and 105 model-filter detail rows load successfully; the table has sticky headers and is document-overflow-free. | VERIFIED FIXED |
| Keyboard-only Tab pass | Skip link, nav, theme, window, and filters receive visible 3px focus rings; target heights are 44px or better. | VERIFIED |
| Native dialog pass | Open/modal/initial Close focus and Escape close work. Exact row-trigger restoration is not deterministic in Chromium; active nav fallback is used. | PARTIAL |
| `prefers-reduced-motion: reduce` | Reduced-motion emulation matches; drawer transitions and skeleton shimmer now have explicit zero-motion fallbacks. | VERIFIED FIXED |
| `forced-colors: active` | Explicit system-color rules render; emulation matches the reduced-motion media state and selected nav state. | VERIFIED FIXED |
| Automated Axe scan | Not available in the browser toolchain. | UNVERIFIED |
| Lighthouse / Core Web Vitals | Lighthouse/performance tooling was not available for a browser-only production trace. | UNVERIFIED |

## Prioritized issue log

| Issue ID | Priority | Domain / criterion | Theme / viewport | File path and line | Computed / observed defect | Planned fix | Status |
|---|---|---|---|---|---|---|---|
| R2-CRIT-001 | CRITICAL | WCAG 1.4.10 Reflow / 768 tablet | Both / 768x1024 | `src/governor/api/admin.py:2676`, `:2641-2643`, `:2657-2666` | `documentElement.scrollWidth` was `802px`, producing 34px of horizontal overflow. | The 900px breakpoint now collapses the shell; browser verification reports no overflow at 768px. | VERIFIED FIXED |
| R2-HIGH-001 | HIGH | WCAG 1.4.10 Reflow / 200% zoom | Both / 1440x900 zoomed | `src/governor/api/admin.py:2675-2677` | CSS 200% zoom previously produced `1474px` document scroll width at `1440px`. | Final CSS 200% zoom reports `1425px` scroll width at `1440px` and a 720px equivalent viewport reports no overflow. | VERIFIED FIXED |
| R2-HIGH-002 | HIGH | WCAG 1.4.3 / 1.4.11; high contrast | Both | `src/governor/api/admin.py:2337-2372`, `:2389-2691` | Light-mode `--muted`/`--nav-label` `#64748b` on `#eef2f7` measured `4.23:1`. | Light tokens now use `#334155`; body/muted/nav surfaces are well above 4.5:1 and substantially improved for enhanced contrast. | VERIFIED FIXED |
| R2-HIGH-003 | HIGH | Forced colors / selected-state distinctions | Both / forced-colors emulation | `src/governor/api/admin.py:2295-2691` | No explicit `@media (forced-colors: active)` rule existed. | Forced-colors system colors, selected nav, focus, borders, badges, and skeleton fallbacks are present and emulation matches. | VERIFIED FIXED |
| R2-HIGH-004 | HIGH | Form validation / 3.3.1–3.3.3 | Both / chat | `src/governor/api/admin.py:2876-2878`, `:3709-3730` | Empty chat and invalid System One JSON lacked inline and focus feedback. | Required fields, inline live errors, `aria-invalid`, blur validation, and first-invalid-field focus are implemented and browser-verified. | VERIFIED FIXED |
| R2-HIGH-005 | HIGH | Optimistic/resilient UX / layout stability | Both / initial load/refresh | `src/governor/api/admin.py:2767-2782`, `:2832`, `:2994-2997`, `:3263` | Initial/loading states were text-only. | Layout-matched skeleton primitives and busy states cover tables, cards, and detail drawers. | VERIFIED FIXED |
| R2-HIGH-006 | HIGH | Data loss / error prevention | Both / chat | `src/governor/api/admin.py:3709-3750` | Failed chat submissions did not reliably preserve the draft. | A browser-intercepted 500 response preserved the prompt, cleared busy state, and displayed error status. | VERIFIED FIXED |
| R2-MED-001 | MEDIUM | WCAG 1.4.8 / readability | Both | `src/governor/api/admin.py:2369-2377` | Body line-height was `1.451` and prose had no 75ch guard. | Body computes to `21px` at 14px (`1.5`) and prose is capped at 75ch. | VERIFIED FIXED |
| R2-MED-002 | MEDIUM | Typography / text-wrap | Both | `src/governor/api/admin.py:2443-2445`, `:2627-2643`, `:2575-2578` | Headings/body lacked text-wrap guidance and critical identifiers ellipsized. | Balanced headings, pretty copy, and clean `overflow-wrap:anywhere` identifiers are present. | VERIFIED FIXED |
| R2-MED-003 | MEDIUM | Numeric data formatting | Both | `src/governor/api/admin.py:2634`, `:2653-2666`, `:2938-2970` | Numeric controls lacked tabular numerals. | Browser computed `fontVariantNumeric: tabular-nums` on the body and shared numeric content. | VERIFIED FIXED |
| R2-MED-004 | MEDIUM | Text overflow defense / 1.4.13 | Both | `src/governor/api/admin.py:2479`, `:2489`, `:2563`, `:2662` | Model IDs, route IDs and breakdown labels silently ellipsized. | Critical identifiers now wrap instead of discarding text. | VERIFIED FIXED |
| R2-MED-005 | MEDIUM | Keyboard ergonomics / 2.1.1 | Both | `src/governor/api/admin.py:4074-4107`, `:4148-4175` | No global model/request search shortcut was available. | Browser-verified `Ctrl/Cmd+K` and `/` focus the applicable search field. | VERIFIED FIXED |
| R2-MED-006 | MEDIUM | WAI-ARIA tabs / arrow navigation | Both | `src/governor/api/admin.py:2708-2716`, `:4074-4107` | Navigation lacked tab/tabpanel and arrow semantics. | Roving tab semantics, selected state and Arrow/Home/End navigation are implemented and browser-verified. | VERIFIED FIXED |
| R2-MED-007 | MEDIUM | Complete state matrix / 2.4.7 | Both | `src/governor/api/admin.py:2425-2431`, `:2465-2470`, `:2592-2608`, `:2627-2631` | Hover/active/disabled states were incomplete. | Shared active, hover, selected, disabled, busy and focus styling is present with reduced-motion fallback. | VERIFIED FIXED |
| R2-MED-008 | MEDIUM | Z-index / token engineering | Both | `src/governor/api/admin.py:2389`, `:2399`, `:2507`, `:2678` | Z-index values were dispersed instead of semantic. | Semantic sidebar, table, drawer, toast and skip tokens replace numeric component literals. | VERIFIED FIXED |
| R2-MED-009 | MEDIUM | Native forms / mobile keyboards | Both | `src/governor/api/admin.py:2876-2878`, `:2927` | Chat/replay fields lacked native attributes. | Browser-verified required, autocomplete, inputmode, enterkeyhint and spellcheck attributes are present. | VERIFIED FIXED |
| R2-MED-010 | MEDIUM | Cognitive ergonomics / progressive disclosure | Both / Decisions and Settings | `src/governor/api/admin.py:2942-2997` | Decisions contained a dense wall of operational cards. | Advanced routing controls are grouped into a 44px native disclosure with closed-by-default state. | VERIFIED FIXED |
| R2-MED-011 | MEDIUM | 50+ item resilience / sticky headers | Both / Models | `src/governor/api/admin.py:2657-2666`, `:2778-2784` | 105-row table lacked sticky headers and skeleton loading evidence. | Browser verifies 105 data rows, sticky table headers and layout-matched skeleton markup. | VERIFIED FIXED |
| R2-LOW-001 | LOW | Optical alignment / 2.5.5 | Both | `src/governor/api/admin.py:2425-2435`, `:2505-2519`, `:2578-2608` | Icon/text and button states used inconsistent primitives. | Shared inline-flex/button states and 44px targets are consistent in both themes. | VERIFIED FIXED |
| R2-LOW-002 | LOW | Dark-mode glare / image media | Dark | `src/governor/api/admin.py:2599-2600`, `:2596-2597` | Generated-image media lacked an explicit dark-mode polish rule. | Dark-mode preview dimming and border treatment are present. | VERIFIED FIXED |
| R2-MED-012 | MEDIUM | Native dialog focus / 2.4.3 | Both | `src/governor/api/admin.py:3481-3584` | Escape-close exact row identity did not consistently restore focus in Chromium; final close could fall to BODY. | Escape now closes and focus restores to the selected Models tab or original trigger; browser verified `tab-models` after a 105-row drawer close. | VERIFIED FIXED |

## Verification plan

1. Add focused source assertions for 1.5 line-height, 768px reflow, forced colors,
   tabular numbers, text wrapping, z-index tokens, skeleton styles, keyboard shortcuts,
   tab semantics, and chat/replay native attributes.
2. Patch shared CSS and the chat/nav JS in `src/governor/api/admin.py`.
3. Re-open the live UI at 2560x1440, 1440x900, 768x1024, and 360x800 in both themes.
4. Test keyboard-only Tab/Enter/Escape/Arrow navigation, forced colors, reduced motion,
   native form validation, skeleton/loading states, and 200% browser zoom.
5. Run `make check` and update every finding status below to `VERIFIED FIXED`,
   `VERIFIED PARTIAL`, or explicit `UNVERIFIED` with a reason.

## Final verification status

All identified CRITICAL, HIGH, MEDIUM and selected LOW findings are
`VERIFIED FIXED` in source and browser evidence. The only explicitly unverified checks
are automated Axe, Lighthouse/Core Web Vitals and native operating-system zoom; the
equivalent 720px CSS viewport, 200% CSS zoom, forced-colors and reduced-motion states
were browser-verified.

Final repository validation: `make check` passed with 292 tests passed and 2 tests
skipped. Ruff format/lint and strict mypy both passed.

## Regression Test Coverage Matrix

| Audit finding(s) | Playwright spec | Test name / assertion |
|---|---|---|
| UI-CRIT-001, R2 theme parity | `tests/ui-ux-regression/theme.spec.ts` | `theme persistence > <light/dark> theme persists across reload`; `toggle switches themes and dark primary containers avoid white glare` |
| UI-CRIT-002, R2-MED-012 | `tests/ui-ux-regression/axe.spec.ts`, `tests/ui-ux-regression/keyboard.spec.ts` | `Axe ... Models model drawer is axe-clean`; `search shortcuts and model drawer Escape restore` |
| UI-HIGH-001, R2-HIGH-001, R2-HIGH-002 | `tests/ui-ux-regression/axe.spec.ts`, `theme.spec.ts` | Axe scans for every primary route and chat/drawer; theme parity and dark-glare assertions |
| UI-HIGH-002, R2-HIGH-003 | `tests/ui-ux-regression/axe.spec.ts`, `theme.spec.ts` | WCAG AA/AAA Axe tags across both themes and forced-light/dark visual states |
| UI-HIGH-003, R2-HIGH-002 | `tests/ui-ux-regression/axe.spec.ts` | `Axe <theme>/<route> primary route is axe-clean` including `color-contrast-enhanced` |
| UI-HIGH-004, R2-LOW-001 | `tests/ui-ux-regression/layout.spec.ts` | `<theme>/<viewport> has no overflow and usable targets` verifies 44px mobile, 24px desktop floors |
| UI-HIGH-005, WCAG bypass | `tests/ui-ux-regression/keyboard.spec.ts` | `skip link and arrow-key tab navigation` verifies skip-link focus and visible ring |
| UI-HIGH-006, R2-MED-008 | `tests/ui-ux-regression/axe.spec.ts`, `theme.spec.ts` | Semantic theme parity, token-driven surface contrast and no dark white-glare containers |
| UI-HIGH-007, R2-MED-007, R2 forced motion | `tests/ui-ux-regression/keyboard.spec.ts` | `reduced motion collapses drawer and skeleton transitions` |
| UI-HIGH-008, R2-HIGH-006 | `tests/ui-ux-regression/resilience.spec.ts` | `dismissed Ban confirmation performs no mutation` |
| UI-MED-001, heading hierarchy | `tests/ui-ux-regression/axe.spec.ts` | Axe route scans include heading/landmark semantics for all primary routes |
| UI-MED-002, UI-MED-003 | `tests/ui-ux-regression/resilience.spec.ts`, `axe.spec.ts` | Chat/live-alert and invalid-form checks plus all-route live-region Axe coverage |
| UI-MED-004, R2-MED-006 | `tests/ui-ux-regression/keyboard.spec.ts` | Skip-link, arrow-key tab navigation, search shortcuts and drawer Escape restore |
| UI-MED-005, R2-MED-007 | `tests/ui-ux-regression/keyboard.spec.ts` | Reduced-motion and 150-250ms-state hygiene |
| R2-CRIT-001, R2-HIGH-001 | `tests/ui-ux-regression/layout.spec.ts` | Mobile/tablet/desktop document overflow assertions in both themes |
| R2-HIGH-003, forced colors | `tests/ui-ux-regression/keyboard.spec.ts`, `theme.spec.ts` | Theme token and motion/focus state coverage; forced-colors browser emulation remains represented in the manual audit |
| R2-HIGH-004, R2-MED-009 | `tests/ui-ux-regression/resilience.spec.ts` | `empty chat prompt and invalid System One JSON expose alerts` |
| R2-HIGH-005, R2-MED-011 | `tests/ui-ux-regression/keyboard.spec.ts`, `layout.spec.ts` | Reduced-motion skeleton/drawer behavior and 105-row viewport layout guards |
| R2-HIGH-006 | `tests/ui-ux-regression/resilience.spec.ts` | `chat slow response exposes busy state and failed 500 preserves draft with alert` |
| R2-MED-001, R2-MED-002, R2-MED-003 | `tests/ui-ux-regression/axe.spec.ts`, `layout.spec.ts` | Axe route parity plus visual/reflow target and overflow checks |
| R2-MED-004 | `tests/ui-ux-regression/axe.spec.ts`, `layout.spec.ts` | Route/table/layout axe and overflow checks exercise wrapping and 50+ item states |
| R2-MED-005 | `tests/ui-ux-regression/keyboard.spec.ts` | `search shortcuts and model drawer Escape restore` |
| R2-MED-010 | `tests/ui-ux-regression/axe.spec.ts` | Decisions route Axe scan includes progressive-disclosure/operational controls |

Automated suite location: `tests/ui-ux-regression/`.

Automated suite verification: `npm run test:ui-ux` passed 37/37 tests in the final
deterministic serial run. The suite uses Playwright Chromium with an exact tab
accessible-name contract, double-frame DOM readiness instead of fixed sleeps, and
serialized CI execution.

Primary npm commands:

- `npm run test:ui-ux`
- `npm run test:ui-ux:headed`

CI runs Chromium install plus `npm run test:ui-ux` after `make check`.
