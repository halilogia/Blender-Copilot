"""Asset import mutator for Blender Copilot.

Uses bpy only on the Blender main thread.
"""

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from core.path_safety import is_safe_path
from core.types import ToolResult

logger = logging.getLogger(__name__)


def import_asset(
    path: str,
    name: Optional[str] = None,
    asset_library_root: Optional[str] = None,
) -> ToolResult:
    """Import a library asset file into the scene (v1.1 C, main thread only)."""
    tool_name = "import_asset"
    try:
        root = asset_library_root or os.environ.get("BLENDER_AI_ASSET_DIR", "")
        if not root:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ASSET_LIBRARY_UNCONFIGURED",
                message="Asset library root is not configured.",
                details={"path": path},
            )
        if ".." in str(path).replace("\\", "/").split("/"):
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message="Path traversal '..' is not allowed.",
                details={"path": path},
            )
        if not is_safe_path(root, path):
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message="Asset path escapes library root.",
                details={"path": path},
            )
        abs_p = str((Path(root) / path).resolve())
        if not is_safe_path(root, abs_p) or not Path(abs_p).is_file():
            return ToolResult.fail(
                tool=tool_name,
                error_type="ASSET_NOT_FOUND",
                message=f"Asset not found: {path}",
                details={"path": path},
            )
        try:
            import bpy as _bpy
        except ImportError:
            return ToolResult.fail(
                tool=tool_name,
                error_type="BLENDER_RUNTIME_UNAVAILABLE",
                message="Blender runtime (bpy) is not available.",
                details={"path": path},
            )
        from adapter.mutators import push_undo_step as _push

        before = (
            set(_bpy.data.objects.keys())
            if hasattr(_bpy.data.objects, "keys")
            else {o.name for o in _bpy.data.objects}
        )
        before_count = len(list(_bpy.data.objects))
        ext = Path(abs_p).suffix.lower()
        if ext == ".blend":
            # v1.1 convention: appended Object datablock is named by file stem
            # (single-object libraries). If caller passes `name`, try it first
            # as the datablock name, then fall back to the file stem.
            _candidates = [name, Path(abs_p).stem] if name else [Path(abs_p).stem]
            _appended = False
            for _cand in _candidates:
                try:
                    _bpy.ops.wm.append(
                        filepath=os.path.join(abs_p, "Object", _cand),
                        directory=os.path.join(abs_p, "Object") + os.sep,
                        filename=_cand,
                    )
                except Exception as exc:
                    logger.debug("Append candidate '%s' from '%s' failed: %s", _cand, abs_p, exc)
                    continue
                _after_try = {o.name for o in _bpy.data.objects}
                if len(_after_try - before) > 0:
                    _appended = True
                    break
            if not _appended:
                return ToolResult.fail(
                    tool=tool_name,
                    error_type="ASSET_NOT_FOUND",
                    message=f"No appendable object datablock in '{path}' (tried {_candidates}).",
                    details={"path": path},
                )
        elif ext in (".glb", ".obj", ".fbx"):
            if ext == ".glb":
                _bpy.ops.import_scene.gltf(filepath=abs_p)
            elif ext == ".obj":
                _bpy.ops.wm.obj_import(filepath=abs_p)
            else:
                _bpy.ops.import_scene.fbx(filepath=abs_p)
        else:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=f"Unsupported asset extension '{ext}'.",
                details={"path": path},
            )
        after = list(_bpy.data.objects)
        new_objs = [o for o in after if o.name not in before]
        obj_name = new_objs[0].name if new_objs else (name or Path(abs_p).stem)
        if name and new_objs:
            try:
                new_objs[0].name = name
                obj_name = name
            except Exception as exc:
                logger.debug("Could not rename imported object to '%s': %s", name, exc)
        _push(f"AI: Import Asset ({obj_name})")
        data: Dict[str, Any] = {
            "imported": True,
            "object_name": obj_name,
            "object_count": len(after),
            "before": {"object_count": before_count},
            "actual": {
                "imported": True,
                "object_name": obj_name,
                "object_count": len(after),
            },
        }
        return ToolResult.ok(tool_name, data)
    except Exception as exc:
        return ToolResult.fail(
            tool=tool_name,
            error_type="ADAPTER_INTERNAL_ERROR",
            message=f"Unexpected error importing asset '{path}': {exc}",
            details={"exception": type(exc).__name__},
        )
