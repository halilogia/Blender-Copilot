"""Shared mutator helpers and exceptions for Blender adapter mutators.

Uses bpy only on the Blender main thread.
"""

from contextlib import contextmanager
import json
import math
import re
from typing import Any, Dict, List, Optional, Sequence

import bpy
from mathutils import Vector

HELPER_PREFIX = "AI_"
MAX_VERTICES = 20000
MAX_FACES = 40000
MAX_RESULT_VERTICES = 200000
MAX_NAME_LEN = 63
DIRECTION_AXES = {
    "+X": (1, 0, 0), "-X": (-1, 0, 0),
    "+Y": (0, 1, 0), "-Y": (0, -1, 0),
    "+Z": (0, 0, 1), "-Z": (0, 0, -1),
}
FILENAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]{0,80}$")


class ModelingError(ValueError):
    """Bad arguments or an unsupported situation; the message is shown to the agent."""


def _vec3(value: Any, what: str) -> Vector:
    # Some models wrap or stringify the vector: {"item": [0, 0, 1]}, "0, 0, 1". Accept the obvious forms.
    if isinstance(value, dict) and len(value) == 1:
        value = next(iter(value.values()))
    if isinstance(value, str):
        value = [part for part in value.replace(",", " ").split() if part]
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ModelingError(f"{what} must be a list of three numbers, for example [0, 0, 1].")
    try:
        v = [float(x) for x in value]
    except (TypeError, ValueError):
        raise ModelingError(f"{what} must contain numbers only.")
    if not all(math.isfinite(x) for x in v):
        raise ModelingError(f"{what} must be finite numbers.")
    return Vector(v)


def _mesh_object(name: Any) -> "bpy.types.Object":
    if not isinstance(name, str) or not name.strip():
        raise ModelingError("Object name must be a non-empty string.")
    obj = bpy.data.objects.get(name.strip())
    if obj is None:
        raise ModelingError(f"Object '{name}' not found in the scene.")
    if obj.type != "MESH":
        raise ModelingError(f"Object '{name}' is a {obj.type}, not a MESH.")
    return obj


def _unique_mesh(obj: "bpy.types.Object") -> "bpy.types.Mesh":
    mesh = obj.data
    if mesh.users > 1:
        mesh = mesh.copy()
        obj.data = mesh
    return mesh


def _bounds(mesh: "bpy.types.Mesh"):
    if not mesh.vertices:
        return Vector((0, 0, 0)), Vector((0, 0, 0))
    xs = [v.co.x for v in mesh.vertices]
    ys = [v.co.y for v in mesh.vertices]
    zs = [v.co.z for v in mesh.vertices]
    return Vector((min(xs), min(ys), min(zs))), Vector((max(xs), max(ys), max(zs)))


def _link(obj: "bpy.types.Object") -> None:
    collection = bpy.context.collection or bpy.context.scene.collection
    collection.objects.link(obj)


def _summary(obj: "bpy.types.Object") -> Dict[str, Any]:
    mesh = obj.data
    lo, hi = _bounds(mesh)
    dims = (hi - lo) * 1.0
    mesh.calc_loop_triangles()
    return {
        "object_name": obj.name,
        "type": obj.type,
        "exists": bpy.data.objects.get(obj.name) is not None,
        "location": [round(v, 4) for v in obj.location],
        "rotation": [round(v, 4) for v in obj.rotation_euler],
        "scale": [round(v, 4) for v in obj.scale],
        "vertex_count": len(mesh.vertices),
        "face_count": len(mesh.polygons),
        "triangle_count": len(mesh.loop_triangles),
        "local_bounds_min": [round(v, 4) for v in lo],
        "local_bounds_max": [round(v, 4) for v in hi],
        "dimensions": [round(dims.x * obj.scale.x, 4), round(dims.y * obj.scale.y, 4), round(dims.z * obj.scale.z, 4)],
    }


def as_list(value: Any) -> Any:
    """Models often wrap a list as {"item": [...]}, quote it as a JSON string or pass one bare name: unwrap those."""
    while isinstance(value, dict) and len(value) == 1:
        value = next(iter(value.values()))
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                loaded = json.loads(text)
                if isinstance(loaded, list):
                    return loaded
            except ValueError:
                pass
        return [text] if text else value
    return value


def _scene_meshes(names: Optional[Sequence[str]] = None) -> List["bpy.types.Object"]:
    """Named objects, or every mesh that is not one of the helper objects (ground, lights, camera rig)."""
    if names:
        objs = []
        for n in names:
            obj = bpy.data.objects.get(str(n).strip())
            if obj is None:
                raise ModelingError(f"Object '{n}' not found in the scene.")
            if obj not in objs:
                objs.append(obj)
            objs.extend(c for c in obj.children_recursive if c not in objs)   # a rig or parent stands for its parts
        return objs
    return [o for o in bpy.context.scene.objects if o.type == "MESH" and not o.name.startswith(HELPER_PREFIX)]


@contextmanager
def _isolated_selection(obj: "bpy.types.Object"):
    """Make ``obj`` the only selected, active object in object mode; restore afterwards."""
    view_layer = bpy.context.view_layer
    previous_active = view_layer.objects.active
    previous = [(o, o.select_get()) for o in bpy.context.scene.objects]
    if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for o, _ in previous:
        o.select_set(False)
    obj.select_set(True)
    view_layer.objects.active = obj
    try:
        yield
    finally:
        for o, was in previous:
            try:
                o.select_set(was)
            except Exception:
                pass
        view_layer.objects.active = previous_active
