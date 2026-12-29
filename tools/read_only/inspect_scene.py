"""Inspect active Blender scene overview."""

from typing import Any
from core.types import RiskLevel, ToolResult
from tools.base import BaseTool


class InspectSceneTool(BaseTool):
    """Inspects the active Blender scene overview."""

    name = "inspect_scene"
    description = (
        "Inspect the active Blender scene overview, including collections, "
        "object counts, active/selected objects, and active camera. "
        "Optional `query`, `object_type`, and `limit` filter large scenes; "
        "optional `include_file_info` adds .blend file metadata and missing external files."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Optional case-insensitive substring filter on object names.",
            },
            "object_type": {
                "type": "string",
                "description": "Optional Blender object type filter (e.g. MESH, LIGHT, CAMERA, EMPTY).",
            },
            "limit": {
                "type": "integer",
                "description": "Optional max number of objects returned (1-500).",
                "minimum": 1,
                "maximum": 500,
            },
            "include_file_info": {
                "type": "boolean",
                "description": "Optional flag to include .blend file metadata, datablock counts, linked libraries, and missing external files.",
            },
        },
        "additionalProperties": False,
    }
    risk_level = RiskLevel.READ_ONLY

    def execute(self, adapter: Any, **kwargs) -> ToolResult:
        """Execute scene inspection via the adapter."""
        extra = {
            k: kwargs[k]
            for k in ("query", "object_type", "limit", "include_file_info")
            if kwargs.get(k) is not None
        }
        if not extra:
            return adapter.inspect_scene()
        try:
            return adapter.inspect_scene(**extra)
        except TypeError:
            return adapter.inspect_scene()
