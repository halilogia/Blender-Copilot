"""glTF export mutator for Blender Copilot.

Uses bpy only on the Blender main thread.
"""

from pathlib import Path
from typing import Any, Dict

import bpy
from mathutils import Vector

from adapter.mutators._common import FILENAME_RX, ModelingError, as_list


class ExportMutator:
    """Exports selected Blender objects to binary glTF (.glb)."""

    @classmethod
    def export_gltf(cls, object_names: Any, filename: str, export_dir: str, apply_modifiers: bool = True,
                    include_materials: bool = True, y_up: bool = True, recenter: bool = True,
                    animations: bool = False, overwrite: bool = False) -> Dict[str, Any]:
        object_names = as_list(object_names)
        if not isinstance(object_names, list) or not object_names:
            raise ModelingError("object_names must be a non-empty list of object names.")
        name = str(filename or "").strip()
        if not name.lower().endswith(".glb"):
            name += ".glb"
        if not FILENAME_RX.match(name) or ".." in name:
            raise ModelingError("filename must be a plain file name (letters, digits, _ - .), no folders.")
        objs = []
        for n in object_names:
            obj = bpy.data.objects.get(str(n).strip())
            if obj is None:
                raise ModelingError(f"Object '{n}' not found.")
            objs.append(obj)
        if animations:
            # an animated character is a hierarchy: take the parts under the named objects and keep their motion in place
            objs.extend(c for o in list(objs) for c in o.children_recursive if c not in objs)
            recenter = False
        folder = Path(export_dir).expanduser()
        path = folder / name
        if path.exists() and not overwrite:
            raise ModelingError(f"'{name}' already exists in {folder}; pass overwrite=true to replace it.")
        folder.mkdir(parents=True, exist_ok=True)
        # Game engines place the file's root node at its position in the Blender scene, so a prop modelled at
        # (12, 0, 0) would sit 12 m away from its collision body. recenter shifts the exported objects so the first
        # object's origin lands on (0, 0, 0) and puts everything back afterwards.
        shifted = []
        if recenter:
            delta = -Vector(objs[0].matrix_world.translation)
            for o in objs:
                if o.parent is None or o.parent not in objs:
                    shifted.append((o, Vector(o.location)))
                    o.location = Vector(o.location) + delta
            bpy.context.view_layer.update()
        # Selection drives the exporter; restore it afterwards.
        view_layer = bpy.context.view_layer
        previous = [(o, o.select_get()) for o in view_layer.objects]
        previous_active = view_layer.objects.active
        try:
            for o in view_layer.objects:
                o.select_set(False)
            for o in objs:
                o.select_set(True)
            view_layer.objects.active = objs[0]
            result = bpy.ops.export_scene.gltf(
                filepath=str(path), export_format="GLB", use_selection=True, export_apply=bool(apply_modifiers),
                export_yup=bool(y_up), export_materials="EXPORT" if include_materials else "NONE", export_animations=bool(animations),
                # what plays now is one clip: a rig's motion and its face's shape keys stay in step in the engine
                **({"export_animation_mode": "ACTIVE_ACTIONS"} if animations else {}),
            )
        finally:
            for o, loc in shifted:
                o.location = loc
            if shifted:
                bpy.context.view_layer.update()
            for o, was in previous:
                try:
                    o.select_set(was)
                except Exception:
                    pass
            view_layer.objects.active = previous_active
        if "FINISHED" not in result or not path.exists():
            raise ModelingError("The glTF exporter did not write a file (is the glTF add-on enabled?).")
        tris = 0
        depsgraph = bpy.context.evaluated_depsgraph_get()
        for o in objs:
            if o.type == "MESH":
                ev = o.evaluated_get(depsgraph)
                mesh = ev.to_mesh()
                mesh.calc_loop_triangles()
                tris += len(mesh.loop_triangles)
                ev.to_mesh_clear()
        out = {
            "path": str(path), "filename": name, "bytes": path.stat().st_size, "objects": [o.name for o in objs],
            "triangle_count": tris, "format": "GLB", "y_up": bool(y_up), "recentered": bool(recenter),
        }
        if tris > 5000:
            out["warning"] = f"{tris} triangles is heavy for a game prop; consider a lower-poly version."
        return out
