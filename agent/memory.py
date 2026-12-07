"""RollingMemory and deterministic context compaction for agent conversations.

Provides bounded rolling memory, selective tool result pruning, and context compaction
for long agent conversations without external databases, RAG, embeddings, or LLM-based summarization.
Zero Blender (bpy) dependencies. Pure Python standard library.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from core.types import SESSION_MEMORY_PROPERTY_NAME
from agent.models import ChatMessage, Conversation, Role, ToolCall

SESSION_MEMORY_SCHEMA_VERSION: int = 1

from agent.memory_pruner import (
    COMPACTION_TRIGGER_CHARS,
    MUTATION_TOOLS,
    PRUNE_THRESHOLD_CHARS,
    READ_ONLY_INSPECTION_TOOLS,
    RETAINED_TURNS_COUNT,
    SUMMARY_MARKER,
    calculate_messages_chars,
    compact_conversation as _compact_conversation,
    partition_conversation_into_turns,
    prune_conversation_tool_results,
    prune_tool_message_content,
)

_RE_DATA_URI = re.compile(r"data:image/[a-zA-Z0-9+.-]+;base64,[A-Za-z0-9+/=]+")
_RE_BYTES_LITERAL = re.compile(r"b['\"][A-Za-z0-9+/=\\x]{20,}['\"]")
_RE_PREFIXED_TOKEN = re.compile(
    r"\b(?:sk[_-][A-Za-z0-9_-]{16,}|gh[pousr][_-][A-Za-z0-9_]{16,}|glpat[_-][A-Za-z0-9_-]{16,}|xox[baprs][_-][A-Za-z0-9_-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z\-_]{20,})\b"
)
_RE_BEARER = re.compile(r"(?i)\b(bearer)\s+([A-Za-z0-9._~+/-]{16,}=*)")
_RE_IMAGE_ID_TOKEN = re.compile(r"\bimg_[0-9a-zA-Z_\-]{8,}\b")
_RE_LONG_BASE64 = re.compile(r"\b[A-Za-z0-9+/]{64,}={0,2}\b")

_RE_KEY_VALUE_SECRET = re.compile(
    r"(?i)([\'\"]?)\b(api[_\-\s]?key|secret|token|password|passwd|auth[_\-\s]?token|access[_\-\s]?token|credential)\b\1(\s*[:=]\s*|\s+is\s+)([\'\"]?)([^\s\'\",}{]{4,})(\4)"
)
_RE_IMAGE_ID_KV = re.compile(
    r"(?i)([\'\"]?)\b(image_id)\b\1(\s*[:=]\s*|\s+is\s+)([\'\"]?)([^\s\'\",}{]+)(\4)"
)


def _redact_kv_secret(m: re.Match) -> str:
    q1 = m.group(1) or ""
    key = m.group(2)
    sep = m.group(3)
    q2 = m.group(4) or ""
    return f"{q1}{key}{q1}{sep}{q2}[REDACTED_SECRET]{q2}"


def _redact_kv_image_id(m: re.Match) -> str:
    q1 = m.group(1) or ""
    key = m.group(2)
    sep = m.group(3)
    q2 = m.group(4) or ""
    return f"{q1}{key}{q1}{sep}{q2}[REDACTED_IMAGE_ID]{q2}"


def sanitize_persisted_text(text: Any) -> str:
    """Deterministic redaction of credentials, API keys, tokens, image_ids, and raw binary bytes.

    Preserves normal descriptive text while redacting sensitive credentials and binary representations.
    """
    if not isinstance(text, str):
        text = str(text or "")
    if not text:
        return ""

    text = _RE_DATA_URI.sub("[REDACTED_IMAGE_BYTES]", text)
    text = _RE_BYTES_LITERAL.sub("[REDACTED_BYTES]", text)
    text = _RE_PREFIXED_TOKEN.sub("[REDACTED_SECRET]", text)
    text = _RE_BEARER.sub(r"\1 [REDACTED_SECRET]", text)
    text = _RE_KEY_VALUE_SECRET.sub(_redact_kv_secret, text)
    text = _RE_IMAGE_ID_KV.sub(_redact_kv_image_id, text)
    text = _RE_IMAGE_ID_TOKEN.sub("[REDACTED_IMAGE_ID]", text)
    text = _RE_LONG_BASE64.sub("[REDACTED_BYTES]", text)
    return text


class RollingMemory:
    """Deterministic, rule-based working memory of earlier conversation turns.

    Extracts concise, structured task and scene knowledge from older turn clusters
    to prevent context window overflow while preserving grounded scene truth.
    Maintains strict scene-state consistency: deleted entities are moved to
    deleted_entities and never shown as living in active Verified Scene State.
    """

    def __init__(self):
        self.tasks: List[str] = []
        self.verified_mutations: Dict[str, Dict[str, Any]] = {}
        self.deleted_entities: List[str] = []
        self.inspections: List[str] = []
        self.errors: List[str] = []
        self.last_visual_verification: Optional[Dict[str, str]] = None

    def add_turn_cluster(self, cluster: Sequence[ChatMessage]) -> None:
        """Extract deterministic task, mutation, and verification knowledge from a turn cluster."""
        for msg in cluster:
            if msg.role == Role.USER:
                self._extract_user_message(msg)
            elif msg.role == Role.TOOL:
                self._extract_tool_message(msg)
            elif msg.role == Role.ASSISTANT:
                self._extract_assistant_message(msg)

    def _extract_user_message(self, msg: ChatMessage) -> None:
        """Extract user instructions while merging any prior summary block."""
        if not msg.content:
            return

        content = msg.content.strip()
        # If this is a previously compacted summary block, merge its text back
        if SUMMARY_MARKER in content:
            self._merge_previous_summary(content)
            return

        # Cap prompt to 120 chars for concise task logging
        task_str = content if len(content) <= 120 else content[:117] + "..."
        if task_str and (not self.tasks or self.tasks[-1] != task_str):
            self.tasks.append(task_str)

    def _merge_previous_summary(self, content: str) -> None:
        """Parse and absorb items from a previously generated summary block."""
        lines = content.splitlines()
        current_section = None
        for line in lines:
            line_str = line.strip()
            if not line_str:
                continue
            if line_str.startswith("- Completed Tasks:") or line_str.startswith("- Previous Tasks:"):
                current_section = "tasks"
                continue
            elif line_str.startswith("- Verified Scene State:"):
                current_section = "verified"
                continue
            elif line_str.startswith("- Deleted Objects:"):
                current_section = "deleted"
                continue
            elif line_str.startswith("- Inspections:"):
                current_section = "inspections"
                continue
            elif line_str.startswith("- Visual Verification:"):
                current_section = "visual"
                continue

            if current_section == "tasks" and line_str.startswith("* "):
                task_item = line_str[2:].strip().strip('"')
                if task_item and task_item not in self.tasks:
                    self.tasks.append(task_item)
            elif current_section == "deleted" and line_str.startswith("* "):
                # e.g. * 'Cube': deleted [PASS]
                target_str = line_str[2:].split(":")[0].strip().strip("'")
                if target_str and target_str not in self.deleted_entities:
                    if target_str not in self.verified_mutations:
                        self.deleted_entities.append(target_str)
            elif current_section == "inspections" and line_str.startswith("* "):
                insp_item = line_str[2:].strip()
                if insp_item and insp_item not in self.inspections:
                    self.inspections.append(insp_item)
            elif current_section == "visual" and "Last verdict:" in line_str:
                parts = line_str.split("Last verdict:", 1)[-1].strip()
                decision = parts.split()[0] if parts else "UNKNOWN"
                rationale = ""
                if "(" in parts and ")" in parts:
                    rationale = parts[parts.find("(") + 1 : parts.rfind(")")].strip('"')
                self.last_visual_verification = {"decision": decision, "rationale": rationale}

    def _extract_tool_message(self, msg: ChatMessage) -> None:
        """Extract mutation verification, visual verification, and brief inspection results."""
        if not msg.content:
            return

        tool_name = getattr(msg, "name", None) or "tool"
        data: Dict[str, Any] = {}
        try:
            parsed = json.loads(msg.content)
            if isinstance(parsed, dict):
                data = parsed
        except Exception:
            if "error" in msg.content.lower():
                self.errors.append(f"{tool_name}: {msg.content[:80]}")
            return

        # 1. Check for error payload
        if "error" in data:
            err_msg = data.get("error")
            err_type = data.get("type", "ERROR")
            self.errors.append(f"{tool_name} ({err_type}): {err_msg}")
            return

        # 2. Check for RNA mutation verification
        verif = data.get("verification")
        if isinstance(verif, dict):
            status = verif.get("status")
            op = verif.get("operation") or tool_name
            target = verif.get("target_name") or data.get("name") or data.get("object_name") or "target"

            if status in ("PASS", "OK"):
                if op in ("delete", "delete_object"):
                    # Object successfully deleted: remove from active living entities
                    self.verified_mutations.pop(target, None)
                    if target not in self.deleted_entities:
                        self.deleted_entities.append(target)
                else:
                    # Object created or modified: remove from deleted if re-created
                    if target in self.deleted_entities:
                        self.deleted_entities.remove(target)

                    entry: Dict[str, Any] = {
                        "operation": op,
                        "target": target,
                        "status": "PASS",
                        "properties": {},
                    }

                    if op in ("create", "create_primitive"):
                        entry["primitive_type"] = data.get("primitive_type") or data.get("type", "OBJECT")
                        if "location" in data and isinstance(data["location"], (list, tuple)):
                            entry["properties"]["location"] = [round(float(v), 2) for v in data["location"][:3]]
                    elif op in ("transform", "transform_object"):
                        for prop_name in ("location", "rotation", "scale"):
                            if prop_name in data and isinstance(data[prop_name], (list, tuple)):
                                entry["properties"][prop_name] = [round(float(v), 2) for v in data[prop_name][:3]]
                    elif op in ("set_material", "assign_material"):
                        mat_name = data.get("material_name") or data.get("name")
                        if mat_name:
                            entry["material"] = mat_name
                        shader_keys = ("roughness", "metallic", "emission_strength", "alpha")
                        for sk in shader_keys:
                            if sk in data:
                                entry["properties"][sk] = round(float(data[sk]), 2)

                    self.verified_mutations[target] = entry
            elif status == "FAIL":
                # Mutation failed semantic verification: record failure, do NOT modify active state
                self.errors.append(f"{tool_name} ('{target}'): VERIFICATION_FAILED")
                return

        # 3. Check for Visual Verification
        vis = data.get("visual_verification")
        if isinstance(vis, dict):
            decision = vis.get("decision") or vis.get("status") or "UNKNOWN"
            rationale = vis.get("rationale") or ""
            self.last_visual_verification = {
                "decision": str(decision),
                "rationale": str(rationale)[:120],
            }

        # 4. Check for Read-only Inspection tools
        if tool_name == "inspect_mesh":
            obj_name = data.get("name") or data.get("object_name") or "object"
            vert_count = data.get("vertex_count") or data.get("vertices_count")
            face_count = data.get("face_count") or data.get("polygon_count")
            detail = f"{vert_count}v, {face_count}f" if vert_count and face_count else "inspected"
            insp_str = f"inspect_mesh('{obj_name}': {detail})"
            if insp_str not in self.inspections:
                self.inspections.append(insp_str)
        elif tool_name == "inspect_scene":
            total_objs = data.get("counts", {}).get("total") or len(data.get("collections", []))
            active_obj = data.get("active_object")
            detail = f"{total_objs} objects" + (f", active='{active_obj}'" if active_obj else "")
            insp_str = f"inspect_scene({detail})"
            if insp_str not in self.inspections:
                self.inspections.append(insp_str)
        elif tool_name in ("inspect_object", "inspect_material", "inspect_selection"):
            target = data.get("name") or data.get("material_name") or data.get("active_object") or ""
            insp_str = f"{tool_name}('{target}')" if target else tool_name
            if insp_str not in self.inspections:
                self.inspections.append(insp_str)
        elif tool_name == "capture_viewport":
            insp_str = "capture_viewport (visual check)"
            if insp_str not in self.inspections:
                self.inspections.append(insp_str)

    def _extract_assistant_message(self, msg: ChatMessage) -> None:
        """Assistant messages are represented through their verified tool effects and tasks."""
        pass

    def to_summary_text(self) -> str:
        """Produce deterministic, concise text representation of rolling memory."""
        sections: List[str] = []

        # 1. Tasks
        if self.tasks:
            task_lines = [f'  * "{t}"' for t in self.tasks[-6:]]  # Keep up to last 6 distinct tasks
            sections.append("- Completed Tasks:\n" + "\n".join(task_lines))

        # 2. Verified Scene State (Living/active entities only)
        if self.verified_mutations:
            state_lines = []
            for name, item in sorted(self.verified_mutations.items()):
                op = item.get("operation", "modified")
                props = item.get("properties", {})
                props_str = ""
                if props:
                    props_str = " (" + ", ".join(f"{k}={v}" for k, v in sorted(props.items())) + ")"
                mat_str = f", material='{item['material']}'" if "material" in item else ""
                state_lines.append(f"  * '{name}': {op}{props_str}{mat_str} [PASS]")
            sections.append("- Verified Scene State:\n" + "\n".join(state_lines))

        # 3. Deleted Objects
        if self.deleted_entities:
            del_lines = [f"  * '{d}': deleted [PASS]" for d in sorted(self.deleted_entities)]
            sections.append("- Deleted Objects:\n" + "\n".join(del_lines))

        # 4. Inspections
        if self.inspections:
            insp_lines = [f"  * {i}" for i in self.inspections[-4:]]  # Keep up to last 4
            sections.append("- Inspections:\n" + "\n".join(insp_lines))

        # 5. Visual Verification
        if self.last_visual_verification:
            dec = self.last_visual_verification.get("decision", "UNKNOWN")
            rat = self.last_visual_verification.get("rationale", "")
            rat_str = f' ("{rat}")' if rat else ""
            sections.append(f"- Visual Verification:\n  * Last verdict: {dec}{rat_str}")

        # 6. Errors if any
        if self.errors:
            err_lines = [f"  * {e}" for e in self.errors[-3:]]
            sections.append("- Past Warnings/Errors:\n" + "\n".join(err_lines))

        if not sections:
            return "- No previous actions recorded."

        return "\n".join(sections)

    def build_summary_messages(self) -> List[ChatMessage]:
        """Construct standard ChatMessage pair (USER + ASSISTANT ack) representing the memory.

        Uses normal message roles so Conversation.validate_sequence() and provider protocols
        remain 100% compliant without modifying the SYSTEM prompt.
        """
        summary_content = (
            f"{SUMMARY_MARKER}\n"
            "Earlier conversation turns were compacted to conserve context while preserving verified state:\n"
            f"{self.to_summary_text()}"
        )
        summary_user = ChatMessage(
            role=Role.USER,
            content=summary_content,
            image_id=None,
        )
        ack_assistant = ChatMessage(
            role=Role.ASSISTANT,
            content="Understood. I have recorded the previous tasks and verified scene state in memory.",
        )
        return [summary_user, ack_assistant]

    def to_dict(self) -> Dict[str, Any]:
        """Serialize rolling memory to a deterministic dictionary for persistence.

        All text entries (tasks, inspections, errors) and scene state mutations are strictly
        sanitized to eliminate credentials, API keys, tokens, image_ids, and raw binary dumps.
        """
        clean_mutations = {}
        for target, item in sorted(self.verified_mutations.items()):
            clean_target = sanitize_persisted_text(target)
            clean_item = {}
            if isinstance(item, dict):
                for k, v in item.items():
                    if k in ("api_key", "secret", "image_id", "bytes", "token", "password", "credential"):
                        continue
                    if isinstance(v, str):
                        clean_item[k] = sanitize_persisted_text(v)
                    elif isinstance(v, dict):
                        clean_item[k] = {
                            sub_k: (sanitize_persisted_text(sub_v) if isinstance(sub_v, str) else sub_v)
                            for sub_k, sub_v in v.items()
                            if sub_k not in ("api_key", "secret", "image_id", "bytes", "token", "password", "credential")
                        }
                    else:
                        clean_item[k] = v
            clean_mutations[clean_target] = clean_item

        return {
            "schema_version": SESSION_MEMORY_SCHEMA_VERSION,
            "tasks": [sanitize_persisted_text(t) for t in self.tasks],
            "verified_mutations": clean_mutations,
            "deleted_entities": [sanitize_persisted_text(d) for d in sorted(list(set(self.deleted_entities)))],
            "inspections": [sanitize_persisted_text(i) for i in self.inspections],
            "errors": [sanitize_persisted_text(e) for e in self.errors],
            "last_visual_verification": (
                {
                    "decision": str(self.last_visual_verification.get("decision", "UNKNOWN")),
                    "rationale": sanitize_persisted_text(str(self.last_visual_verification.get("rationale", "")))[:120],
                }
                if self.last_visual_verification else None
            ),
        }

    @classmethod
    def from_dict(cls, data: Any) -> Optional["RollingMemory"]:
        """Deserialize rolling memory from a dictionary with strict validation and backwards compatibility.

        Returns None if data is invalid, corrupted, or unsupported schema.
        """
        if not isinstance(data, dict):
            return None

        version = data.get("schema_version")
        if version != SESSION_MEMORY_SCHEMA_VERSION:
            if version is None or not isinstance(version, int) or version < 1:
                return None
            if version > SESSION_MEMORY_SCHEMA_VERSION:
                return None

        mem = cls()

        # Tasks
        tasks = data.get("tasks")
        if isinstance(tasks, list):
            mem.tasks = [sanitize_persisted_text(t) for t in tasks if isinstance(t, str)]

        # Verified mutations
        muts = data.get("verified_mutations")
        if isinstance(muts, dict):
            for target, item in muts.items():
                if isinstance(target, str) and isinstance(item, dict):
                    # Sanitize: ensure no secrets or image data leaked
                    clean_item = {}
                    for k, v in item.items():
                        if k in ("api_key", "secret", "image_id", "bytes", "token", "password", "credential"):
                            continue
                        if isinstance(v, str):
                            clean_item[k] = sanitize_persisted_text(v)
                        elif isinstance(v, dict):
                            clean_item[k] = {
                                sub_k: (sanitize_persisted_text(sub_v) if isinstance(sub_v, str) else sub_v)
                                for sub_k, sub_v in v.items()
                                if sub_k not in ("api_key", "secret", "image_id", "bytes", "token", "password", "credential")
                            }
                        else:
                            clean_item[k] = v
                    mem.verified_mutations[sanitize_persisted_text(target)] = clean_item

        # Deleted entities
        dels = data.get("deleted_entities")
        if isinstance(dels, list):
            mem.deleted_entities = [sanitize_persisted_text(d) for d in dels if isinstance(d, str)]

        # Inspections
        insps = data.get("inspections")
        if isinstance(insps, list):
            mem.inspections = [sanitize_persisted_text(i) for i in insps if isinstance(i, str)]

        # Errors
        errs = data.get("errors")
        if isinstance(errs, list):
            mem.errors = [sanitize_persisted_text(e) for e in errs if isinstance(e, str)]

        # Visual verification
        vis = data.get("last_visual_verification")
        if isinstance(vis, dict):
            mem.last_visual_verification = {
                "decision": str(vis.get("decision", "UNKNOWN")),
                "rationale": sanitize_persisted_text(str(vis.get("rationale", "")))[:120],
            }

        return mem


def serialize_session_memory(memory: RollingMemory) -> str:
    """Serialize RollingMemory to a clean JSON string ready for Blender custom property storage."""
    return json.dumps(memory.to_dict(), ensure_ascii=False)


def deserialize_session_memory(raw_payload: Any) -> Optional[RollingMemory]:
    """Deserialize RollingMemory from a raw Blender property (JSON string or dict).

    Returns None on corrupted, empty, or invalid data.
    """
    if not raw_payload:
        return None

    if isinstance(raw_payload, str):
        try:
            data = json.loads(raw_payload)
        except Exception:
            return None
    elif isinstance(raw_payload, dict):
        data = raw_payload
    else:
        return None

    return RollingMemory.from_dict(data)


def compact_conversation(
    conversation: Conversation,
    trigger_chars: int = COMPACTION_TRIGGER_CHARS,
    retained_turns: int = RETAINED_TURNS_COUNT,
) -> Tuple[Conversation, bool]:
    """Deterministically compact older conversation turns if character threshold is exceeded."""
    return _compact_conversation(
        conversation,
        trigger_chars=trigger_chars,
        retained_turns=retained_turns,
        memory_factory=RollingMemory,
    )
