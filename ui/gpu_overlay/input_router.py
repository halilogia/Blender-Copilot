"""Input routing, settings editing, and action dispatch for Blender Copilot GPU HUD."""

import threading

import bpy

from core.logging_utils import get_logger
from .menu import digest_turns
from .state import overlay_state

_logger = get_logger("gpu_overlay")


def sync_extras(context) -> bool:
    """Mirror history, task undo count, MCP bridge and model info; True if anything changed."""
    changed = False

    def put(name, value):
        nonlocal changed
        if getattr(overlay_state, name) != value:
            setattr(overlay_state, name, value)
            changed = True

    try:
        props = getattr(context.window_manager, "ai_sidebar", None)
        if props is not None:
            put("history", digest_turns(list(props.timeline)))
            put("plan_title", str(getattr(props, "plan_title", "") or ""))
            running = [t.tool_name for t in props.active_tools if str(t.status).upper() in ("RUNNING", "EXECUTING")]
            put("active_tool_name", running[-1] if running else None)
    except Exception:
        _logger.exception("HUD history sync failed")

    # The connection test finishes on a worker thread; redraw when its result lands.
    test_sig = (overlay_state.settings_test["state"], overlay_state.settings_test["msg"])
    if getattr(overlay_state, "_test_sig", None) != test_sig:
        overlay_state._test_sig = test_sig
        changed = True

    try:
        from ... import get_runtime
        runtime = get_runtime()
        steps = runtime.task_open_steps() if runtime is not None else 0
        put("task_open_steps", steps if not overlay_state.is_processing else 0)
    except Exception:
        _logger.exception("HUD task sync failed")

    try:
        from bridge import control
        from bridge.settings import mask_token
        ctl = control.get_controller()
        if ctl is None:
            mcp = {"available": False, "running": False, "endpoint": "", "token": "", "allow_gated": False}
        else:
            running = bool(ctl.is_running())
            mcp = {
                "available": True,
                "running": running,
                "endpoint": ctl.server.endpoint() if running else "",
                "token": mask_token(ctl.settings.token) if running else "",
                "allow_gated": bool(ctl.settings.allow_gated),
            }
        put("mcp", mcp)
    except Exception:
        _logger.exception("HUD MCP sync failed")

    try:
        from ..preferences import get_addon_package
        from core.logging_utils import get_log_path
        put("log_path", get_log_path())
        prefs = context.preferences.addons[get_addon_package()].preferences
        put("model_label", f"{prefs.model} · {prefs.provider}")
    except (KeyError, AttributeError) as exc:
        # Add-on loaded outside the extension system (tests): no preferences entry to show.
        _logger.debug("HUD model label unavailable: %s", exc)
    return changed


def _prefs(context):
    from ..preferences import get_addon_package
    return context.preferences.addons[get_addon_package()].preferences


def load_settings_snapshot(context) -> bool:
    """Copy the add-on preferences into the HUD; False when the add-on has no preferences entry."""
    try:
        prefs = _prefs(context)
    except (KeyError, AttributeError) as exc:
        _logger.debug("HUD settings unavailable: %s", exc)
        return False
    overlay_state.settings_values = {
        "provider": prefs.provider, "base_url": prefs.base_url, "model": prefs.model,
        "api_key": prefs.api_key, "timeout": int(prefs.timeout_seconds),
    }
    overlay_state.online_access = bool(getattr(bpy.app, "online_access", True))
    return True


def commit_setting(context, field: str, value) -> None:
    """Write one field to the preferences (their update callback saves and re-syncs the provider)."""
    prefs = _prefs(context)
    setattr(prefs, "timeout_seconds" if field == "timeout" else field, value)
    overlay_state.settings_values[field] = value
    overlay_state.settings_test = {"state": "idle", "msg": ""}


def finish_setting_edit(context, apply: bool) -> None:
    editor = overlay_state.settings_editor
    overlay_state.settings_editor = None
    if editor is None or not apply:
        return
    text = editor.text.strip()
    if editor.field == "base_url" and not text:
        return  # an empty URL would only be replaced by the default; keep the old value
    commit_setting(context, editor.field, text)


def edit_setting_key(context, event) -> None:
    """Keyboard handling while a settings field is being typed into."""
    editor = overlay_state.settings_editor
    if event.type == "ESC":
        finish_setting_edit(context, apply=False)
    elif event.type in ("RET", "NUMPAD_ENTER"):
        finish_setting_edit(context, apply=True)
    elif event.type in ("BACKSPACE", "BACK_SPACE"):
        editor.backspace(word=bool(event.ctrl))
    elif event.type == "V" and event.ctrl:
        editor.insert(context.window_manager.clipboard or "")
    elif event.unicode:
        editor.insert(event.unicode)


def start_connection_test(context) -> None:
    """Probe the endpoint on a worker thread so Blender never waits on the network."""
    from .settings import run_connection_test
    v = dict(overlay_state.settings_values)
    online = overlay_state.online_access
    overlay_state.settings_test = {"state": "running", "msg": ""}

    def work():
        try:
            ok, msg = run_connection_test(v["provider"], v["base_url"], v["api_key"],
                                          float(v["timeout"]), online)
        except Exception as exc:  # the probe must report, never raise into the thread machinery
            _logger.warning("HUD connection test crashed: %s", type(exc).__name__)
            ok, msg = False, f"Test failed: {type(exc).__name__}"
        overlay_state.settings_test = {"state": "ok" if ok else "fail", "msg": msg}

    threading.Thread(target=work, name="hud-connection-test", daemon=True).start()


def start_agy_verify(context) -> None:
    """`agy --print ok` on a worker thread; result goes to the settings status line."""
    from agent.agy_cli_provider import verify_login
    overlay_state.settings_test = {"state": "running", "msg": ""}

    def work():
        try:
            state, msg = verify_login()
        except Exception as exc:  # report instead of dying silently in the thread
            _logger.warning("agy verify crashed: %s", type(exc).__name__)
            state, msg = "needs_login", f"Check failed: {type(exc).__name__}"
        overlay_state.settings_test = {"state": "ok" if state == "ok" else "fail", "msg": msg}

    threading.Thread(target=work, name="hud-agy-verify", daemon=True).start()


def dispatch_setting(context, key: str) -> None:
    """Clicks inside the settings drawer."""
    from .settings import FieldEditor, next_provider, step_timeout
    ops = bpy.ops.ai_sidebar
    field = key[len("set:"):]
    editor = overlay_state.settings_editor
    if editor is not None and field != editor.field:
        finish_setting_edit(context, apply=True)
    v = overlay_state.settings_values
    if field == "provider":
        commit_setting(context, "provider", next_provider(v.get("provider", "")))
    elif field in ("base_url", "model", "api_key"):
        overlay_state.settings_editor = FieldEditor(field, str(v.get(field, "")))
    elif field in ("timeout:-", "timeout:+"):
        delta = -15 if field.endswith("-") else 15
        commit_setting(context, "timeout", step_timeout(v.get("timeout", 30), delta))
    elif field == "test":
        start_connection_test(context)
    elif field == "agy_login":
        from agent.agy_cli_provider import launch_login
        ok, msg = launch_login()
        overlay_state.settings_test = {"state": "ok" if ok else "fail", "msg": msg}
    elif field == "agy_verify":
        start_agy_verify(context)
    elif field == "save":
        ops.save_preferences()
        overlay_state.set_toast("Settings saved")
    elif field == "reload":
        ops.reload_preferences()
        load_settings_snapshot(context)
        overlay_state.set_toast("Settings reloaded")
    elif field == "prefs":
        from ..preferences import get_addon_package
        bpy.ops.preferences.addon_show(module=get_addon_package())


def dispatch_action(context, key: str) -> None:
    """Run the existing operator behind a clickable HUD region."""
    ops = bpy.ops.ai_sidebar
    try:
        if key.startswith("set:"):
            dispatch_setting(context, key)
        elif key == "pill:menu":
            overlay_state.toggle_panel("menu")
        elif key == "pill:history":
            overlay_state.toggle_panel("history")
        elif key == "panel_bg":
            pass
        elif key == "task:changes":
            ops.task_changes("INVOKE_DEFAULT")
        elif key == "task:undo":
            ops.task_undo("INVOKE_DEFAULT")
        elif key == "plan:copy":
            ops.copy_plan()
            overlay_state.set_toast("Plan copied")
        elif key == "menu:mcp_toggle":
            if overlay_state.mcp.get("running"):
                ops.mcp_stop()
                overlay_state.set_toast("MCP stopped")
            else:
                ops.mcp_start()
                overlay_state.set_toast("MCP started")
        elif key == "menu:mcp_copy":
            ops.mcp_copy_command()
            overlay_state.set_toast("Command copied")
        elif key == "menu:mcp_gated":
            ops.mcp_toggle_gated()
        elif key == "menu:clear":
            ops.clear_history()
            overlay_state.last_prompt_text = ""
            overlay_state.last_response_text = ""
            overlay_state.streaming_response_text = ""
            overlay_state.task_plan = None
            overlay_state.history = []
            overlay_state.panel = None
            overlay_state.set_toast("History cleared")
        elif key == "menu:logpath":
            ops.copy_diagnostic_log_path()
            overlay_state.set_toast("Log path copied")
        elif key == "menu:updates":
            ops.check_updates()
            from .. import operators
            overlay_state.set_toast(operators.get_last_update_message() or "Update check done", 5.0)
        elif key == "menu:settings":
            if load_settings_snapshot(context):
                overlay_state.settings_test = {"state": "idle", "msg": ""}
                overlay_state.panel = "settings"
            else:
                overlay_state.set_toast("Settings unavailable: add-on not installed")
        elif key.startswith("hist:copy:"):
            ops.copy_turn_response(turn_id=key[len("hist:copy:"):])
            overlay_state.set_toast("Response copied")
        elif key.startswith("hist:tool:"):
            turn_id, idx = key[len("hist:tool:"):].rsplit(":", 1)
            turn = next((t for t in overlay_state.history if t["turn_id"] == turn_id), None)
            tool = turn["tools"][int(idx)] if turn else None
            if tool:
                ops.copy_tool_details(
                    tool_name=tool["tool_name"], status=tool["status"], summary=tool["summary"]
                )
                overlay_state.set_toast("Tool copied")
    except Exception as exc:
        _logger.exception("HUD action failed: %s", key)
        overlay_state.set_toast(f"Failed: {str(exc).splitlines()[0][:48]}")
