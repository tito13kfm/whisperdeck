---
name: WhisperDeck
description: Self-hosted transcription studio in a "Signal Rack" hardware chassis.
colors:
  rack-black: "#101113"
  rail-black: "#141517"
  rail-edge: "#222428"
  faceplate-grey-hi: "#4C5057"
  faceplate-grey: "#3C3F44"
  faceplate-grey-lo: "#2A2D30"
  faceplate-edge: "#26282B"
  service-grey: "#2C2F33"
  window-black: "#0B0C0D"
  input-well: "#1D1F22"
  silkscreen-ivory: "#D8D3C4"
  silkscreen-dim: "#ACABA6"
  silkscreen-faint: "#ACABA6"
  fault-red-text: "#EC948D"
  window-ink: "#ACABA6"
  body-ivory: "#C9C4B6"
  pilot-amber: "#E0A83E"
  amber-ink: "#241C0C"
  signal-green: "#5FCB7A"
  fault-red: "#E0554A"
  nixie-orange: "#FF8A3D"
  nixie-glass: "#0D0906"
  vfd-cyan: "#4DE8D8"
  vfd-glass: "#050B0A"
  led-off: "#1D1F22"
  phosphor-green: "#5CFFAC"
  phosphor-amber: "#FFB84D"
  key-metal: "#D4D6D8"
  key-ink: "#24262A"
typography:
  title:
    fontFamily: "'Barlow Condensed', sans-serif"
    fontSize: "22px"
    fontWeight: 700
    letterSpacing: "0.03em"
  label:
    fontFamily: "'Barlow Condensed', sans-serif"
    fontSize: "12.5px"
    fontWeight: 600
    letterSpacing: "0.04em"
  body:
    fontFamily: "'Barlow', sans-serif"
    fontSize: "14px"
    fontWeight: 400
  caption:
    fontFamily: "'IBM Plex Mono', monospace"
    fontSize: "11px"
    letterSpacing: "0.08em"
  readout:
    fontFamily: "'Share Tech Mono', monospace"
    fontSize: "15px"
    fontWeight: 400
rounded:
  cell: "1px"
  panel: "2px"
  control: "3px"
  window: "4px"
components:
  unit:
    backgroundColor: "{colors.faceplate-grey}"
    textColor: "{colors.silkscreen-ivory}"
    rounded: "{rounded.panel}"
  unit-service:
    backgroundColor: "{colors.service-grey}"
    rounded: "{rounded.panel}"
  key:
    backgroundColor: "{colors.key-metal}"
    textColor: "{colors.key-ink}"
    width: "38px"
    height: "30px"
  key-wide:
    backgroundColor: "{colors.key-metal}"
    textColor: "{colors.key-ink}"
    width: "230px"
    height: "38px"
  button:
    backgroundColor: "{colors.faceplate-grey-lo}"
    textColor: "{colors.silkscreen-ivory}"
    typography: "{typography.label}"
    rounded: "{rounded.panel}"
    padding: "8px 16px"
  button-amber:
    backgroundColor: "{colors.pilot-amber}"
    textColor: "{colors.amber-ink}"
    rounded: "{rounded.panel}"
    padding: "8px 16px"
  button-red:
    backgroundColor: "{colors.faceplate-grey-lo}"
    textColor: "{colors.fault-red}"
    rounded: "{rounded.panel}"
    padding: "8px 16px"
  input:
    backgroundColor: "{colors.faceplate-grey-lo}"
    textColor: "{colors.silkscreen-ivory}"
    rounded: "{rounded.panel}"
    padding: "8px 10px"
  rail-button-active:
    backgroundColor: "#22242A"
    textColor: "{colors.silkscreen-ivory}"
    rounded: "{rounded.control}"
    padding: "10px 12px"
  nixie:
    backgroundColor: "{colors.nixie-glass}"
    textColor: "{colors.nixie-orange}"
    typography: "{typography.readout}"
    rounded: "{rounded.control}"
    padding: "5px 7px"
  vfd:
    backgroundColor: "{colors.vfd-glass}"
    textColor: "{colors.vfd-cyan}"
    rounded: "{rounded.panel}"
    padding: "2px 6px"
---

# Design System: WhisperDeck

## Overview

**Creative North Star: "The Signal Rack"**

Every screen is a 19-inch equipment rack: a dark cabinet with drilled mounting rails, and a stack of faceplate units bolted into it. Content lives on those units. Numbers appear on nixie tubes, text values on vacuum fluorescent displays, progress on LED bargraphs, and state on pilot lamps. The transport is a row of metal piano keys under a pair of reel-to-reel deck windows.

The mood is honest hardware: functional, dense, and calm. Every lamp and readout means something. The skeuomorphism is there to show status, not to be nostalgic, so nothing glows unless it is reporting a state. The system rejects the generic SaaS dashboard (flat white cards, rounded corners, a blue accent, soft shadows) and neon cyberpunk (glow everywhere, scanlines as ornament, saturated purple and pink).

The chassis comes in four faceplate finishes: Charcoal (default), Silverface, Champagne, and Blue-Glass. Only chassis colors change between them. The hardware (lamps, tubes, displays, key metal, screws) is physically the same in every finish. The frontmatter records the Charcoal values. The other three are overrides of the same chassis variables in `THEMES` in `static/rack.js`.

**Key Characteristics:**
- Rack units with ear seams and four screws, stacked 3px apart, are the standard container.
- A neutral, low-saturation chassis (dark in Charcoal and Blue-Glass, light in Silverface and Champagne). Saturated color comes from lamps and displays.
- Uppercase condensed labels and tiny mono captions, like silkscreened panel legends.
- Displays are recessed behind glass. Controls are physical: keys, knobs, paddles.
- Motion is mechanical (reels, marquees, key travel) and can be switched off.

## Colors

A neutral warm-grey chassis with ivory silkscreen, lit by a small fixed set of lamp and display colors.

### Primary
- **Pilot Amber** (`--amber`): the working lamp. Active navigation LED, busy and waiting states, focus rings, the one filled call-to-action button, callout text.

### Secondary
- **Signal Green** (`--green`): good and done. Completed bargraphs, ready status, knob pointers, the engaged paddle on a toggle, success toasts.
- **Fault Red** (`--red`): failure and destructive actions. Failed status, faulted nixies, delete and cancel buttons, error toasts.

### Tertiary
- **Nixie Orange** (`--nixie`) on **Nixie Glass** (`--nixie-bg`): numeric readouts only. Also marks an open batch group in the Queue.
- **VFD Cyan** (`--vfd`) on **VFD Glass** (`--vfd-bg`): text values a control is set to, tickers, and the Signal Path display.
- **Phosphor Green**, **VFD Cyan**, or **Phosphor Amber**: the oscilloscope trace, chosen by the user with the Phosphor knob (`PHOSPHORS` in `static/rack.js`). Green is the default. It colors the trace only.

### Neutral
- **Rack Black** (`--rack`): the cabinet behind everything. **Rail Black** (`--rail`) is the navigation rail.
- **Faceplate Grey** (`--panel`, with `--panel-hi` and `--panel-lo`): the unit face, drawn as a vertical gradient that is lighter at the top edge and darker at the bottom. **Service Grey** (`--svc`) is the darker variant for settings units.
- **Window Black** (`--window`): the inside of deck windows. **Input Well** (`--input`): fields on service units.
- **Silkscreen Ivory** (`--label`) and **Silkscreen Dim** (`--label-dim`): panel legends at two strengths. Dim is set per finish to the lightest value that still reaches 4.5:1 on every chassis surface. `--label-faint` is kept as an alias of dim, because a third, fainter strength cannot meet that bar on these panels. Placeholders use dim. **Body Ivory** (`--body`) is for running text.
- **Key Metal** (`--key-metal` gradient) with **Key Ink** (`--key-ink`): the piano keys, knob plates, and toggle plates.

### Named Rules
**The Emitter Rule.** Saturated color belongs first to things that emit light: LEDs, nixies, VFDs, the oscilloscope trace. Chassis surfaces stay neutral. The same colors carry their meaning onto a few non-lamps: status badge text, the left edge of a toast, the amber and red buttons, and the nixie-orange border of an open batch group.

**The Constant Hardware Rule.** Chassis tokens are overridden per finish. Hardware and semantic colors are not themed. A new color should be declared as one or the other.

**The Lamp Ink Rule.** A lamp color used as text on the chassis goes through its text token: `--green-text`, `--amber-text`, `--red-text`, `--nixie-text`. The dark finishes keep the lamp value where it already reaches 4.5:1 (red is lightened to `#EC948D`). Silverface and Champagne override all four with dark inks of the same hue. The lamps, nixies, VFDs, borders and fills keep the constant hardware colors. Text inside a dark window (the Signal Path display, a nixie) also keeps the lamp color. Legends printed inside a deck window use `--window-ink`, a constant, because that glass is dark on every finish.

**The Semantic Lamp Rule.** Green is done or ready, amber is working or waiting, red is failed, unlit is idle. Wherever these colors appear, they keep that meaning.

## Typography

**Display Font:** Barlow Condensed (with sans-serif), weights 600 and 700
**Body Font:** Barlow (with sans-serif), weights 400, 500, 600
**Label/Mono Font:** IBM Plex Mono for captions and data. Share Tech Mono for tube and VFD readouts only.

**Character:** Engineering lettering. Condensed uppercase for anything printed on a panel, mono for anything measured, and a plain humanist sans for the transcript text people read. All four are self-hosted under `static/fonts/`.

### Hierarchy
- **Title** (700, 22px, uppercase, 0.03em): the page name at the top of each rack. One per page.
- **Label** (600, 12.5px to 13.5px, uppercase, 0.04em to 0.06em): unit headings, navigation, button text.
- **Body** (400, 14px): transcript text, titles of recordings, dialog copy (13px to 13.5px at 1.55 line height in modals).
- **Caption** (IBM Plex Mono, 11px, uppercase, 0.06em to 0.14em, dim): legends under controls, status lines, badges, hints. 11px is the floor for any text in the interface: nothing is set smaller.
- **Readout** (Share Tech Mono, 11px to 15px): nixie digits and VFD text, always with a glow in its own color. The large Signal Path display is the exception: it sets its cyan values in IBM Plex Mono (600, 20px).

### Named Rules
**The Silkscreen Rule.** Anything printed on the hardware is uppercase with positive letter spacing. Sentence case is for the user's own content and for dialog copy.

**The Tube Font Rule.** Share Tech Mono is for nixie and VFD windows, not for panel legends or body text.

## Layout

A fixed navigation rail (212px wide, sticky, full height) sits left of one centered content column (920px maximum, 28px top padding). The column is flanked by two 22px drilled mounting rails. Units fill the column and stack with a 3px gap, so a page reads as one continuous rack. Each unit loses 22px on each side to its ears, and page headings are inset 38px to line up with unit interiors.

The layout is dense. Controls have fixed widths (a signal-path control is 164px, a wide key is 230px) so that a changing value never moves its neighbours. The Signal Path display is a fixed 840px by 428px physical unit.

There are no breakpoints in the stylesheet or the script. The only responsive behavior is the content column shrinking below 920px, the voice-note card grid wrapping (280px minimum columns), and the modal capping at the viewport width less 40px. Small-screen behavior is not designed.

## Elevation & Depth

Depth is physical, not atmospheric. A shadow only appears where real construction would cast one: a unit sits proud of the rack, a display is recessed behind glass, a key travels when pressed. One exception exists today: cards on the Voice notes board lift 1px on hover with a soft shadow (`0 4px 14px rgba(0, 0, 0, 0.35)`).

### Shadow Vocabulary
- **Unit seat** (`box-shadow: 0 2px 4px rgba(0, 0, 0, 0.4)`): under every rack unit.
- **Recessed window** (`box-shadow: inset 0 0 14px rgba(0, 0, 0, 0.8)`, 6px to 16px by size): inside deck windows, nixies, VFDs.
- **Key travel** (`box-shadow: 0 2px 0 var(--key-shadow), 0 3px 4px rgba(0, 0, 0, 0.5)`): a hard lip plus a soft cast. On press the key moves down 2px and the lip disappears.
- **Lamp glow** (`box-shadow: 0 0 5px <lamp color>`): on a lit LED, and as `text-shadow` on tube and VFD characters.
- **Overlay** (`box-shadow: 0 4px 12px rgba(0, 0, 0, 0.5)`): toasts. Modals sit on a 65% black scrim.

### Named Rules
**The Construction Rule.** A new shadow should be explainable by how the object is built.

## Shapes

Machined, nearly square. Panels, inputs, and buttons take a 2px radius, controls and readouts 3px, deck windows 4px. Piano keys are square at the top and rounded only at the bottom (0 0 3px 3px). Some elements styled inline in `static/rack.js` use larger radii (5px, and 8px to 10px for pill shapes). Circles are LEDs, screws, knobs, and reels. Borders are 1px in an edge tone slightly darker than the surface. Recessed windows take a 2px border. Dashed borders mean empty: a drop target or an empty state.

## Components

### Rack unit
The standard container. A faceplate gradient with a 1px edge, 2px radius, the unit-seat shadow, and a 22px ear on each side carrying two slotted screws. Service units use the darker service grey. A unit can be a button (clickable row) or a `details` element (expanding row). Dialogs are a unit centered on a scrim, 420px wide.

### Piano keys
Light metal keys with dark ink, a bright top edge, and visible travel on press (60ms). Small keys (38px by 30px) carry a transport glyph, with an LED above and a mono caption below. Wide keys (230px by 38px) carry a condensed uppercase word. Disabled keys flatten to a paler metal. Inert keys show a not-allowed cursor.

### Buttons
Flat, outlined, 2px radius, condensed uppercase label on the low faceplate grey. Hover lightens the fill. Variants: amber (filled, the one emphasized action), red and ghost-red (outlined in fault red, tinted on hover), ghost (transparent), and a dashed file-pick button. Sizes: default, small, extra small. Busy buttons hide their label behind a small amber spinner.

Keys and outline buttons both appear across the app. Which one a given action uses was not a deliberate rule, so match the surrounding unit.

### Inputs
Mono text in a recessed well with a 1px inset edge and 2px radius. Focus is a 2px amber outline, the same on every focusable element.

### Navigation rail
Rows with an LED, a condensed uppercase label, and an optional mono count. The active row gets a raised fill, a 1px border, a lit amber LED, and full-strength label.

### Readouts and lamps
- **Nixie:** digits in Nixie Orange over a ghost "8" in each cell, in a dark recessed tube. Dim and fault variants.
- **VFD:** uppercase cyan text in a dark recessed window of fixed width. Text scrolls as a marquee only when it overflows.
- **LED bargraph:** a row of 1px-radius cells, unlit by default, lit in the status color with a glow.
- **Status badge:** mono uppercase text in the lamp color for the state.
- **Tape counter:** four mechanical wheels beside the Deck A window, showing elapsed minutes and seconds of the running job or recording. It holds its value when the run stops and a Reset key zeroes it. It is a mechanism, not a lamp: ivory digits (`--window-ink`) in IBM Plex Mono on black wheels, no glow, the same on every finish. Wheels roll forward (320ms) and snap on a wrap or a reset. It rolls over at 100 minutes; the Deck A status line carries the full time.

### Knobs and toggles
A metal plate with a knurled grip and a green pointer. Clicking steps the position (120ms). Toggles are a paddle in a slot, up for on, with a green glow when on. Each sits beside a mono caption and a VFD showing the current value.

### Deck window and Signal Path display
Deck windows are dark recessed panes holding the reels. The drop target is the same pane with a dashed border. The Signal Path display is a single large VFD screen in a bezel with rack handles, square soft-keys down one side, and chevron keys for navigation. Its screen carries a faint dot-matrix grid, the one place a screen texture is used.

### Motion
Reels spin, VFD text scrolls, lamps pulse while waiting. Decorative motion (reels, marquees, the ticker, the roll of the tape counter wheels) stops under `prefers-reduced-motion` and when the Motion toggle is off. Informational motion (the waiting pulse, the busy spinner) keeps running.

## Do's and Don'ts

### Do:
- **Do** put new content on a rack unit and stack it in the column with the existing 3px gap.
- **Do** use the chassis variables for surfaces and text so all four finishes work.
- **Do** give headline counts a nixie, set values a VFD, progress a bargraph, and state a lamp. Inline numbers (row metadata, counters) stay in mono captions. The tape counter is the one mechanical readout: it counts tape, so it gets wheels, not a tube.
- **Do** keep legends uppercase and spaced, and readable content in Barlow sentence case.
- **Do** keep control widths fixed so changing values do not shift the layout.
- **Do** make decorative animation stop under reduced motion and the Motion toggle.

### Don't:
- **Don't** use flat white cards, large radii, a blue accent, or soft floating shadows.
- **Don't** add glow, scanlines, or saturated color as decoration. A glow reports a state.
- **Don't** theme the hardware colors, or hard-code a chassis color that the finishes cannot override.
- **Don't** use lamp colors for anything other than their meaning.
- **Don't** use Share Tech Mono for legends or body text.
