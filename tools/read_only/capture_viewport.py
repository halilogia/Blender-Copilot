"""Capture active 3D Viewport screenshot semantic tool."""

from typing import Any
from core.types import RiskLevel, ToolResult
from tools.base import BaseTool


class CaptureViewportTool(BaseTool):
    """Captures the current rendering of the active 3D Viewport."""

    name = "capture_viewport"
    description = (
        "Capture the active 3D Viewport in Blender as an in-memory PNG. "
        "Pass `directions` (e.g. ['FRONT','RIGHT','TOP','ISO']) to render a labeled multi-angle "
        "grid in one call without changing the user's camera."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "width": {
                "type": "integer",
                "description": "Image width (or per-tile width with `directions`), 64-2048.",
                "default": 512,
                "minimum": 64,
                "maximum": 2048,
            },
            "height": {
                "type": "integer",
                "description": "Image height (or per-tile height with `directions`), 64-2048.",
                "default": 512,
                "minimum": 64,
                "maximum": 2048,
            },
            "max_side": {
                "type": "integer",
                "description": "Optional cost-guard: downscale longest side to fit (64-2048, e.g. 256 thumbnail).",
                "minimum": 64,
                "maximum": 2048,
            },
            "directions": {
                "type": "array",
                "items": {"type": "string", "enum": ["FRONT", "BACK", "LEFT", "RIGHT", "TOP", "ISO"]},
                "minItems": 1,
                "maxItems": 6,
                "description": "Optional 1-6 camera directions to stitch into one labeled grid image.",
            },
            "object_names": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Objects to frame when `directions` is set (default: visible meshes).",
            },
            "shading": {
                "type": "string",
                "enum": ["SOLID", "MATERIAL", "WIREFRAME", "RENDERED"],
                "description": "Optional temporary shading override for `directions`.",
            },
            "overlays": {
                "type": "boolean",
                "description": "Optional temporary grid/gizmo overlay toggle for `directions`.",
            },
        },
        "additionalProperties": False,
    }
    risk_level = RiskLevel.READ_ONLY

    def execute(self, adapter: Any, **kwargs) -> ToolResult:
        """Execute viewport capture via the adapter."""
        directions = kwargs.get("directions")
        default_side = 256 if directions is not None else 512
        width = kwargs.get("width", default_side)
        height = kwargs.get("height", default_side)
        max_side = kwargs.get("max_side", None)
        extra = {}
        for key in ("directions", "object_names", "shading", "overlays"):
            if kwargs.get(key) is not None:
                extra[key] = kwargs[key]
        if max_side is not None:
            extra["max_side"] = max_side
        if not extra:
            return adapter.capture_viewport(width=width, height=height)
        try:
            return adapter.capture_viewport(width=width, height=height, **extra)
        except TypeError:
            # Backward compat with test doubles lacking optional arguments
            return adapter.capture_viewport(width=width, height=height)
