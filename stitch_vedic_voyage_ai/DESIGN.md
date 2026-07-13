---
name: Aurelian Voyager
colors:
  surface: '#111319'
  surface-dim: '#111319'
  surface-bright: '#373940'
  surface-container-lowest: '#0c0e14'
  surface-container-low: '#191b22'
  surface-container: '#1e1f26'
  surface-container-high: '#282a30'
  surface-container-highest: '#33343b'
  on-surface: '#e2e2eb'
  on-surface-variant: '#d8c3ad'
  inverse-surface: '#e2e2eb'
  inverse-on-surface: '#2e3037'
  outline: '#a08e7a'
  outline-variant: '#534434'
  surface-tint: '#ffb95f'
  primary: '#ffc174'
  on-primary: '#472a00'
  primary-container: '#f59e0b'
  on-primary-container: '#613b00'
  inverse-primary: '#855300'
  secondary: '#ffb59d'
  on-secondary: '#5d1800'
  secondary-container: '#b43700'
  on-secondary-container: '#ffd8cc'
  tertiary: '#56e5a9'
  on-tertiary: '#003824'
  tertiary-container: '#30c88f'
  on-tertiary-container: '#004e34'
  error: '#ffb4ab'
  on-error: '#690005'
  error-container: '#93000a'
  on-error-container: '#ffdad6'
  primary-fixed: '#ffddb8'
  primary-fixed-dim: '#ffb95f'
  on-primary-fixed: '#2a1700'
  on-primary-fixed-variant: '#653e00'
  secondary-fixed: '#ffdbd0'
  secondary-fixed-dim: '#ffb59d'
  on-secondary-fixed: '#390c00'
  on-secondary-fixed-variant: '#832600'
  tertiary-fixed: '#6ffbbe'
  tertiary-fixed-dim: '#4edea3'
  on-tertiary-fixed: '#002113'
  on-tertiary-fixed-variant: '#005236'
  background: '#111319'
  on-background: '#e2e2eb'
  surface-variant: '#33343b'
typography:
  display-lg:
    fontFamily: Plus Jakarta Sans
    fontSize: 48px
    fontWeight: '700'
    lineHeight: 56px
    letterSpacing: -0.02em
  headline-lg:
    fontFamily: Plus Jakarta Sans
    fontSize: 32px
    fontWeight: '600'
    lineHeight: 40px
    letterSpacing: -0.01em
  headline-lg-mobile:
    fontFamily: Plus Jakarta Sans
    fontSize: 28px
    fontWeight: '600'
    lineHeight: 36px
  headline-md:
    fontFamily: Plus Jakarta Sans
    fontSize: 24px
    fontWeight: '600'
    lineHeight: 32px
  body-lg:
    fontFamily: Inter
    fontSize: 18px
    fontWeight: '400'
    lineHeight: 28px
  body-md:
    fontFamily: Inter
    fontSize: 16px
    fontWeight: '400'
    lineHeight: 24px
  label-md:
    fontFamily: Inter
    fontSize: 14px
    fontWeight: '500'
    lineHeight: 20px
    letterSpacing: 0.01em
  label-sm:
    fontFamily: Inter
    fontSize: 12px
    fontWeight: '600'
    lineHeight: 16px
    letterSpacing: 0.05em
rounded:
  sm: 0.25rem
  DEFAULT: 0.5rem
  md: 0.75rem
  lg: 1rem
  xl: 1.5rem
  full: 9999px
spacing:
  base: 8px
  xs: 4px
  sm: 12px
  md: 24px
  lg: 48px
  xl: 80px
  container-max: 1280px
  gutter: 24px
---

## Brand & Style

The brand identity centers on "Modern Heritage"—fusing the precision of high-end technology with the warmth and opulence of Indian luxury travel. The target audience includes high-net-worth individuals and tech-savvy travelers seeking an effortless, AI-curated experience that feels like a private concierge rather than a database.

The visual style is **Dark Glassmorphism**. It draws inspiration from modern developer-centric interfaces (clean lines, logical hierarchy) and elevates them with high-contrast amber accents and tactile, layered surfaces. The emotional response is one of exclusivity, reliability, and calm.

Key visual elements include:
- **Atmospheric Depth:** Large, blurred radial gradients in amber tones set behind glass layers.
- **Micro-textures:** A faint grain/noise overlay on the primary background to eliminate "flat" digital blacks.
- **Cultural Geometry:** Deconstructed mandala patterns used as low-opacity watermarks in large empty states or header sections.

## Colors

The palette is anchored in a "Deep Charcoal" base to provide a high-end, cinematic canvas. Luxury is signaled through the use of an Amber-to-Gold gradient for primary actions, mirroring the warm glow of evening lamps and marigolds. 

- **Primary Gradient:** From `#f59e0b` to `#d97706`. Used for high-priority CTAs and active states.
- **Accents:** Terracotta (`#c2410c`) is used sparingly for secondary highlights and cultural categorization.
- **Glass System:** Background surfaces use a highly transparent white (`rgba(255,255,255,0.04)`) combined with a backdrop blur (20px - 40px) to create the signature glassmorphic look.
- **Borders:** All containers must use a thin 1px border (`rgba(255,255,255,0.08)`) to maintain structural definition against the dark background.

## Typography

The typography strategy balances modern approachability with technical precision. **Plus Jakarta Sans** provides a slightly rounded, premium feel for headings, while **Inter** ensures maximum legibility for dense itinerary data and AI-generated descriptions.

- **Headings:** Use tight letter-spacing on larger displays to create a sophisticated, editorial look.
- **Body:** Use the secondary text color (`#94a3b8`) for long-form descriptions to reduce eye strain in dark mode.
- **Labels:** Use uppercase for small labels (like category tags or flight numbers) to evoke a travel-document aesthetic.

## Layout & Spacing

This design system utilizes a **Fluid Grid** with generous white space to imply luxury and prevent the dark theme from feeling claustrophobic. 

- **Desktop:** 12-column grid with a 1280px max-width container. 24px gutters and 48px margins.
- **Mobile:** 4-column grid with 16px gutters and 20px margins.
- **Spacing Rhythm:** Based on an 8px scale. Use `48px` or `80px` for vertical section breathing room to separate distinct parts of an itinerary or travel guide.
- **Safe Areas:** Cards and glass containers should maintain a minimum internal padding of `24px` (md) to ensure content never feels crowded against the thin borders.

## Elevation & Depth

Depth is established through **optical layering** rather than traditional heavy shadows.

- **Level 0 (Background):** Base charcoal (`#0f1117`) with a subtle 2% noise texture overlay.
- **Level 1 (Ambient Glow):** Large, low-opacity (3-5%) radial gradients of amber (`#f59e0b`) placed behind primary content areas to "lift" them.
- **Level 2 (Surface):** Glassmorphic cards with a 1px border (`rgba(255,255,255,0.08)`) and a backdrop-blur of 24px.
- **Level 3 (Interactive):** When a user hovers or interacts with a card, the border opacity increases to `0.16`, and a very faint, 20px amber outer glow is applied to the border only.

## Shapes

The shape language is "Softly Geometric." All containers use a consistent `0.5rem` (8px) radius to maintain a professional, structured feel, while interactive elements like buttons and chips scale up for a more tactile, inviting experience.

- **Primary Containers:** `8px` (rounded-md).
- **Secondary Cards:** `16px` (rounded-lg).
- **Buttons & Search Bars:** `32px` (rounded-xl) to contrast against the sharp structural grid.

## Components

### Buttons
- **Primary:** Amber-to-gold linear gradient with white text (`#ffffff`). 1px inner stroke of light amber to give a "beveled" glass look.
- **Secondary:** Ghost style. Transparent background, 1px border (`rgba(255,255,255,0.1)`), transitions to a solid `rgba(255,255,255,0.05)` on hover.

### Cards
- Always glassmorphic. 
- Use a "Mandala watermark" (opacity 0.02) in the bottom right corner of premium feature cards (e.g., "AI Planner" or "VIP Lounge Access").

### Input Fields
- Dark background (`rgba(0,0,0,0.2)`), 1px border (`rgba(255,255,255,0.08)`). 
- Active state: Border changes to primary amber with a 2px outer glow.

### Chips/Tags
- Small, uppercase labels with a 1px border. 
- Category-specific colors: "Heritage" (Terracotta), "Wellness" (Emerald), "Luxury" (Amber).

### Itinerary Timeline
- A vertical thin line (`rgba(255,255,255,0.1)`) connecting glassmorphic cards. 
- Active "current" items are marked with a glowing amber dot.