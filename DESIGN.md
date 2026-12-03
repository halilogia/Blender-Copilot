---
name: Blender Copilot — HUD Design System
version: 1.0.0
source_of_truth: ui/gpu_overlay/theme.py
theme:
  mode: dark
  palette:
    canvas: "#121417"          # SURFACE_2 — inset cards, input boxes
    surface: "#17191D"         # SURFACE — bar, drawers (alpha 0.96)
    borderSubtle: "#30363D"    # BORDER — 1px hairlines only
    control: "#262A30"         # CTRL — buttons at rest
    controlHover: "#343A43"    # CTRL_HOVER
    primaryAccent: "#73C2D1"   # ACCENT — glacier teal, the only decorative hue
    primaryAccentHover: "#8FD4E3"
    accentInk: "#0A1417"       # text drawn on an accent fill
    textMain: "#EDF0F5"        # TEXT
    textMuted: "#ABB3BF"       # TEXT_DIM — secondary labels
    textFaint: "#78808C"       # TEXT_FAINT — hints, timestamps
    success: "#73CC8C"         # OK — status only
    warning: "#EDB859"         # WARN — status only
    danger: "#E66B6B"          # DANGER — status only
    successFill: "#1C4029"     # OK_FILL
    dangerFill: "#4D1F21"      # DANGER_FILL
  typography:
    family: "Inter / Blender UI default (bundled, never downloaded)"
    sizes:
      input: 14px
      title: 12px
      body: 11px
      small: 10px
    numbers: tabular-nums
  spacing:
    unit: 4px
    scale: [4, 8, 16, 24]
    pad: 16px
    gap: 8px
  radii:
    sm: 6px    # pills, chips
    md: 8px    # controls, inputs
    lg: 16px   # cards, drawers
    bar: 18px  # the HUD bar itself
  elevation:
    card_shadow: "0 8px 24px rgba(0,0,0,0.35)"
    border: "1px solid #30363D"
---

# Design Specification — Blender Copilot

The HUD is drawn into the 3D Viewport framebuffer (`SpaceView3D.draw_handler_add`,
`POST_PIXEL`). There is no CSS, no font download, no external dependency: every value
below exists as a Python constant in `ui/gpu_overlay/theme.py`. Hex codes here are the
8-bit reading of those floats for review and hand-off; **when they disagree, `theme.py` wins.**

## 1. Visual Atmosphere & Philosophy

**Calm graphite, one accent.** The HUD floats over a user's artwork, so the interface
must lose every fight for attention. A neutral graphite surface, generous even spacing,
and a single glacier-teal accent that marks exactly one thing per screen: the primary
action or the caret. Teal is never used to decorate a heading or a border.

**Shibui / sade-tasarim.** Restraint is the aesthetic. Short labels ("What changed?",
"Undo task"), no exclamation marks, no gradients, no icon soup. If a word can be removed
without losing meaning, it is removed. Empty space is a feature, not a gap to fill.

**Status colour is information, not styling.** Green, amber and red appear only when the
system reports state — success, a pending approval, a failure. A calm screen has zero
status colour. A red button is never used for emphasis.

**Quiet motion.** Streaming text appends; it does not bounce or shimmer. Panels appear
without elastic overshoot. Blender renders at 60 FPS and the overlay must never be the
reason a frame is dropped: no per-frame layout recomputation, no allocation in the draw
loop.

**Readable over any scene.** The bar is `0.96` opaque, not glassy, because a bright HDRI
behind translucent text is unreadable. Contrast is guaranteed by the surface, not by hope.

## 2. Component Guidelines

**HUD bar.** Full-width, `RADIUS_BAR` (18px), `SURFACE`, 1px `BORDER`, `PAD` 16px,
`GAP` 8px. Left: single-line input at 14px with the accent caret. Right: one primary
button (**Ask AI**) plus a quiet menu affordance. Height is content-driven; the bar never
grows taller than two text lines.

**Input field.** `SURFACE_2` inset, `RADIUS_CTRL` (8px), `textMain` at `T_INPUT` (14px).
Placeholder and hints use `textFaint`. On focus the 1px ring becomes `primaryAccent`
(`RADIUS_CTRL + 1`). Long input scrolls horizontally; it never wraps the bar.

**Answer / stream area.** `SURFACE_2` card, `RADIUS_CARD` (16px), body at `T_BODY`
(11px), line height ≈ 1.45. Model text uses `textMain`; tool names, paths and numbers use
`textMuted` with tabular figures. Wrap with `wrap_text()` and clip with `fit_text()` —
text is measured, never guessed.

**Buttons.** Three ranks only:
- *Primary* — `primaryAccent` fill, `accentInk` label, `RADIUS_CTRL`.
- *Secondary* — `control` fill, `controlHover` on hover, `textMain` label.
- *Destructive* — `danger` text on `dangerFill`, and only inside a confirmation flow.
Disabled state = `textFaint` label, no fill change, no opacity trickery.

**Approval card.** The highest-stakes surface. `SURFACE` card, `BORDER`, title at
`T_TITLE` (12px), the proposed action in plain language, then **Approve** (primary) and
**Reject** (secondary, never red — rejecting is safe). Risk is stated in words
("Deletes 3 objects"), with `warning` only on the risk line. `Y` / `N` shortcuts are
printed on the buttons.

**Status chip.** Pill at `RADIUS_PILL` (6px), 10px label, fill `successFill` / `dangerFill`,
text `success` / `danger`. Used for connection state and task outcome. One chip per row.

**Drawers (History, Menu, Settings).** Same card geometry as the answer area, stacked
below the bar with a `GAP`. Rows are 24–28px tall, separated by `BORDER` hairlines, not
by boxes. Long lists scroll with the wheel; the header row stays fixed.

**N-panel launcher.** Native Blender widgets only (no custom drawing). One **Open AI HUD**
button, the shortcut hint in `textFaint`, and Approve/Reject when a plan waits. It exists
so the add-on is discoverable — it is not a second interface.

## 3. Do's & Don'ts

**Do**
- Read tokens from `theme.py`. Adding a hex literal in `renderer.py` is a bug.
- Keep the 4/8/16/24 rhythm. Odd paddings (6, 10, 13) are not a scale.
- Reserve `primaryAccent` for the single most likely next action.
- Write labels as verbs the user recognises: "Undo AI task", "Copy plan".
- Use tabular figures for counts, triangle budgets, brightness and timecodes.
- Test the HUD over a white HDRI *and* a black night scene before shipping.
- Verify contrast ≥ 4.5:1 for body text, ≥ 3:1 for 10px labels and hairlines.
- Keep every new string translatable and short in Turkish as well as English.

**Don't**
- Don't add a second accent hue, gradient, glow or drop-shadow to a control.
- Don't colour a heading, icon or border with success/warning/danger "for looks".
- Don't introduce a web font, an icon font, or an SVG asset; Blender fonts only.
- Don't use red for Reject — red means "this already failed", not "you may decline".
- Don't stack more than one card of equal weight; one focus surface at a time.
- Don't animate layout on every streamed token; redraw only what changed.
- Don't invent spacing or radii per component. If a value is missing, add it to
  `theme.py` first, with a unit test, then use it.
