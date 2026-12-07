"""Low-level 2D GPU drawing primitives and text helpers for Blender Copilot HUD."""

import math
from typing import List, Tuple

import blf
import gpu
from gpu_extras.batch import batch_for_shader

from .state import overlay_state
from .theme import BORDER, CTRL, CTRL_HOVER, SURFACE, TEXT

# Cache compiled built-in shader
_uniform_shader = None


def get_uniform_shader():
    """Retrieve cached UNIFORM_COLOR shader."""
    global _uniform_shader
    if _uniform_shader is None:
        _uniform_shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    return _uniform_shader


def build_rounded_rect_tris(
    x: float, y: float, w: float, h: float, radius: float, segments: int = 8
) -> List[Tuple[float, float]]:
    """Tessellate an anti-aliased rounded rectangle into triangles."""
    r = max(0.0, min(radius, w / 2.0, h / 2.0))
    if r <= 0.0:
        # Simple rectangle (2 triangles)
        return [
            (x, y), (x + w, y), (x + w, y + h),
            (x, y), (x + w, y + h), (x, y + h),
        ]

    tris: List[Tuple[float, float]] = []

    # Center box
    cx1, cx2 = x + r, x + w - r
    cy1, cy2 = y + r, y + h - r

    # Center core
    tris.extend([
        (cx1, cy1), (cx2, cy1), (cx2, cy2),
        (cx1, cy1), (cx2, cy2), (cx1, cy2),
    ])

    # Left & Right edges
    tris.extend([
        (x, cy1), (cx1, cy1), (cx1, cy2),
        (x, cy1), (cx1, cy2), (x, cy2),
        (cx2, cy1), (x + w, cy1), (x + w, cy2),
        (cx2, cy1), (x + w, cy2), (cx2, cy2),
    ])

    # Bottom & Top edges
    tris.extend([
        (cx1, y), (cx2, y), (cx2, cy1),
        (cx1, y), (cx2, cy1), (cx1, cy1),
        (cx1, cy2), (cx2, cy2), (cx2, y + h),
        (cx1, cy2), (cx2, y + h), (cx1, y + h),
    ])

    # 4 Corner Arcs
    corners = [
        (cx2, cy2, 0.0, 0.5 * math.pi),            # Top-Right
        (cx1, cy2, 0.5 * math.pi, math.pi),        # Top-Left
        (cx1, cy1, math.pi, 1.5 * math.pi),        # Bottom-Left
        (cx2, cy1, 1.5 * math.pi, 2.0 * math.pi),  # Bottom-Right
    ]

    for center_x, center_y, start_angle, end_angle in corners:
        angle_step = (end_angle - start_angle) / segments
        for i in range(segments):
            a1 = start_angle + i * angle_step
            a2 = start_angle + (i + 1) * angle_step
            p1 = (center_x + r * math.cos(a1), center_y + r * math.sin(a1))
            p2 = (center_x + r * math.cos(a2), center_y + r * math.sin(a2))
            tris.extend([(center_x, center_y), p1, p2])

    return tris


def draw_rounded_rect(
    x: float, y: float, w: float, h: float, radius: float, color: Tuple[float, float, float, float]
) -> None:
    """Draw a filled rounded rectangle with given color."""
    if w <= 0 or h <= 0:
        return
    shader = get_uniform_shader()
    tris = build_rounded_rect_tris(x, y, w, h, radius)
    batch = batch_for_shader(shader, "TRIS", {"pos": tris})
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


def draw_rounded_shadow(
    x: float, y: float, w: float, h: float, radius: float, shadow_size: float = 12.0
) -> None:
    """Draw smooth multi-pass drop shadow behind a rounded rectangle."""
    passes = 4
    for i in range(passes):
        spread = shadow_size * ((i + 1) / passes)
        alpha = 0.04 * (1.0 - (i / passes))
        draw_rounded_rect(
            x - spread,
            y - spread - (shadow_size * 0.4),
            w + 2 * spread,
            h + 2 * spread,
            radius + spread,
            (0.02, 0.02, 0.03, alpha),
        )


def draw_text(
    text: str,
    x: float,
    y: float,
    size: int = 14,
    color: Tuple[float, float, float, float] = TEXT,
    font_id: int = 0,
) -> Tuple[float, float]:
    """Draw 2D text using Blender's blf module; returns (width, height)."""
    blf.size(font_id, size)
    blf.color(font_id, *color)
    blf.position(font_id, x, y, 0.0)
    blf.draw(font_id, text)
    return blf.dimensions(font_id, text)


def wrap_text(text: str, max_width: float, size: int, font_id: int = 0) -> List[str]:
    """Wrap text to pixel width while preserving explicit newlines."""
    blf.size(font_id, size)
    if max_width <= 0:
        return [text or ""]

    def split_long_word(word: str) -> Tuple[List[str], str]:
        """Split an unbroken token so it cannot escape the input rectangle."""
        fragments: List[str] = []
        current = ""
        for char in word:
            candidate = current + char
            if current and blf.dimensions(font_id, candidate)[0] > max_width:
                fragments.append(current)
                current = char
            else:
                current = candidate
        return fragments, current

    lines: List[str] = []
    for paragraph in (text or "").split("\n") or [""]:
        words = paragraph.split(" ")
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if current and blf.dimensions(font_id, candidate)[0] <= max_width:
                current = candidate
            elif current:
                lines.append(current)
                fragments, current = split_long_word(word)
                lines.extend(fragments)
            else:
                fragments, current = split_long_word(word)
                lines.extend(fragments)
        lines.append(current)
    return lines or [""]


def text_width(text: str, size: int, font_id: int = 0) -> float:
    """Pixel width of text at the given size."""
    blf.size(font_id, size)
    return blf.dimensions(font_id, text)[0]


def fit_text(text: str, max_width: float, size: int) -> str:
    """Shorten text with an ellipsis so it fits max_width pixels."""
    text = (text or "").replace("\n", " ")
    if text_width(text, size) <= max_width:
        return text
    while text and text_width(text + "…", size) > max_width:
        text = text[:-1]
    return text.rstrip() + "…"


def draw_button(
    key: str,
    x: float,
    y: float,
    w: float,
    h: float,
    label: str,
    size: int = 10,
    accent: Tuple[float, float, float, float] = None,
) -> None:
    """Draw a small clickable pill and register its rect under `key` for hit testing."""
    overlay_state.buttons[key] = (x, y, w, h)
    hover = overlay_state.hover_element == key
    base = CTRL if not hover else CTRL_HOVER
    draw_rounded_rect(x, y, w, h, 7.0, base)
    color = accent or TEXT
    label = fit_text(label, w - 14.0, size)
    lw = text_width(label, size)
    draw_text(label, x + (w - lw) / 2.0, y + (h - size) / 2.0 + 1.0, size=size, color=color)


def draw_panel_frame(x: float, y: float, w: float, h: float) -> None:
    """Shared drawer chrome; also registered as a click sink so clicks do not reach the scene."""
    draw_rounded_shadow(x, y, w, h, 16.0, shadow_size=12.0)
    draw_rounded_rect(x - 1, y - 1, w + 2, h + 2, 17.0, BORDER)
    draw_rounded_rect(x, y, w, h, 16.0, SURFACE)
    overlay_state.buttons["panel_bg"] = (x, y, w, h)
