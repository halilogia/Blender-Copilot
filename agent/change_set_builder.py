"""ChangeSet builders for mapping mutation tool results into verification contracts.

Zero Blender (bpy) dependencies. Pure Python standard library only.
"""

from typing import Any, Dict, List, Optional

from core.change_set import ChangeSet
from agent.memory import MUTATION_TOOLS


def _normalize_rgba(raw: Any) -> Any:
    """Normalize a 3- or 4-channel color sequence into clamped [0.0, 1.0] RGBA."""
    if isinstance(raw, (list, tuple)):
        if len(raw) == 3:
            return [
                max(0.0, min(1.0, float(raw[0]))),
                max(0.0, min(1.0, float(raw[1]))),
                max(0.0, min(1.0, float(raw[2]))),
                1.0,
            ]
        if len(raw) == 4:
            return [max(0.0, min(1.0, float(v))) for v in raw]
        return list(raw)
    return None


def _clamp_unit_float(val: Any) -> Any:
    try:
        return max(0.0, min(1.0, float(val)))
    except (ValueError, TypeError):
        return val


def build_change_set_from_result(
    tool_name: str,
    arguments: Dict[str, Any],
    result_data: Dict[str, Any],
) -> Optional[ChangeSet]:
    """Construct an M5 ChangeSet from a mutation tool invocation and execution result.

    Derives expected values strictly from tool arguments and operation semantics,
    and extracts actual values from the standardized mutation result snapshot.

    Args:
        tool_name: The name of the executed tool (e.g. 'create_primitive').
        arguments: The arguments dictionary passed to the tool call.
        result_data: The data dictionary returned in ToolResult.data.

    Returns:
        ChangeSet if tool is a verifiable mutation tool, else None.
    """
    if not isinstance(arguments, dict):
        arguments = {}
    if not isinstance(result_data, dict):
        result_data = {}

    name = str(tool_name).strip().lower()

    if name == "create_primitive":
        target_name = str(
            result_data.get("object_name")
            or arguments.get("name")
            or arguments.get("primitive_type")
            or "Primitive"
        )
        expected_after: Dict[str, Any] = {
            "exists": True,
            "primitive_type": str(arguments.get("primitive_type", "")).upper(),
        }
        for prop in ("location", "rotation", "scale"):
            if prop in arguments and arguments[prop] is not None:
                expected_after[prop] = arguments[prop]

        return ChangeSet(
            operation="create",
            target_name=target_name,
            before=None,
            expected_after=expected_after,
            actual_after=dict(result_data),
        )

    elif name == "create_camera":
        target_name = str(
            result_data.get("object_name")
            or arguments.get("name")
            or "Camera"
        )
        expected_after: Dict[str, Any] = {
            "exists": True,
            "type": "CAMERA",
        }
        for prop in ("location", "rotation"):
            if prop in arguments and arguments[prop] is not None:
                expected_after[prop] = arguments[prop]
        if "lens" in arguments and arguments["lens"] is not None:
            expected_after["lens"] = float(arguments["lens"])
        if "make_active" in arguments and arguments["make_active"] is not None:
            expected_after["is_active_camera"] = bool(arguments["make_active"])
        elif arguments.get("make_active") is None:
            expected_after["is_active_camera"] = True

        return ChangeSet(
            operation="create_camera",
            target_name=target_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(result_data),
        )

    elif name == "create_light":
        target_name = str(
            result_data.get("object_name")
            or arguments.get("name")
            or "Light"
        )
        expected_after: Dict[str, Any] = {
            "exists": True,
            "type": "LIGHT",
        }
        if "light_type" in arguments and arguments["light_type"] is not None:
            expected_after["light_type"] = str(arguments["light_type"]).upper()
        elif "light_type" not in arguments and result_data.get("created", False):
            expected_after["light_type"] = "POINT"

        for prop in ("location", "rotation"):
            if prop in arguments and arguments[prop] is not None:
                expected_after[prop] = arguments[prop]

        if "energy" in arguments and arguments["energy"] is not None:
            expected_after["energy"] = float(arguments["energy"])

        if "color" in arguments and arguments["color"] is not None:
            raw_c = arguments["color"]
            if isinstance(raw_c, (list, tuple)) and len(raw_c) == 3:
                expected_after["color"] = [max(0.0, min(1.0, float(v))) for v in raw_c]

        return ChangeSet(
            operation="create_light",
            target_name=target_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(result_data),
        )

    elif name == "set_shading":
        target_name = str(
            result_data.get("object_name")
            or arguments.get("name")
            or "Unknown"
        )
        expected_after: Dict[str, Any] = {
            "exists": True,
            "shading": str(arguments.get("shading", "")).upper(),
        }
        return ChangeSet(
            operation="set_shading",
            target_name=target_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(result_data),
        )

    elif name == "add_modifier":
        target_name = str(
            result_data.get("object_name")
            or arguments.get("name")
            or "Unknown"
        )
        mod_type = str(arguments.get("modifier_type", "")).upper()
        expected_after: Dict[str, Any] = {
            "exists": True,
            "modifier_type": mod_type,
        }
        if mod_type == "BEVEL":
            expected_after["width"] = float(arguments.get("width", 0.05))
            expected_after["segments"] = int(arguments.get("segments", 2))
        elif mod_type == "SUBSURF":
            expected_after["levels"] = int(arguments.get("levels", 1))
        elif mod_type == "BOOLEAN":
            expected_after["operation"] = str(arguments.get("operation", "DIFFERENCE")).upper()
            if "target_object" in arguments and arguments["target_object"] is not None:
                expected_after["target_object"] = str(arguments["target_object"]).strip()

        return ChangeSet(
            operation="add_modifier",
            target_name=target_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(result_data),
        )

    elif name == "transform_object":
        target_name = str(
            arguments.get("name")
            or result_data.get("object_name")
            or "Unknown"
        )
        before = result_data.get("before")
        actual_after = result_data.get("actual") or result_data.get("after") or {}
        relative = bool(arguments.get("relative", False) or result_data.get("relative", False))

        expected_after: Dict[str, Any] = {"exists": True}
        for prop in ("location", "rotation", "scale"):
            if prop in arguments and arguments[prop] is not None:
                arg_vec = arguments[prop]
                if relative and isinstance(before, dict) and prop in before and before[prop] is not None:
                    b_vec = before[prop]
                    if prop == "scale":
                        expected_after[prop] = [float(b) * float(d) for b, d in zip(b_vec, arg_vec)]
                    else:
                        expected_after[prop] = [float(b) + float(d) for b, d in zip(b_vec, arg_vec)]
                else:
                    expected_after[prop] = arg_vec

        return ChangeSet(
            operation="transform",
            target_name=target_name,
            before=before,
            expected_after=expected_after,
            actual_after=dict(actual_after) if isinstance(actual_after, dict) else {},
        )

    elif name == "delete_object":
        target_name = str(
            arguments.get("name")
            or result_data.get("object_name")
            or "Unknown"
        )
        return ChangeSet(
            operation="delete",
            target_name=target_name,
            before=result_data.get("previous_state"),
            expected_after={"exists": False, "deleted": True},
            actual_after={
                "exists": result_data.get("exists", False),
                "deleted": result_data.get("deleted", True),
            },
        )

    elif name == "set_material":
        target_name = str(
            result_data.get("material_name")
            or arguments.get("material_name")
            or arguments.get("object_name")
            or "Material"
        )
        expected_after: Dict[str, Any] = {}

        for color_key in ("base_color", "emission_color"):
            if color_key in arguments and arguments[color_key] is not None:
                normalized = _normalize_rgba(arguments[color_key])
                if normalized is not None:
                    expected_after[color_key] = normalized

        for unit_key in ("metallic", "roughness", "alpha"):
            if unit_key in arguments and arguments[unit_key] is not None:
                expected_after[unit_key] = _clamp_unit_float(arguments[unit_key])

        if "emission_strength" in arguments and arguments["emission_strength"] is not None:
            try:
                expected_after["emission_strength"] = max(0.0, float(arguments["emission_strength"]))
            except (ValueError, TypeError):
                expected_after["emission_strength"] = arguments["emission_strength"]

        actual_snap = result_data.get("actual") or result_data.get("after") or result_data
        return ChangeSet(
            operation="set_material",
            target_name=target_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(actual_snap) if isinstance(actual_snap, dict) else {},
        )

    elif name == "assign_material":
        target_name = str(
            arguments.get("object_name")
            or result_data.get("object_name")
            or "Object"
        )
        expected_after = {
            "object_name": arguments.get("object_name") or result_data.get("object_name"),
            "material_name": arguments.get("material_name") or result_data.get("material_name"),
            "slot_index": (
                arguments.get("slot_index")
                if arguments.get("slot_index") is not None
                else (result_data.get("slot_index", 0) if result_data.get("slot_index") is not None else 0)
            ),
        }
        actual_snap = result_data.get("actual") or result_data.get("after") or result_data
        return ChangeSet(
            operation="assign_material",
            target_name=target_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(actual_snap) if isinstance(actual_snap, dict) else {},
        )

    elif name == "duplicate_object":
        source_name = str(arguments.get("source_name") or result_data.get("source_name") or "")
        new_name = str(result_data.get("new_name") or arguments.get("new_name") or f"{source_name}_copy")
        expected_after: Dict[str, Any] = {
            "source_name": source_name,
            "source_exists": True,
            "new_exists": True,
            "distinct_identity": True,
        }
        if arguments.get("new_name"):
            expected_after["new_name"] = arguments["new_name"]
        if "type" in result_data:
            expected_after["type"] = result_data["type"]

        for prop in ("location", "rotation", "scale"):
            if prop in arguments and arguments[prop] is not None:
                expected_after[prop] = arguments[prop]

        actual_snap = result_data.get("actual") or result_data
        return ChangeSet(
            operation="duplicate_object",
            target_name=new_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(actual_snap) if isinstance(actual_snap, dict) else {},
        )

    elif name == "import_asset":
        obj_name = str(result_data.get("object_name") or arguments.get("name") or "Imported")
        expected_after = {"imported": True}
        if arguments.get("name"):
            expected_after["object_name"] = str(arguments["name"])
        elif result_data.get("object_name"):
            expected_after["object_name"] = str(result_data["object_name"])
        actual_snap = result_data.get("actual") or result_data
        return ChangeSet(
            operation="import",
            target_name=obj_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(actual_snap) if isinstance(actual_snap, dict) else {},
        )

    elif name in MUTATION_TOOLS:
        target_name = str(
            result_data.get("object_name")
            or result_data.get("name")
            or result_data.get("target_name")
            or result_data.get("path")
            or result_data.get("output_path")
            or arguments.get("object_name")
            or arguments.get("name")
            or arguments.get("target_name")
            or arguments.get("path")
            or arguments.get("output_path")
            or name
        )
        expected_after = {"tool_name": name}
        if "exists" in result_data:
            expected_after["exists"] = True
        for prop in ("location", "rotation", "scale"):
            if prop in arguments and arguments[prop] is not None:
                expected_after[prop] = arguments[prop]

        actual_snap = result_data.get("actual") or result_data.get("after") or result_data
        return ChangeSet(
            operation="scene_mutation",
            target_name=target_name,
            before=result_data.get("before"),
            expected_after=expected_after,
            actual_after=dict(actual_snap) if isinstance(actual_snap, dict) else {},
        )

    return None
