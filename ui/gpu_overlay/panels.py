"""Drawer panel renderers (menu, settings, history) for Blender Copilot HUD."""

from .menu import mcp_summary, menu_items
from .primitives import (
    draw_button,
    draw_panel_frame,
    draw_rounded_rect,
    draw_text,
    fit_text,
    text_width,
    wrap_text,
)
from .settings import LABELS, display_value, online_status, provider_note, visible_fields
from .state import overlay_state
from .theme import (
    ACCENT,
    CTRL,
    CTRL_HOVER,
    DANGER,
    OK,
    RADIUS_CTRL,
    SURFACE_2,
    TEXT,
    TEXT_DIM,
    TEXT_FAINT,
    WARN,
)
from ..text_formatting import format_tool_status_icon


def draw_menu_panel(x: float, y: float, w: float) -> float:
    """Menu drawer: MCP bridge, task undo, history clear, diagnostics, settings. Returns its height."""
    items = menu_items(overlay_state.mcp, overlay_state.task_open_steps)
    rows = (len(items) + 1) // 2
    btn_h, gap = 28.0, 8.0
    h = 18.0 + 22.0 + 22.0 + rows * (btn_h + gap) + 24.0
    draw_panel_frame(x, y, w, h)

    top = y + h
    draw_text("Menu", x + 18.0, top - 28.0, size=12, color=ACCENT)
    if overlay_state.model_label:
        label = fit_text(overlay_state.model_label, w * 0.55, 10)
        draw_text(label, x + w - 18.0 - text_width(label, 10), top - 27.0, size=10, color=TEXT_FAINT)
    running = overlay_state.mcp.get("running")
    dot = OK if running else TEXT_FAINT
    draw_text("●", x + 18.0, top - 50.0, size=10, color=dot)
    draw_text(fit_text(mcp_summary(overlay_state.mcp), w - 56.0, 10), x + 34.0, top - 50.0, size=10,
              color=TEXT_DIM)

    col_w = (w - 36.0 - gap) / 2.0
    row_top = top - 60.0
    for idx, (key, label) in enumerate(items):
        col, row = idx % 2, idx // 2
        bx = x + 18.0 + col * (col_w + gap)
        by = row_top - (row + 1) * (btn_h + gap) + gap
        accent = WARN if key == "task:undo" else None
        draw_button(key, bx, by, col_w, btn_h, label, size=11, accent=accent)

    if overlay_state.log_path:
        draw_text(fit_text("Log: " + overlay_state.log_path, w - 36.0, 9), x + 18.0, y + 10.0, size=9,
                  color=TEXT_FAINT)
    return h


def draw_settings_panel(x: float, y: float, w: float) -> float:
    """Settings drawer: provider, URL, model, masked API key, timeout, network status, test. Returns height."""
    values = overlay_state.settings_values
    provider = values.get("provider", "openai_compatible")
    fields = visible_fields(provider)
    row_h, row_gap, pad = 28.0, 6.0, 18.0
    note = provider_note(provider, values.get("model", ""))
    h = 44.0 + len(fields) * (row_h + row_gap) + 44.0 + (16.0 if note else 0.0) + 40.0 + (36.0 if provider == "agy_cli" else 0.0)
    draw_panel_frame(x, y, w, h)

    top = y + h
    draw_text("Settings", x + pad, top - 28.0, size=12, color=ACCENT)
    hint = "Enter applies · Esc cancels" if overlay_state.settings_editor else "Click a field to edit"
    draw_text(hint, x + w - pad - text_width(hint, 10), top - 27.0, size=10, color=TEXT_FAINT)

    label_w = 74.0
    box_x = x + pad + label_w
    box_w = w - 2 * pad - label_w
    cursor = top - 40.0
    editor = overlay_state.settings_editor
    for field in fields:
        by = cursor - row_h
        draw_text(LABELS[field], x + pad, by + 9.0, size=10, color=TEXT_DIM)
        editing = editor is not None and editor.field == field
        if field == "timeout":
            step_w = 28.0
            val_w = box_w - 2 * (step_w + 4.0)
            draw_button("set:timeout:-", box_x, by, step_w, row_h, "−", size=13)
            draw_rounded_rect(box_x + step_w + 4.0, by, val_w, row_h, RADIUS_CTRL, CTRL)
            label = display_value(field, values, None)
            draw_text(label, box_x + step_w + 4.0 + (val_w - text_width(label, 11)) / 2.0, by + 9.0, size=11, color=TEXT)
            draw_button("set:timeout:+", box_x + box_w - step_w, by, step_w, row_h, "+", size=13)
        else:
            overlay_state.buttons["set:" + field] = (box_x, by, box_w, row_h)
            hover = overlay_state.hover_element == "set:" + field
            if editing:
                draw_rounded_rect(box_x - 1, by - 1, box_w + 2, row_h + 2, RADIUS_CTRL + 1, ACCENT)
                draw_rounded_rect(box_x, by, box_w, row_h, RADIUS_CTRL, SURFACE_2)
            else:
                draw_rounded_rect(box_x, by, box_w, row_h, RADIUS_CTRL, CTRL_HOVER if hover else CTRL)
            text = display_value(field, values, editor)
            muted = field == "api_key" and not editing and text == "not set"
            shown = fit_text(text, box_w - 24.0, 11)
            if editing and overlay_state.cursor_visible:
                shown += "▏"
            suffix = "  ›" if field == "provider" else ""
            draw_text(shown + suffix, box_x + 10.0, by + 9.0, size=11, color=TEXT_FAINT if muted else TEXT)
        cursor = by - row_gap

    level, status = online_status(provider, values.get("base_url", ""), overlay_state.online_access)
    dot = {"ok": OK, "warn": WARN, "info": TEXT_FAINT}[level]
    draw_text("●", x + pad, cursor - 14.0, size=10, color=dot)
    draw_text(fit_text(status, w - 2 * pad - 16.0, 10), x + pad + 16.0, cursor - 14.0, size=10,
              color=WARN if level == "warn" else TEXT_DIM)
    test = overlay_state.settings_test
    if test["state"] != "idle":
        col = {"running": TEXT_DIM, "ok": OK, "fail": DANGER}[test["state"]]
        msg = "Testing…" if test["state"] == "running" else test["msg"]
        draw_text(fit_text(msg, w - 2 * pad - 16.0, 10), x + pad + 16.0, cursor - 30.0, size=10, color=col)
    if note:
        draw_text(note, x + pad, cursor - 46.0, size=10, color=TEXT_FAINT)

    if provider == "agy_cli":
        half = (w - 2 * pad - 8.0) / 2.0
        draw_button("set:agy_login", x + pad, y + 42.0, half, 26.0, "Sign in with Google", size=10)
        draw_button("set:agy_verify", x + pad + half + 8.0, y + 42.0, half, 26.0, "Verify sign-in", size=10)
    btn_w = (w - 2 * pad - 3 * 8.0) / 4.0
    for idx, (key, label) in enumerate((("set:test", "Test connection"), ("set:save", "Save"),
                                        ("set:reload", "Reload"), ("set:prefs", "Blender prefs"))):
        draw_button(key, x + pad + idx * (btn_w + 8.0), y + 10.0, btn_w, 26.0, label, size=10,
                    accent=ACCENT if key == "set:test" else None)
    return h


def draw_history_panel(x: float, y: float, w: float) -> float:
    """History drawer: last conversation turns, response copy and per-tool copy chips. Returns height."""
    turns = overlay_state.history[-3:]
    pad = 18.0
    blocks = []
    for turn in turns:
        body = turn["error"] or turn["response"]
        lines = wrap_text(body, w - 2 * pad, 10)[:2] if body else []
        chips_h = 26.0 if turn["tools"] else 0.0
        blocks.append((turn, lines, 8.0 + 18.0 + len(lines) * 14.0 + chips_h + 6.0))
    content_h = sum(b[2] for b in blocks) if blocks else 26.0
    h = 40.0 + content_h + 6.0
    draw_panel_frame(x, y, w, h)

    top = y + h
    total = len(overlay_state.history)
    draw_text("History" + (f" · {total}" if total else ""), x + pad, top - 28.0, size=12, color=ACCENT)
    if not blocks:
        draw_text("No conversation yet.", x + pad, top - 56.0, size=11, color=TEXT_FAINT)
        return h

    cursor = top - 40.0
    for turn, lines, bh in blocks:
        block_top = cursor
        draw_text("You", x + pad, block_top - 22.0, size=10, color=TEXT_DIM)
        copy_w = 52.0
        has_copy = bool(turn["response"])
        prompt_w = w - 2 * pad - 34.0 - (copy_w + 8.0 if has_copy else 0.0)
        draw_text(fit_text(turn["prompt"], prompt_w, 11), x + pad + 34.0, block_top - 22.0, size=11,
                  color=TEXT)
        if has_copy:
            draw_button("hist:copy:" + turn["turn_id"], x + w - pad - copy_w, block_top - 26.0, copy_w, 20.0, "Copy")
        ly = block_top - 40.0
        err = bool(turn["error"])
        for line in lines:
            draw_text(line, x + pad, ly, size=10,
                      color=DANGER if err else TEXT_DIM)
            ly -= 14.0
        if turn["tools"]:
            chip_x = x + pad
            chip_y = block_top - bh + 6.0
            shown = 0
            for t_idx, tool in enumerate(turn["tools"]):
                label = f"{format_tool_status_icon(tool['status'])} {tool['tool_name']}"
                cw = min(text_width(label, 10) + 16.0, 170.0)
                remaining = len(turn["tools"]) - t_idx
                if chip_x + cw > x + w - pad - (44.0 if remaining > 1 else 0.0):
                    break
                draw_button(f"hist:tool:{turn['turn_id']}:{t_idx}", chip_x, chip_y, cw, 20.0, label)
                chip_x += cw + 6.0
                shown += 1
            if shown < len(turn["tools"]):
                draw_text(f"+{len(turn['tools']) - shown}", chip_x + 2.0, chip_y + 5.0, size=10,
                          color=TEXT_DIM)
        cursor -= bh
    return h
