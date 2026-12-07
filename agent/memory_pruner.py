"""Deterministic tool result pruning and conversation compaction helpers.

Zero Blender (bpy) dependencies. Pure Python standard library only.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from agent.models import ChatMessage, Conversation, Role

COMPACTION_TRIGGER_CHARS: int = 10000
RETAINED_TURNS_COUNT: int = 2
SUMMARY_MARKER: str = "[Context Summary & Scene Memory]"
PRUNE_THRESHOLD_CHARS: int = 300

READ_ONLY_INSPECTION_TOOLS = {
    "inspect_mesh",
    "inspect_scene",
    "inspect_object",
    "inspect_material",
    "inspect_selection",
    "capture_viewport",
    "check_model",
    "check_shot",
}

MUTATION_TOOLS = {
    "add_modifier",
    "add_shape_modifier",
    "animate_character",
    "animate_sequence",
    "apply_transform",
    "assign_material",
    "bake_material",
    "camera_move",
    "camera_settings",
    "character_library",
    "create_beam",
    "create_camera",
    "create_extrusion",
    "create_from_spec",
    "create_light",
    "create_mesh",
    "create_primitive",
    "create_prop",
    "create_terrain",
    "delete_object",
    "duplicate_object",
    "edit_video",
    "export_gltf",
    "frame_view",
    "import_asset",
    "join_objects",
    "loft_profiles",
    "make_soundtrack",
    "mesh_edit",
    "parent_object",
    "place_on_socket",
    "polish_model",
    "render_animation",
    "render_contact_sheet",
    "render_image",
    "render_shots",
    "rig_character",
    "scatter",
    "set_environment",
    "set_look",
    "set_material",
    "set_origin",
    "set_shading",
    "task_rollback",
    "transform_object",
    "unwrap_uv",
}


def calculate_messages_chars(messages: Sequence[ChatMessage]) -> int:
    """Calculate the total character count across a sequence of ChatMessages."""
    total = 0
    for m in messages:
        if m.content:
            total += len(m.content)
        if m.tool_calls:
            for tc in m.tool_calls:
                total += len(tc.call_id) + len(tc.tool_name)
                total += len(json.dumps(tc.arguments))
    return total


def _attach_verification_fields(target: Dict[str, Any], source: Dict[str, Any]) -> None:
    """Preserve verification and visual_verification metadata on pruned payloads."""
    if "verification" in source:
        target["verification"] = source["verification"]
    if "visual_verification" in source:
        target["visual_verification"] = source["visual_verification"]


def prune_tool_message_content(tool_name: Optional[str], content: Optional[str]) -> Tuple[str, bool]:
    """Deterministically prune verbose read-only tool results while preserving semantic integrity.

    Rules:
    - Small read-only results without large arrays remain unchanged.
    - inspect_mesh: vertex/polygon arrays removed; object_name, vertex_count, face_count kept.
    - inspect_scene: object list removed; summary string with object count and active object kept.
    - inspect_object / material / selection: matrix and graph dumps removed; key attributes kept.
    - capture_viewport: image_id removed; resolution and visual_verification kept.
    - Mutation results: protected from aggressive pruning; verification and properties preserved.
    - Non-JSON content: cleanly truncated with a safe marker if large.

    Returns:
        Tuple of (pruned_content_str, was_pruned_bool).
    """
    if not content:
        return "", False

    try:
        data = json.loads(content)
    except Exception:
        if len(content) > PRUNE_THRESHOLD_CHARS:
            marker = "[PRUNED: Tool result was truncated from older turn to conserve context.]"
            return marker, True
        return content, False

    if not isinstance(data, dict):
        if isinstance(data, list) and len(content) > PRUNE_THRESHOLD_CHARS:
            return json.dumps({"pruned": True, "count": len(data)}, ensure_ascii=False), True
        return content, False

    if data.get("pruned") is True:
        if "image_id" in data:
            stripped = dict(data)
            del stripped["image_id"]
            return json.dumps(stripped, ensure_ascii=False), True
        return content, False

    is_mutation = (tool_name in MUTATION_TOOLS) or (
        "verification" in data and tool_name not in READ_ONLY_INSPECTION_TOOLS
    )

    if is_mutation:
        was_mutated = False
        pruned_mut = dict(data)
        if "image_id" in pruned_mut:
            del pruned_mut["image_id"]
            was_mutated = True
        return json.dumps(pruned_mut, ensure_ascii=False), was_mutated

    has_large_arrays = any(isinstance(v, (list, dict)) and len(v) > 5 for v in data.values())
    if tool_name != "capture_viewport" and len(content) < PRUNE_THRESHOLD_CHARS and not has_large_arrays:
        return content, False

    if tool_name == "inspect_mesh":
        obj_name = data.get("object_name") or data.get("name") or "object"
        counts = data.get("counts", {}) if isinstance(data.get("counts"), dict) else {}
        v_count = (
            data.get("vertex_count")
            or counts.get("vertices")
            or data.get("vertices_count")
            or 0
        )
        f_count = (
            data.get("face_count")
            or counts.get("polygons")
            or data.get("polygon_count")
            or 0
        )
        pruned_mesh: Dict[str, Any] = {
            "object_name": obj_name,
            "vertex_count": v_count,
            "face_count": f_count,
            "pruned": True,
        }
        _attach_verification_fields(pruned_mesh, data)
        return json.dumps(pruned_mesh, ensure_ascii=False), True

    elif tool_name == "inspect_scene":
        counts = data.get("counts", {}) if isinstance(data.get("counts"), dict) else {}
        total_objs = counts.get("total")
        if total_objs is None:
            if "objects" in data and isinstance(data["objects"], list):
                total_objs = len(data["objects"])
            elif "collections" in data and isinstance(data["collections"], list):
                total_objs = len(data["collections"])
            else:
                total_objs = 0
        active_obj = data.get("active_object")
        summary_str = f"{total_objs} objects" + (f", active='{active_obj}'" if active_obj else "")
        pruned_scene: Dict[str, Any] = {
            "pruned": True,
            "summary": summary_str,
        }
        _attach_verification_fields(pruned_scene, data)
        return json.dumps(pruned_scene, ensure_ascii=False), True

    elif tool_name == "inspect_object":
        name = data.get("name") or data.get("object_name") or "object"
        obj_type = data.get("type", "MESH")
        pruned_obj: Dict[str, Any] = {
            "name": name,
            "type": obj_type,
            "pruned": True,
        }
        loc = None
        if "location" in data:
            loc = data["location"]
        elif isinstance(data.get("transform"), dict) and "location" in data["transform"]:
            loc = data["transform"]["location"]
        if loc and isinstance(loc, (list, tuple)):
            pruned_obj["location"] = [round(float(v), 2) for v in loc[:3]]
        if "materials" in data and isinstance(data["materials"], list) and data["materials"]:
            pruned_obj["materials"] = data["materials"][:5]
        _attach_verification_fields(pruned_obj, data)
        return json.dumps(pruned_obj, ensure_ascii=False), True

    elif tool_name == "inspect_material":
        mat_name = data.get("material_name") or data.get("name") or "material"
        pruned_mat: Dict[str, Any] = {
            "name": mat_name,
            "pruned": True,
        }
        bsdf = data.get("principled_bsdf") or {}
        for k in ("roughness", "metallic", "base_color", "emission_strength"):
            if k in data:
                pruned_mat[k] = data[k]
            elif isinstance(bsdf, dict) and k in bsdf:
                pruned_mat[k] = bsdf[k]
        if "assigned_objects" in data and isinstance(data["assigned_objects"], list) and data["assigned_objects"]:
            pruned_mat["assigned_objects"] = data["assigned_objects"][:5]
        _attach_verification_fields(pruned_mat, data)
        return json.dumps(pruned_mat, ensure_ascii=False), True

    elif tool_name == "inspect_selection":
        selected_objs = data.get("selected_objects", [])
        if not isinstance(selected_objs, list):
            selected_objs = []
        pruned_sel: Dict[str, Any] = {
            "active_object": data.get("active_object"),
            "selected_objects": selected_objs[:10],
            "selection_count": data.get("selection_count", len(selected_objs)),
            "pruned": True,
        }
        if "mode" in data:
            pruned_sel["mode"] = data["mode"]
        _attach_verification_fields(pruned_sel, data)
        return json.dumps(pruned_sel, ensure_ascii=False), True

    elif tool_name == "capture_viewport":
        pruned_view: Dict[str, Any] = {
            "status": "captured",
            "pruned": True,
        }
        if "width" in data and "height" in data:
            pruned_view["resolution"] = f"{data['width']}x{data['height']}"
        if "visual_verification" in data:
            pruned_view["visual_verification"] = data["visual_verification"]
        return json.dumps(pruned_view, ensure_ascii=False), True

    summary_dict: Dict[str, Any] = {
        "tool": tool_name or "inspection",
        "pruned": True,
    }
    for key in ("name", "target_name", "object_name", "status"):
        if key in data:
            summary_dict[key] = data[key]
    _attach_verification_fields(summary_dict, data)
    return json.dumps(summary_dict, ensure_ascii=False), True


def partition_conversation_into_turns(
    messages: Sequence[ChatMessage],
) -> Tuple[Optional[ChatMessage], Optional[List[ChatMessage]], List[List[ChatMessage]]]:
    """Partition a sequence of ChatMessages into:
    (system_message, prior_summary_cluster, real_turn_clusters).

    Invariants:
    - system_message: The Role.SYSTEM message at index 0, if present.
    - prior_summary_cluster: The synthetic [USER, ASSISTANT] pair containing SUMMARY_MARKER,
      if generated by a previous compaction.
    - real_turn_clusters: List of actual user turns, where each turn starts with a real
      Role.USER message and includes all subsequent ASSISTANT and TOOL messages.
    """
    if not messages:
        return None, None, []

    system_msg: Optional[ChatMessage] = None
    if messages[0].role == Role.SYSTEM:
        system_msg = messages[0]
        remaining: List[ChatMessage] = list(messages[1:])
    else:
        remaining = list(messages)

    prior_summary: Optional[List[ChatMessage]] = None

    if remaining and remaining[0].role == Role.USER and remaining[0].content and SUMMARY_MARKER in remaining[0].content:
        summary_user_msg = remaining[0]
        summary_ack_msg = None
        idx = 1
        if len(remaining) > 1 and remaining[1].role == Role.ASSISTANT and remaining[1].content and "Understood." in remaining[1].content:
            summary_ack_msg = remaining[1]
            idx = 2
        prior_summary = [summary_user_msg] + ([summary_ack_msg] if summary_ack_msg else [])
        remaining = remaining[idx:]

    turn_clusters: List[List[ChatMessage]] = []
    current_cluster: List[ChatMessage] = []

    for msg in remaining:
        if msg.role == Role.USER:
            if current_cluster:
                turn_clusters.append(current_cluster)
            current_cluster = [msg]
        else:
            if current_cluster:
                current_cluster.append(msg)
            else:
                current_cluster = [msg]

    if current_cluster:
        turn_clusters.append(current_cluster)

    return system_msg, prior_summary, turn_clusters


def prune_conversation_tool_results(
    conversation: Conversation,
    retained_turns: int = RETAINED_TURNS_COUNT,
) -> Tuple[Conversation, bool]:
    """Selectively prune verbose read-only tool results in older conversation turns.

    Returns:
        Tuple of (pruned_conversation, was_pruned_boolean).
    """
    raw_messages = conversation.messages
    system_msg, prior_summary, turn_clusters = partition_conversation_into_turns(raw_messages)

    if len(turn_clusters) <= retained_turns:
        return conversation, False

    older_clusters = turn_clusters[:-retained_turns]
    kept_clusters = turn_clusters[-retained_turns:]

    any_pruned = False
    pruned_older_clusters: List[List[ChatMessage]] = []

    for cluster in older_clusters:
        pruned_cluster: List[ChatMessage] = []
        for msg in cluster:
            if msg.role == Role.TOOL:
                pruned_content, was_pruned = prune_tool_message_content(msg.name, msg.content)
                if was_pruned or msg.image_id is not None:
                    any_pruned = True
                pruned_msg = ChatMessage(
                    role=Role.TOOL,
                    content=pruned_content,
                    tool_call_id=msg.tool_call_id,
                    name=msg.name,
                    image_id=None,
                )
                pruned_cluster.append(pruned_msg)
            elif msg.role == Role.USER:
                if msg.image_id is not None:
                    any_pruned = True
                    pruned_cluster.append(ChatMessage(role=Role.USER, content=msg.content, image_id=None))
                else:
                    pruned_cluster.append(msg)
            else:
                pruned_cluster.append(msg)
        pruned_older_clusters.append(pruned_cluster)

    if not any_pruned:
        return conversation, False

    new_conv = Conversation()
    if system_msg:
        new_conv.add_message(system_msg)
    if prior_summary:
        for m in prior_summary:
            new_conv.add_message(m)
    for cl in pruned_older_clusters:
        for m in cl:
            new_conv.add_message(m)
    for cl in kept_clusters:
        for m in cl:
            new_conv.add_message(m)

    new_conv.validate_sequence()
    return new_conv, True


def compact_conversation(
    conversation: Conversation,
    trigger_chars: int = COMPACTION_TRIGGER_CHARS,
    retained_turns: int = RETAINED_TURNS_COUNT,
    memory_factory: Optional[Callable[[], Any]] = None,
) -> Tuple[Conversation, bool]:
    """Deterministically compact older conversation turns if character threshold is exceeded.

    Args:
        conversation: Canonical Conversation instance to evaluate.
        trigger_chars: Character count threshold to activate compaction (default: 10,000).
        retained_turns: Number of latest complete turns to protect from compaction (default: 2).
        memory_factory: Factory returning a RollingMemory-compatible accumulator.

    Returns:
        Tuple of (new_compacted_conversation, was_compacted_boolean).
    """
    raw_messages = conversation.messages
    if calculate_messages_chars(raw_messages) <= trigger_chars:
        return conversation, False

    system_msg, prior_summary, turn_clusters = partition_conversation_into_turns(raw_messages)

    if len(turn_clusters) <= retained_turns:
        return conversation, False

    pruned_conv, _ = prune_conversation_tool_results(conversation, retained_turns=retained_turns)
    system_msg, prior_summary, turn_clusters = partition_conversation_into_turns(pruned_conv.messages)

    older_clusters = turn_clusters[:-retained_turns]
    kept_clusters = turn_clusters[-retained_turns:]

    if memory_factory is None:
        raise ValueError("memory_factory is required when compacting conversation")
    memory = memory_factory()

    if prior_summary:
        memory.add_turn_cluster(prior_summary)

    for cluster in older_clusters:
        memory.add_turn_cluster(cluster)

    new_conv = Conversation()
    if system_msg:
        new_conv.add_message(system_msg)

    for summary_msg in memory.build_summary_messages():
        new_conv.add_message(summary_msg)

    for cluster in kept_clusters:
        for msg in cluster:
            new_conv.add_message(msg)

    new_conv.validate_sequence()
    return new_conv, True
