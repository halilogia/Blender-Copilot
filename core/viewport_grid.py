"""Pure-Python RGBA viewport grid composer and bitmap labeler (zero bpy, stdlib only)."""

from __future__ import annotations

import math
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

VIEW_EULER_ANGLES: Dict[str, Tuple[float, float, float]] = {
    "FRONT": (math.pi / 2.0, 0.0, 0.0),
    "BACK": (math.pi / 2.0, 0.0, math.pi),
    "RIGHT": (math.pi / 2.0, 0.0, math.pi / 2.0),
    "LEFT": (math.pi / 2.0, 0.0, -math.pi / 2.0),
    "TOP": (0.0, 0.0, 0.0),
    "ISO": (math.radians(62.0), 0.0, math.radians(38.0)),
}

DEFAULT_MULTI_DIRECTIONS: Tuple[str, ...] = ("FRONT", "RIGHT", "TOP", "ISO")
MAX_GRID_VIEWS: int = 6

# Minimal 5x7 uppercase bitmap glyphs (rows top-to-bottom, 5 bits per row).
_FONT_5X7: Dict[str, Tuple[int, ...]] = {
    " ": (0, 0, 0, 0, 0, 0, 0),
    "-": (0, 0, 0, 31, 0, 0, 0),
    "_": (0, 0, 0, 0, 0, 0, 31),
    "0": (14, 17, 19, 21, 25, 17, 14),
    "1": (4, 12, 4, 4, 4, 4, 14),
    "2": (14, 17, 1, 2, 4, 8, 31),
    "3": (30, 1, 1, 14, 1, 1, 30),
    "4": (2, 6, 10, 18, 31, 2, 2),
    "5": (31, 16, 30, 1, 1, 17, 14),
    "6": (14, 16, 30, 17, 17, 17, 14),
    "7": (31, 1, 2, 4, 8, 8, 8),
    "8": (14, 17, 17, 14, 17, 17, 14),
    "9": (14, 17, 17, 15, 1, 1, 14),
    "A": (14, 17, 17, 31, 17, 17, 17),
    "B": (30, 17, 17, 30, 17, 17, 30),
    "C": (14, 17, 16, 16, 16, 17, 14),
    "D": (30, 17, 17, 17, 17, 17, 30),
    "E": (31, 16, 16, 30, 16, 16, 31),
    "F": (31, 16, 16, 30, 16, 16, 16),
    "G": (14, 17, 16, 23, 17, 17, 14),
    "H": (17, 17, 17, 31, 17, 17, 17),
    "I": (14, 4, 4, 4, 4, 4, 14),
    "K": (17, 18, 20, 24, 20, 18, 17),
    "L": (16, 16, 16, 16, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17),
    "N": (17, 25, 21, 19, 17, 17, 17),
    "O": (14, 17, 17, 17, 17, 17, 14),
    "P": (30, 17, 17, 30, 16, 16, 16),
    "R": (30, 17, 17, 30, 20, 18, 17),
    "S": (15, 16, 16, 14, 1, 1, 30),
    "T": (31, 4, 4, 4, 4, 4, 4),
    "U": (17, 17, 17, 17, 17, 17, 14),
    "V": (17, 17, 17, 17, 17, 10, 4),
    "W": (17, 17, 17, 21, 21, 27, 17),
    "X": (17, 17, 10, 4, 10, 17, 17),
    "Y": (17, 17, 10, 4, 4, 4, 4),
    "Z": (31, 1, 2, 4, 8, 16, 31),
}


def normalize_directions(directions: Iterable[str]) -> List[str]:
    """Validate and normalize view direction names (1..6 unique-or-ordered entries)."""
    if isinstance(directions, (str, bytes)):
        raise ValueError("directions must be a list of direction names, not a string.")
    items = [str(d).strip().upper() for d in directions]
    if not items:
        raise ValueError("directions must contain at least 1 direction.")
    if len(items) > MAX_GRID_VIEWS:
        raise ValueError(f"directions supports at most {MAX_GRID_VIEWS} views, got {len(items)}.")
    invalid = [d for d in items if d not in VIEW_EULER_ANGLES]
    if invalid:
        raise ValueError(
            f"Unsupported direction(s) {invalid}; expected one of {sorted(VIEW_EULER_ANGLES)}."
        )
    return items


def flip_rgba_vertical(width: int, height: int, rgba_bytes: bytes) -> bytes:
    """Convert bottom-up OpenGL RGBA buffer to top-down RGBA bytes."""
    expected = width * height * 4
    if len(rgba_bytes) != expected:
        raise ValueError(f"RGBA buffer size mismatch: got {len(rgba_bytes)}, expected {expected}.")
    stride = width * 4
    out = bytearray(expected)
    for row in range(height):
        src_start = (height - 1 - row) * stride
        dst_start = row * stride
        out[dst_start : dst_start + stride] = rgba_bytes[src_start : src_start + stride]
    return bytes(out)


def draw_bitmap_label(
    canvas: bytearray,
    img_w: int,
    img_h: int,
    text: str,
    x: int = 8,
    y: int = 8,
    scale: int = 2,
) -> None:
    """Draw a high-contrast pill label onto a top-down RGBA bytearray in-place."""
    label = str(text or "").upper()
    if not label or scale < 1:
        return
    char_w = 5 * scale
    gap = scale
    char_h = 7 * scale
    pad_x = 4 * scale
    pad_y = 3 * scale
    box_w = len(label) * char_w + max(0, len(label) - 1) * gap + 2 * pad_x
    box_h = char_h + 2 * pad_y

    # Semi-opaque dark slate badge background
    bg_rgba = bytes((20, 24, 28, 220))
    for by in range(max(0, y), min(img_h, y + box_h)):
        row_off = by * img_w * 4
        for bx in range(max(0, x), min(img_w, x + box_w)):
            off = row_off + bx * 4
            canvas[off : off + 4] = bg_rgba

    fg_rgba = bytes((242, 245, 248, 255))
    cursor_x = x + pad_x
    base_y = y + pad_y
    for ch in label:
        glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
        for row_idx, bits in enumerate(glyph):
            for col_idx in range(5):
                if (bits >> (4 - col_idx)) & 1:
                    px0 = cursor_x + col_idx * scale
                    py0 = base_y + row_idx * scale
                    for sy in range(scale):
                        py = py0 + sy
                        if not (0 <= py < img_h):
                            continue
                        row_off = py * img_w * 4
                        for sx in range(scale):
                            px = px0 + sx
                            if 0 <= px < img_w:
                                off = row_off + px * 4
                                canvas[off : off + 4] = fg_rgba
        cursor_x += char_w + gap


def compose_rgba_grid(
    tiles: Sequence[Tuple[str, bytes]],
    tile_w: int,
    tile_h: int,
    columns: Optional[int] = None,
    divider: int = 2,
) -> Tuple[int, int, int, int, bytes]:
    """Stitch top-down RGBA tiles into a labeled grid.

    Returns:
        (out_w, out_h, cols, rows, top_down_rgba_bytes)
    """
    if not tiles:
        raise ValueError("At least one tile is required.")
    if tile_w <= 0 or tile_h <= 0:
        raise ValueError(f"tile dimensions must be positive, got {(tile_w, tile_h)}.")
    count = len(tiles)
    cols = columns if columns is not None else math.ceil(math.sqrt(count))
    if cols < 1 or cols > count:
        raise ValueError(f"columns must be between 1 and {count}, got {cols}.")
    rows = math.ceil(count / cols)
    divider = max(0, int(divider))

    out_w = cols * tile_w + max(0, cols - 1) * divider
    out_h = rows * tile_h + max(0, rows - 1) * divider
    canvas = bytearray(bytes((24, 26, 30, 255)) * (out_w * out_h))

    expected_tile_bytes = tile_w * tile_h * 4
    tile_stride = tile_w * 4
    out_stride = out_w * 4
    label_scale = 2 if min(tile_w, tile_h) >= 160 else 1

    for idx, (label, tile_rgba) in enumerate(tiles):
        if len(tile_rgba) != expected_tile_bytes:
            raise ValueError(
                f"Tile '{label}' size mismatch: got {len(tile_rgba)}, expected {expected_tile_bytes}."
            )
        col = idx % cols
        row = idx // cols
        x0 = col * (tile_w + divider)
        y0 = row * (tile_h + divider)
        for ty in range(tile_h):
            src_off = ty * tile_stride
            dst_off = (y0 + ty) * out_stride + x0 * 4
            canvas[dst_off : dst_off + tile_stride] = tile_rgba[src_off : src_off + tile_stride]
        draw_bitmap_label(canvas, out_w, out_h, label, x=x0 + 6, y=y0 + 6, scale=label_scale)

    return out_w, out_h, cols, rows, bytes(canvas)
