"""High-performance 2D GPU drawing functions for Blender AI Viewport Overlay."""

import bpy
import gpu

from core.logging_utils import get_logger
from .panels import draw_history_panel, draw_menu_panel, draw_settings_panel
from .primitives import (
    build_rounded_rect_tris,
    draw_button,
    draw_panel_frame,
    draw_rounded_rect,
    draw_rounded_shadow,
    draw_text,
    fit_text,
    get_uniform_shader,
    text_width,
    wrap_text,
)
from .state import overlay_state
from .theme import (
    ACCENT, ACCENT_HOVER, ACCENT_INK, BORDER, CTRL, CTRL_HOVER, DANGER, DANGER_FILL, OK,
    OK_FILL, SURFACE, SURFACE_2, TEXT, TEXT_DIM, TEXT_FAINT, WARN,
)
from ..text_formatting import format_tool_status_icon

_logger = get_logger("gpu_overlay")

__all__ = [
    "build_rounded_rect_tris",
    "draw_button",
    "draw_history_panel",
    "draw_menu_panel",
    "draw_overlay_hud",
    "draw_panel_frame",
    "draw_rounded_rect",
    "draw_rounded_shadow",
    "draw_settings_panel",
    "draw_text",
    "fit_text",
    "get_uniform_shader",
    "text_width",
    "wrap_text",
]


def draw_overlay_hud(context) -> None:
    """Primary Viewport draw callback rendering the floating Blender Copilot HUD."""
    if not overlay_state.is_open:
        return

    region = context.region
    if not region:
        return

    reg_w = region.width
    reg_h = region.height

    # Responsive dimensions. The input grows vertically when a prompt wraps;
    # this keeps long prompts readable instead of drawing them beyond the HUD.
    bar_w = min(680.0, max(460.0, reg_w - 60.0))
    input_w = bar_w - 180.0
    prompt = overlay_state.prompt_text
    prompt_lines = wrap_text(prompt, input_w - 4.0, 14) if prompt else [""]
    input_line_count = max(1, len(prompt_lines))
    bar_h = 74.0 + max(0, input_line_count - 1) * 16.0
    bar_x = (reg_w - bar_w) / 2.0
    bar_y = 42.0
    corner_r = 18.0

    overlay_state.bar_rect = (bar_x, bar_y, bar_w, bar_h)
    overlay_state.response_copy_btn_rect = (0.0, 0.0, 0.0, 0.0)
    overlay_state.buttons = {}

    # Enable alpha blending
    gpu.state.blend_set("ALPHA")
    try:
        _draw_overlay_hud_body(context, reg_w, reg_h)
    except Exception:
        _logger.exception("HUD draw failed")
    finally:
        # Restore default blend state
        gpu.state.blend_set("NONE")


def _draw_overlay_hud_body(context, reg_w: float, reg_h: float) -> None:

    # 1. Outer Drop Shadow
    draw_rounded_shadow(bar_x, bar_y, bar_w, bar_h, corner_r, shadow_size=16.0)

    # 2. Main Background Container & Thin Border
    draw_rounded_rect(bar_x - 1, bar_y - 1, bar_w + 2, bar_h + 2, corner_r + 1, BORDER)
    draw_rounded_rect(bar_x, bar_y, bar_w, bar_h, corner_r, SURFACE)

    # -------------------------------------------------------------------------
    # 3. Upper Row: Prompt Input & Sparkle Icon
    # -------------------------------------------------------------------------
    sparkle_x = bar_x + 18.0
    sparkle_y = bar_y + bar_h - 28.0
    # Sparkle icon
    draw_text("✦", sparkle_x, sparkle_y, size=15, color=ACCENT)

    input_x = sparkle_x + 22.0
    input_y = sparkle_y
    input_h = input_line_count * 16.0 + 8.0
    overlay_state.input_rect = (input_x, input_y - input_h + 4.0, input_w, input_h)

    # Display prompt or placeholder
    if prompt:
        # Draw user typed text
        text_y = input_y
        for line in prompt_lines:
            draw_text(line, input_x, text_y, size=14, color=TEXT)
            text_y -= 16.0

        # Cursor line calculation uses the same wrapping rules as the prompt.
        prefix_lines = wrap_text(prompt[:overlay_state.cursor_pos], input_w - 4.0, 14)
        cursor_line = prefix_lines[-1] if prefix_lines else ""
        cursor_line_index = max(0, len(prefix_lines) - 1)
        cur_offset = text_width(cursor_line, 14)
        if overlay_state.cursor_visible:
            cur_x = input_x + cur_offset + 1.0
            cur_y = input_y - cursor_line_index * 16.0 - 2.0
            draw_rounded_rect(cur_x, cur_y, 2.0, 16.0, 1.0, ACCENT)
    else:
        # Placeholder
        draw_text("Ask Blender…", input_x, input_y, size=13, color=TEXT_FAINT)
        if overlay_state.cursor_visible:
            draw_rounded_rect(input_x, input_y - 2.0, 2.0, 16.0, 1.0, ACCENT)

    # -------------------------------------------------------------------------
    # 4. Action Button (right side)
    # -------------------------------------------------------------------------
    btn_w = 110.0
    btn_h = 44.0
    btn_x = bar_x + bar_w - btn_w - 14.0
    btn_y = bar_y + (bar_h - btn_h) / 2.0
    btn_r = 14.0

    is_processing = overlay_state.is_processing
    if not is_processing:
        overlay_state.send_btn_rect = (btn_x, btn_y, btn_w, btn_h)
        overlay_state.cancel_btn_rect = (0, 0, 0, 0)
        btn_hover = overlay_state.hover_element == "send"
        can_send = bool(overlay_state.prompt_text.strip())  # an empty prompt sends nothing: show it as idle
        if can_send:
            btn_color, ink = (ACCENT_HOVER if btn_hover else ACCENT), ACCENT_INK
        else:
            btn_color, ink = CTRL, TEXT_FAINT
        draw_rounded_rect(btn_x, btn_y, btn_w, btn_h, btn_r, btn_color)
        text_w = text_width("Send", 12)
        draw_text("Send", btn_x + (btn_w - text_w) / 2.0, btn_y + 15.0, size=12, color=ink)
    else:
        overlay_state.cancel_btn_rect = (btn_x, btn_y, btn_w, btn_h)
        overlay_state.send_btn_rect = (0, 0, 0, 0)
        btn_hover = overlay_state.hover_element == "cancel"
        draw_rounded_rect(btn_x, btn_y, btn_w, btn_h, btn_r, DANGER if btn_hover else DANGER_FILL)
        text_w = text_width("Stop", 12)
        draw_text("Stop", btn_x + (btn_w - text_w) / 2.0, btn_y + 15.0, size=12,
                  color=ACCENT_INK if btn_hover else DANGER)

    # -------------------------------------------------------------------------
    # 5. Bottom Row: pills
    # -------------------------------------------------------------------------
    pill_y = bar_y + 12.0
    pill_h = 22.0
    pill_r = 6.0

    # Pills: History and Menu toggles (clickable), then the status / toast pill.
    send_left = bar_x + bar_w - 110.0 - 14.0 - 10.0
    pill_x = sparkle_x

    hist_n = len(overlay_state.history)
    hist_label = f"History {hist_n}" if hist_n else "History"
    hist_w = text_width(hist_label, 10) + 20.0
    draw_button("pill:history", pill_x, pill_y, hist_w, pill_h, hist_label,
                accent=ACCENT if overlay_state.panel == "history" else TEXT_DIM)
    pill_x += hist_w + 8.0

    menu_w = text_width("Menu", 10) + 20.0
    draw_button("pill:menu", pill_x, pill_y, menu_w, pill_h, "Menu",
                accent=ACCENT if overlay_state.panel == "menu" else TEXT_DIM)
    pill_x += menu_w + 8.0

    toast = overlay_state.active_toast()
    status_label = f"✓ {toast}" if toast else f"● {overlay_state.status_text}"
    status_label = fit_text(status_label, max(60.0, send_left - pill_x - 18.0), 10)
    p2_w = text_width(status_label, 10) + 18.0
    draw_rounded_rect(pill_x, pill_y, p2_w, pill_h, pill_r, CTRL)
    status = str(overlay_state.status_text)
    if status == "ERROR":
        status_col = DANGER
    elif is_processing or status == "PENDING_APPROVAL":
        status_col = WARN
    else:
        status_col = OK
    draw_text(status_label, pill_x + 8.0, pill_y + 6.0, size=10, color=status_col)
    pill_x += p2_w + 8.0

    hint_w = text_width("Esc to close", 10) + 20.0
    if pill_x + hint_w <= send_left:
        draw_rounded_rect(pill_x, pill_y, hint_w, pill_h, pill_r, CTRL)
        draw_text("Esc to close", pill_x + 10.0, pill_y + 6.0, size=10, color=TEXT_FAINT)

    # -------------------------------------------------------------------------
    # 6. Conversation drawers: submitted user turn, then approval/response
    # -------------------------------------------------------------------------
    content_y = bar_y + bar_h + 10.0
    if overlay_state.panel in ("menu", "history", "settings"):
        # A drawer replaces the conversation cards; the approval card below still shows.
        if overlay_state.panel == "menu":
            panel_h = draw_menu_panel(bar_x, content_y, bar_w)
        elif overlay_state.panel == "settings":
            panel_h = draw_settings_panel(bar_x, content_y, bar_w)
        else:
            panel_h = draw_history_panel(bar_x, content_y, bar_w)
        content_y += panel_h + 8.0
        show_conversation = False
    else:
        show_conversation = True
    if show_conversation and overlay_state.last_prompt_text:
        user_lines = wrap_text(overlay_state.last_prompt_text, bar_w - 36.0, 11)
        user_lines = user_lines[:2]
        user_h = 42.0 + len(user_lines) * 16.0
        user_x = bar_x
        user_y = content_y
        overlay_state.buttons["card:prompt"] = (user_x, user_y, bar_w, user_h)  # click sink
        draw_rounded_shadow(user_x, user_y, bar_w, user_h, 14.0, shadow_size=10.0)
        draw_rounded_rect(user_x, user_y, bar_w, user_h, 14.0, SURFACE_2)
        draw_text("You", user_x + 16.0, user_y + user_h - 20.0, size=11, color=TEXT_DIM)
        user_text_y = user_y + user_h - 38.0
        for line in user_lines:
            draw_text(line, user_x + 16.0, user_text_y, size=11, color=TEXT)
            user_text_y -= 16.0
        content_y = user_y + user_h + 8.0

    # FIFO user prompts waiting behind the active turn. This is deliberately
    # separate from the active user card and the agent's task checklist.
    queued_prompts = list(getattr(overlay_state, "queued_prompts", []))
    if show_conversation and queued_prompts:
        shown = queued_prompts[:6]
        queue_h = 42.0 + len(shown) * 18.0
        queue_x = bar_x
        queue_y = content_y
        overlay_state.buttons["card:queue"] = (queue_x, queue_y, bar_w, queue_h)  # click sink
        draw_rounded_shadow(queue_x, queue_y, bar_w, queue_h, 14.0, shadow_size=10.0)
        draw_rounded_rect(queue_x, queue_y, bar_w, queue_h, 14.0, SURFACE_2)
        draw_text(
            f"Queued · {len(queued_prompts)} waiting",
            queue_x + 16.0,
            queue_y + queue_h - 22.0,
            size=11,
            color=TEXT,
        )
        queue_line_y = queue_y + queue_h - 40.0
        for item in shown:
            label = str(item.get("prompt", "Queued prompt")).replace("\n", " ")[:88]
            draw_text("○", queue_x + 16.0, queue_line_y, size=11, color=TEXT_FAINT)
            draw_text(label, queue_x + 34.0, queue_line_y, size=10, color=TEXT)
            queue_line_y -= 18.0
        if len(queued_prompts) > len(shown):
            draw_text(
                f"+ {len(queued_prompts) - len(shown)} more",
                queue_x + 34.0,
                queue_line_y,
                size=10,
                color=TEXT_DIM,
            )
        content_y = queue_y + queue_h + 8.0

    # OpenCode-style task checklist.  This is deliberately separate from the
    # approval card: approval answers "may I run it?", while this answers
    # "what happened to each step?".
    if show_conversation and overlay_state.task_plan and not overlay_state.pending_approval:
        task = overlay_state.task_plan
        steps = list(task.get("steps", []))[:7]
        completed = int(task.get("steps_completed", 0) or 0)
        total = int(task.get("steps_total", len(steps)) or len(steps))
        task_h = 54.0 + len(steps) * 18.0
        task_x = bar_x
        task_y = content_y
        overlay_state.buttons["card:tasks"] = (task_x, task_y, bar_w, task_h)  # click sink
        draw_rounded_shadow(task_x, task_y, bar_w, task_h, 14.0, shadow_size=10.0)
        draw_rounded_rect(task_x, task_y, bar_w, task_h, 14.0, SURFACE_2)
        draw_text(
            f"Tasks · {completed}/{total} completed",
            task_x + 16.0,
            task_y + task_h - 22.0,
            size=11,
            color=TEXT,
        )
        if overlay_state.plan_title:
            copy_plan_w = 78.0
            draw_button("plan:copy", task_x + bar_w - copy_plan_w - 14.0, task_y + task_h - 32.0, copy_plan_w, 22.0,
                        "Copy plan")
        task_line_y = task_y + task_h - 42.0
        for item in steps:
            step_status = str(item.get("status", "PENDING")).upper()
            if step_status == "COMPLETED":
                marker, marker_color = "✓", OK
            elif step_status == "FAILED":
                marker, marker_color = "✕", DANGER
            elif step_status == "RUNNING":
                marker, marker_color = "●", WARN
            else:
                marker, marker_color = "○", TEXT_FAINT
            label = item.get("description") or item.get("tool_name", "Task")
            draw_text(marker, task_x + 16.0, task_line_y, size=11, color=marker_color)
            draw_text(str(label)[:88], task_x + 34.0, task_line_y, size=10, color=TEXT)
            task_line_y -= 18.0
        content_y = task_y + task_h + 8.0

    # -------------------------------------------------------------------------
    # 7. Upper Drawer: Approval Card (High Priority) OR Response Drawer
    # -------------------------------------------------------------------------
    if overlay_state.pending_approval:
        # Approval Card takes visual precedence over regular response drawer
        appr = overlay_state.pending_approval
        card_w = bar_w
        is_plan = appr.get("kind") == "plan"
        shown_steps = appr.get("steps_shown", []) if is_plan else []
        card_h = 142.0 + min(len(shown_steps), 5) * 18.0 if is_plan else 106.0
        card_x = bar_x
        card_y = content_y
        corner_r = 16.0

        overlay_state.approval_card_rect = (card_x, card_y, card_w, card_h)

        # 1. Drop shadow & glowing warning border
        draw_rounded_shadow(card_x, card_y, card_w, card_h, corner_r, shadow_size=14.0)
        draw_rounded_rect(card_x - 1.5, card_y - 1.5, card_w + 3.0, card_h + 3.0, corner_r + 1.0, WARN)
        draw_rounded_rect(card_x, card_y, card_w, card_h, corner_r, SURFACE)

        # 2. Header row
        header = "Plan ready" if is_plan else "Confirm action"
        header_color = ACCENT if is_plan else WARN
        draw_text(header, card_x + 18.0, card_y + card_h - 24.0, size=12, color=header_color)
        appr_id = appr.get("approval_id", "")
        if appr_id:
            draw_text(appr_id, card_x + card_w - 110.0, card_y + card_h - 22.0, size=10, color=TEXT_FAINT)

        # 3. Middle row: Action Description & Risk Badge
        desc = appr.get("description", "Execute action")
        draw_text(desc, card_x + 18.0, card_y + card_h - 48.0, size=14, color=TEXT)

        if is_plan:
            step_y = card_y + card_h - 75.0
            for step in shown_steps[:5]:
                tool_name = step.get("tool_name", "tool")
                step_desc = step.get("description", "")
                label = f"✓ {tool_name}: {step_desc}" if step_desc else f"✓ {tool_name}"
                draw_text(label, card_x + 22.0, step_y, size=11, color=TEXT_DIM)
                step_y -= 18.0
            hidden_count = int(appr.get("hidden_count", 0) or 0)
            if hidden_count:
                draw_text(f"+ {hidden_count} more step(s)", card_x + 22.0, step_y, size=10, color=TEXT_DIM)

        risk = str(appr.get("risk_level", "MEDIUM")).upper()
        risk_text = f"Risk: {risk}"
        draw_rounded_rect(card_x + card_w - 120.0, card_y + card_h - 52.0, 102.0, 20.0, 5.0, SURFACE_2)
        draw_text(risk_text, card_x + card_w - 112.0, card_y + card_h - 46.0, size=10, color=WARN)

        # 4. Bottom row: Reject and Approve Buttons
        btn_h = 32.0
        btn_y = card_y + 12.0

        # Reject Button (Muted Dark Red)
        r_w = 115.0
        r_x = card_x + 18.0
        overlay_state.reject_btn_rect = (r_x, btn_y, r_w, btn_h)
        r_hover = overlay_state.hover_element == "reject"
        r_col = DANGER_FILL if r_hover else DANGER_FILL
        draw_rounded_rect(r_x - 1, btn_y - 1, r_w + 2, btn_h + 2, 8.0, DANGER)
        draw_rounded_rect(r_x, btn_y, r_w, btn_h, 7.0, r_col)
        draw_text("Reject  N", r_x + 16.0, btn_y + 10.0, size=11, color=DANGER)

        # Approve Button (Muted Dark Emerald Green with Crisp Border)
        a_w = 125.0
        a_x = card_x + card_w - a_w - 18.0
        overlay_state.approve_btn_rect = (a_x, btn_y, a_w, btn_h)
        a_hover = overlay_state.hover_element == "approve"
        a_col = OK_FILL if a_hover else OK_FILL
        draw_rounded_rect(a_x - 1, btn_y - 1, a_w + 2, btn_h + 2, 8.0, OK)
        draw_rounded_rect(a_x, btn_y, a_w, btn_h, 7.0, a_col)
        draw_text("Approve  Y", a_x + 16.0, btn_y + 10.0, size=11, color=OK)

    else:
        # Reset approval rects
        overlay_state.approval_card_rect = (0.0, 0.0, 0.0, 0.0)
        overlay_state.reject_btn_rect = (0.0, 0.0, 0.0, 0.0)
        overlay_state.approve_btn_rect = (0.0, 0.0, 0.0, 0.0)

        # Regular Response Drawer (If AI is thinking or has a response)
        overlay_state.response_copy_btn_rect = (0.0, 0.0, 0.0, 0.0)
        if show_conversation and (is_processing or overlay_state.last_response_text or overlay_state.streaming_response_text or overlay_state.active_tool_name):
            resp_text = overlay_state.streaming_response_text or overlay_state.last_response_text
            if is_processing and overlay_state.active_tool_name:
                resp_text = f"Running tool: {overlay_state.active_tool_name}..."
            elif is_processing and not resp_text:
                resp_text = "AI Thinking..."

            if resp_text:
                drawer_w = bar_w
                body_lines = wrap_text(resp_text, drawer_w - 36.0, 12)
                max_lines = max(1, min(len(body_lines), 10))
                drawer_h = 58.0 + max_lines * 18.0
                drawer_x = bar_x
                drawer_y = content_y
                overlay_state.buttons["card:response"] = (drawer_x, drawer_y, drawer_w, drawer_h)  # click sink
                # Long answers scroll with the wheel; while streaming the view follows the newest lines.
                max_scroll = max(0, len(body_lines) - max_lines)
                overlay_state.response_max_scroll = max_scroll
                first = max_scroll if is_processing and not overlay_state.response_scroll else min(overlay_state.response_scroll, max_scroll)

                # Drawer shadow & background
                draw_rounded_shadow(drawer_x, drawer_y, drawer_w, drawer_h, corner_r, shadow_size=12.0)
                draw_rounded_rect(drawer_x - 1, drawer_y - 1, drawer_w + 2, drawer_h + 2, corner_r + 1, BORDER)
                draw_rounded_rect(drawer_x, drawer_y, drawer_w, drawer_h, corner_r, SURFACE)

                # Header
                draw_text("Copilot", drawer_x + 16.0, drawer_y + drawer_h - 22.0, size=11, color=ACCENT)

                # Copy action for the complete response text.
                copy_w = 60.0
                copy_h = 22.0
                copy_x = drawer_x + drawer_w - copy_w - 14.0
                copy_y = drawer_y + drawer_h - copy_h - 10.0
                draw_button("copy_response", copy_x, copy_y, copy_w, copy_h, "Copy")
                if max_scroll:
                    pos = f"{first + 1}-{first + max_lines} / {len(body_lines)}"
                    draw_text(pos, drawer_x + 80.0, drawer_y + drawer_h - 22.0, size=10, color=TEXT_FAINT)

                # What the finished AI task changed, and one undo for all of it.
                steps = overlay_state.task_open_steps
                if steps > 0 and not is_processing:
                    undo_w, chg_w = 96.0, 94.0
                    undo_x = copy_x - undo_w - 8.0
                    draw_button("task:undo", undo_x, copy_y, undo_w, copy_h, f"Undo task ({steps})",
                                accent=WARN)
                    draw_button("task:changes", undo_x - chg_w - 8.0, copy_y, chg_w, copy_h, "What changed?")

                # Body text wraps into multiple lines instead of being truncated.
                body_y = drawer_y + drawer_h - 48.0
                for line in body_lines[first:first + max_lines]:
                    draw_text(line, drawer_x + 16.0, body_y, size=12, color=TEXT)
                    body_y -= 18.0
