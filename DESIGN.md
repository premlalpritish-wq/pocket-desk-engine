# DESIGN.md: Pocket Desk Engine (`pocket-desk-engine`)

## Design Read
Reading this as: Mobile-first multi-agent trading blotter and risk audit console for quantitative founders, in a Financial Desk Monograph & Pocket Blotter visual language, dial ENERGY 2 / RHYTHM 2 / MOTION 1.

## Product Character & Identity
- **Name**: `pocket-desk-engine`
- **Visual Language**: Printed institutional order blotter and financial newsprint monograph paired with crisp tabular telemetry. High-contrast warm newsprint ivory (`Newsprint Ivory`) by default, toggleable to deep trading-desk slate (`Trading Desk Slate`).
- **Identity Motif**: Every evaluated thesis and execution event carries an inline 8-character SHA-256 chain prefix (`prev -> entry`) paired with a 0% to 2.00% Risk Cap utilization meter.
- **Zero Decorative Chrome**: No rainbow gradients, no glassmorphism blur stacks, no pill-badge overload, no decorative emojis, and zero em dashes in UI copy or documentation.

## Color Palette (WCAG AA Verified via contrast-check.py)
- **Light Mode (Newsprint Ivory, Default)**:
  - Canvas background: `#F6F4EE`
  - Card / primary surface: `#FFFFFF`
  - Inset / panel surface: `#EDE9DF`
  - Subtle divider: `#D4CFC3`
  - Interactive control border: `#6E6A61` (5.39:1 on `#FFFFFF`, 4.90:1 on `#F6F4EE`)
  - Primary ink: `#17191C` (16.01:1 on `#F6F4EE`, 17.61:1 on `#FFFFFF`)
  - Secondary ink: `#4A525D` (7.19:1 on `#F6F4EE`, 6.52:1 on `#EDE9DF`)
  - Deliberate Accent / Long / Verified: `#0D5C46` (7.24:1 on `#F6F4EE`; `#FFFFFF` button text = 7.97:1)
  - Reject / Short / Circuit Breaker: `#9E2A2B` (6.77:1 on `#F6F4EE`)
  - Regime Caution / Warning: `#8C4A08` (6.16:1 on `#F6F4EE`)
- **Dark Mode (Trading Desk Slate, Toggleable)**:
  - Canvas background: `#101418`
  - Card / primary surface: `#171D24`
  - Inset / panel surface: `#1E2630`
  - Subtle divider: `#2D3845`
  - Interactive control border: `#687A8F` (3.85:1 on `#171D24`, 4.20:1 on `#101418`)
  - Primary ink: `#ECF0F5` (16.16:1 on `#101418`, 14.83:1 on `#171D24`)
  - Secondary ink: `#9BA8B8` (7.02:1 on `#171D24`)
  - Deliberate Accent / Long / Verified: `#4ADE80` (9.74:1 on `#171D24`; `#0B1410` button ink > 11:1)
  - Reject / Short / Circuit Breaker: `#F87171` (6.13:1 on `#171D24`)
  - Regime Caution / Warning: `#FBBF24` (10.16:1 on `#171D24`)

## Typography & Written Reasons (R-06, R-31)
- **Wordmark & Display Headings**: `"IBM Plex Serif", Georgia, Cambria, serif` because an institutional research blotter reads with editorial authority rather than generic SaaS sans-serif.
- **UI Controls, Labels, & Summaries**: `"IBM Plex Sans", "Segoe UI", system-ui, sans-serif` for compact mobile legibility at `14px` to `16px`.
- **Prices, Z-Scores, Shares, & SHA-256 Digests**: `"IBM Plex Mono", Consolas, monospace` with `font-variant-numeric: tabular-nums` so aligned columns never jitter across updates.
- **Radius Scale (R-11)**: `4px` on buttons and form controls, `6px` on blotter cards and drawers, `2px` on status tags (no pill-everything uniformity).
- **Elevation & Shadow (R-12)**: Flat 1px solid borders for all cards and tables so the ground plane stays crisp; a single soft shadow (`0 12px 32px rgba(16, 20, 24, 0.24)`) reserved strictly for the audit payload modal drawer.
- **Motion (MOTION 1)**: Transitions limited to crisp 120ms hover/press state feedback and zero continuous loops, fully disabled under `prefers-reduced-motion: reduce`.

## Responsive Reflow (R-03)
1. **Mobile Pocket Blotter (`< 600px`)**: Single-column vertical flow, 44px minimum tap targets, watchlist rendered as compact ticker cards, fixed bottom navigation bar with safe-area padding (`padding-bottom: calc(84px + env(safe-area-inset-bottom))` on `<main>`).
2. **Tablet Split (`600px` to `1039px`)**: Two-column summary strip and paired blotter grid with comfortable breathing room, keeping bottom nav accessible for thumb operation.
3. **Desktop Desk View (`>= 1040px`)**: Compact top navigation bar (bottom nav hidden), multi-column desk metrics strip, and full-width watchlist table paired with focused signal/risk/ledger workspaces.
