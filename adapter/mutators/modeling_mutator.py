"""Modeling mutators: build and edit meshes without arbitrary Python (no exec/eval).

Every operation is an allow-listed, bounded, undoable step: create_mesh (own vertices and faces), mesh_edit
(extrude / inset / bevel / subdivide ... on faces picked by normal), join, parent, apply transform, set origin,
and glTF export into a configured folder. Blender Data API and BMesh only; operators are used solely where
Blender offers no data-level equivalent (object join, glTF export).
"""

import math
from typing import Any, Dict, List, Optional, Sequence

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector

from adapter.mutators._common import (
    DIRECTION_AXES,
    FILENAME_RX,
    MAX_FACES,
    MAX_NAME_LEN,
    MAX_RESULT_VERTICES,
    MAX_VERTICES,
    ModelingError,
    _bounds,
    _link,
    _mesh_object,
    _summary,
    _unique_mesh,
    _vec3,
    as_list,
)
from adapter.mutators.export_mutator import ExportMutator
from adapter.mutators.mesh_edit_mutator import MeshEditMutator
from adapter.mutators.spec_mutator import SpecMutator
from adapter.mutators.undo_manager import push_undo_step


class ModelingMutator:
    # ------------------------------------------------------------------ create_mesh
    @classmethod
    def create_mesh(cls, vertices: Any, faces: Any, name: Optional[str] = None, location: Any = None, rotation: Any = None,
                    scale: Any = None, smooth: bool = False) -> Dict[str, Any]:
        vertices = as_list(vertices)
        if not isinstance(vertices, list) or not vertices:
            raise ModelingError("vertices must be a non-empty list of [x, y, z] points.")
        faces = as_list(faces)
        if not isinstance(faces, list) or not faces:
            raise ModelingError("faces must be a non-empty list of vertex-index lists.")
        if len(vertices) > MAX_VERTICES or len(faces) > MAX_FACES:
            raise ModelingError(f"Too large: at most {MAX_VERTICES} vertices and {MAX_FACES} faces per call.")
        verts = [tuple(_vec3(v, f"vertices[{i}]")) for i, v in enumerate(vertices)]
        polys: List[tuple] = []
        for i, f in enumerate(faces):
            if not isinstance(f, (list, tuple)) or not 3 <= len(f) <= 8:
                raise ModelingError(f"faces[{i}] must list 3 to 8 vertex indices.")
            try:
                idx = [int(k) for k in f]
            except (TypeError, ValueError):
                raise ModelingError(f"faces[{i}] must contain integer indices.")
            if len(set(idx)) != len(idx):
                raise ModelingError(f"faces[{i}] repeats a vertex index.")
            if min(idx) < 0 or max(idx) >= len(verts):
                raise ModelingError(f"faces[{i}] uses an index outside 0..{len(verts) - 1}.")
            polys.append(tuple(idx))
        base = name.strip()[:MAX_NAME_LEN] if isinstance(name, str) and name.strip() else "Mesh"
        mesh = bpy.data.meshes.new(f"{base}_mesh")
        mesh.from_pydata(verts, [], polys)
        mesh.validate(clean_customdata=False)
        mesh.update()
        if smooth:
            for poly in mesh.polygons:
                poly.use_smooth = True
        obj = bpy.data.objects.new(base, mesh)
        _link(obj)
        if location is not None:
            obj.location = _vec3(location, "location")
        if rotation is not None:
            r = _vec3(rotation, "rotation")
            obj.rotation_euler = Euler((r.x, r.y, r.z), "XYZ")
        if scale is not None:
            obj.scale = _vec3(scale, "scale")
        bpy.context.view_layer.update()
        push_undo_step(f"AI: Create mesh ({obj.name})")
        out = _summary(obj)
        out["created"] = True
        return out

    # ------------------------------------------------------------------ lofted solids (delegated to MeshEditMutator)
    @classmethod
    def _loft(cls, ring0: Sequence[Vector], ring1: Sequence[Vector], base: str, cap: bool, smooth: bool,
              location: Any, rotation: Any, scale: Any, undo_label: str) -> "bpy.types.Object":
        return MeshEditMutator._loft(ring0, ring1, base, cap, smooth, location, rotation, scale, undo_label)

    @classmethod
    def create_extrusion(cls, profile: Any, axis: str = "Y", start: float = 0.0, end: float = 1.0, taper: float = 1.0,
                         cap: bool = True, name: Optional[str] = None, location: Any = None, rotation: Any = None,
                         scale: Any = None, smooth: bool = False) -> Dict[str, Any]:
        """Extrude a 2D outline along an axis: a gable roof, a truck body, a building wing in one call."""
        return MeshEditMutator.create_extrusion(
            profile=profile, axis=axis, start=start, end=end, taper=taper,
            cap=cap, name=name, location=location, rotation=rotation, scale=scale, smooth=smooth,
        )

    @classmethod
    def create_beam(cls, start: Any, end: Any, width: float = 0.1, thickness: Optional[float] = None, shape: str = "BOX",
                    segments: int = 12, end_width: Optional[float] = None, end_thickness: Optional[float] = None,
                    up: Any = None, name: Optional[str] = None, smooth: bool = False) -> Dict[str, Any]:
        """A straight bar between two points (a beam, brace, pole, axle, wheel, pipe): BOX or CYLINDER, optionally tapered."""
        p0, p1 = _vec3(start, "start"), _vec3(end, "end")
        d = p1 - p0
        length = d.length
        if length < 1e-6:
            raise ModelingError("start and end are the same point.")
        d = d / length
        try:
            w0 = float(width)
            t0 = float(thickness) if thickness is not None else w0
            w1 = float(end_width) if end_width is not None else w0
            t1 = float(end_thickness) if end_thickness is not None else t0
        except (TypeError, ValueError):
            raise ModelingError("width, thickness, end_width and end_thickness must be numbers.")
        if not all(math.isfinite(x) and x > 0 for x in (w0, t0, w1, t1)):
            raise ModelingError("width and thickness must be greater than 0.")
        kind = str(shape).strip().upper()
        if kind not in ("BOX", "CYLINDER"):
            raise ModelingError("shape must be BOX or CYLINDER.")
        ref = _vec3(up, "up") if up is not None else Vector((0, 0, 1))
        if ref.length < 1e-9:
            raise ModelingError("up must not be the zero vector.")
        ref.normalize()
        if abs(d.dot(ref)) > 0.999:   # beam parallel to the reference: pick another one
            ref = Vector((1, 0, 0)) if abs(d.x) < 0.9 else Vector((0, 1, 0))
        side = d.cross(ref).normalized()   # the width runs along this axis
        nrm = side.cross(d).normalized()   # the thickness runs along this one
        if kind == "BOX":
            corners = [(-1, -1), (-1, 1), (1, 1), (1, -1)]
        else:
            n = max(3, min(48, int(segments)))
            corners = [(math.cos(2 * math.pi * i / n), math.sin(2 * math.pi * i / n)) for i in range(n)]
        # unit corners are +-1 (box) or on the unit circle; half the size makes width / thickness the full extent
        ring0 = [p0 + side * (cu * w0 * 0.5) + nrm * (cv * t0 * 0.5) for cu, cv in corners]
        ring1 = [p1 + side * (cu * w1 * 0.5) + nrm * (cv * t1 * 0.5) for cu, cv in corners]
        base = name.strip()[:MAX_NAME_LEN] if isinstance(name, str) and name.strip() else "Beam"
        obj = cls._loft(ring0, ring1, base, True, bool(smooth), None, None, None, "AI: Create beam")
        out = _summary(obj)
        out["created"] = True
        out["length"] = round(length, 4)
        return out

    @classmethod
    def loft_profiles(cls, profiles: Any, heights: Any = None, axis: str = "Z", cap: bool = True,
                      name: Optional[str] = None, location: Any = None, rotation: Any = None,
                      scale: Any = None, smooth: bool = False) -> Dict[str, Any]:
        """A closed or open solid lofted through N >= 2 cross-section rings of equal vertex count."""
        return MeshEditMutator.loft_profiles(
            profiles=profiles, heights=heights, axis=axis, cap=cap,
            name=name, location=location, rotation=rotation, scale=scale, smooth=smooth,
        )

    # ------------------------------------------------------------------ mesh_edit (delegated to MeshEditMutator)
    OPERATIONS = MeshEditMutator.OPERATIONS
    AXES = MeshEditMutator.AXES

    @classmethod
    def _select_faces(cls, bm: "bmesh.types.BMesh", selector: Any, obj: Any = None) -> List["bmesh.types.BMFace"]:
        return MeshEditMutator._select_faces(bm, selector, obj)

    @classmethod
    def mesh_edit(cls, object_name: str, operation: str, faces: Any = None, distance: Optional[float] = None,
                  thickness: Optional[float] = None, depth: Optional[float] = None, width: Optional[float] = None,
                  segments: Optional[int] = None, cuts: Optional[int] = None, merge_distance: Optional[float] = None,
                  sharp_angle: Optional[float] = None, top_scale: Optional[float] = None, axis: Any = None,
                  position: Optional[float] = None, keep: Any = None, faces_b: Any = None, angle: Optional[float] = None,
                  by: Any = None) -> Dict[str, Any]:
        return MeshEditMutator.mesh_edit(
            object_name=object_name, operation=operation, faces=faces, distance=distance,
            thickness=thickness, depth=depth, width=width, segments=segments, cuts=cuts,
            merge_distance=merge_distance, sharp_angle=sharp_angle, top_scale=top_scale,
            axis=axis, position=position, keep=keep, faces_b=faces_b, angle=angle, by=by,
        )

    @classmethod
    def _object_level_edit(cls, obj: "bpy.types.Object", op: str, by: Any) -> Dict[str, Any]:
        return MeshEditMutator._object_level_edit(obj, op, by)

    # ------------------------------------------------------------------ join / parent / transform / origin
    @classmethod
    def join_objects(cls, object_names: Any, target_name: str, new_name: Optional[str] = None) -> Dict[str, Any]:
        object_names = as_list(object_names)
        if not isinstance(object_names, list) or not object_names:
            raise ModelingError("object_names must be a non-empty list of mesh object names.")
        target = _mesh_object(target_name)
        sources = []
        for n in object_names:
            obj = _mesh_object(n)
            if obj is not target:
                sources.append(obj)
        if not sources:
            raise ModelingError("Nothing to join: list at least one object besides the target.")
        if target.data.users > 1:
            target.data = target.data.copy()
        selected = sources + [target]
        with bpy.context.temp_override(active_object=target, object=target, selected_objects=selected,
                                       selected_editable_objects=selected):
            result = bpy.ops.object.join()
        if "FINISHED" not in result:
            raise ModelingError("Blender refused to join these objects.")
        if new_name and new_name.strip():
            target.name = new_name.strip()[:MAX_NAME_LEN]
        bpy.context.view_layer.update()
        push_undo_step(f"AI: Join into {target.name}")
        out = _summary(target)
        out["joined"] = [str(n) for n in object_names]
        return out

    @classmethod
    def parent_object(cls, child_name: str, parent_name: Optional[str], keep_transform: bool = True) -> Dict[str, Any]:
        child = bpy.data.objects.get(str(child_name).strip()) if child_name else None
        if child is None:
            raise ModelingError(f"Object '{child_name}' not found.")
        if not parent_name or str(parent_name).strip().upper() in ("", "NONE"):
            world = child.matrix_world.copy()
            child.parent = None
            if keep_transform:
                child.matrix_world = world
            push_undo_step(f"AI: Unparent {child.name}")
            return {"object_name": child.name, "parent": None}
        parent = bpy.data.objects.get(str(parent_name).strip())
        if parent is None:
            raise ModelingError(f"Parent '{parent_name}' not found.")
        if parent is child:
            raise ModelingError("An object cannot be its own parent.")
        p = parent
        while p is not None:
            if p is child:
                raise ModelingError("That would create a parent loop.")
            p = p.parent
        world = child.matrix_world.copy()
        child.parent = parent
        child.matrix_parent_inverse = parent.matrix_world.inverted()
        if not keep_transform:
            child.matrix_parent_inverse = Matrix.Identity(4)
        else:
            child.matrix_world = world
        bpy.context.view_layer.update()
        push_undo_step(f"AI: Parent {child.name} to {parent.name}")
        return {"object_name": child.name, "parent": parent.name,
                "location": [round(v, 4) for v in child.location]}

    @classmethod
    def apply_transform(cls, object_name: str, location: bool = False, rotation: bool = True, scale: bool = True) -> Dict[str, Any]:
        obj = _mesh_object(object_name)
        if obj.parent is not None:
            raise ModelingError("Parented objects are not supported here; unparent first (parent_object with parent_name NONE).")
        mesh = _unique_mesh(obj)
        loc = Vector(obj.location) if location else Vector((0, 0, 0))
        rot = obj.rotation_euler.copy() if rotation else Euler((0, 0, 0), "XYZ")
        sca = Vector(obj.scale) if scale else Vector((1, 1, 1))
        matrix = Matrix.LocRotScale(loc, rot, sca)
        mesh.transform(matrix)
        mesh.update()
        if location:
            obj.location = (0, 0, 0)
        if rotation:
            obj.rotation_euler = (0, 0, 0)
        if scale:
            obj.scale = (1, 1, 1)
        bpy.context.view_layer.update()
        push_undo_step(f"AI: Apply transform ({obj.name})")
        return _summary(obj)

    @classmethod
    def place_on_socket(cls, object_name: str, target_object: str, socket_name: Optional[str] = None,
                        socket_location: Any = None, relative_rotation: Any = None,
                        relative_scale: Any = None, parent: bool = True) -> Dict[str, Any]:
        """Attach an object to a predefined socket or local offset on target_object."""
        return SpecMutator.place_on_socket(
            object_name=object_name, target_object=target_object, socket_name=socket_name,
            socket_location=socket_location, relative_rotation=relative_rotation,
            relative_scale=relative_scale, parent=parent,
        )

    @classmethod
    def create_from_spec(cls, spec: Any, name: Optional[str] = None) -> Dict[str, Any]:
        """Compile a high-level AssetSpec IR into a complete, mathematically coupled 3D asset in Blender."""
        return SpecMutator.create_from_spec(spec=spec, name=name)

    ORIGINS = ("BOTTOM_CENTER", "GEOMETRY_CENTER", "BOUNDS_CENTER", "WORLD_ORIGIN")

    @classmethod
    def set_origin(cls, object_name: str, mode: str = "BOTTOM_CENTER") -> Dict[str, Any]:
        m = str(mode or "").strip().upper()
        if m not in cls.ORIGINS:
            raise ModelingError(f"mode must be one of {list(cls.ORIGINS)}.")
        obj = _mesh_object(object_name)
        if obj.parent is not None:
            raise ModelingError("Parented objects are not supported here; unparent first.")
        mesh = _unique_mesh(obj)
        lo, hi = _bounds(mesh)
        if m == "BOTTOM_CENTER":
            offset = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
        elif m == "BOUNDS_CENTER":
            offset = (lo + hi) / 2
        elif m == "GEOMETRY_CENTER":
            n = len(mesh.vertices) or 1
            offset = sum((v.co for v in mesh.vertices), Vector((0, 0, 0))) / n
        else:  # WORLD_ORIGIN: keep geometry where it is in world space, put the origin at (0, 0, 0)
            offset = obj.matrix_world.inverted() @ Vector((0, 0, 0))
        mesh.transform(Matrix.Translation(-offset))
        mesh.update()
        obj.location = obj.matrix_world @ offset if m != "WORLD_ORIGIN" else Vector((0, 0, 0))
        bpy.context.view_layer.update()
        push_undo_step(f"AI: Set origin {m} ({obj.name})")
        out = _summary(obj)
        out["origin_mode"] = m
        return out

    # ------------------------------------------------------------------ export (delegated to ExportMutator)
    @classmethod
    def export_gltf(cls, object_names: Any, filename: str, export_dir: str, apply_modifiers: bool = True,
                    include_materials: bool = True, y_up: bool = True, recenter: bool = True,
                    animations: bool = False, overwrite: bool = False) -> Dict[str, Any]:
        return ExportMutator.export_gltf(
            object_names=object_names, filename=filename, export_dir=export_dir,
            apply_modifiers=apply_modifiers, include_materials=include_materials,
            y_up=y_up, recenter=recenter, animations=animations, overwrite=overwrite,
        )


    # ------------------------------------------------------------------ shape modifiers
    SHAPE_MODIFIERS = ("MIRROR", "ARRAY", "SOLIDIFY", "DECIMATE", "TRIANGULATE")

    @classmethod
    def add_shape_modifier(cls, name: str, modifier_type: str, axes: Any = None, count: Optional[int] = None,
                           relative_offset: Any = None, thickness: Optional[float] = None,
                           ratio: Optional[float] = None, modifier_name: Optional[str] = None) -> Dict[str, Any]:
        kind = str(modifier_type or "").strip().upper()
        if kind not in cls.SHAPE_MODIFIERS:
            raise ModelingError(f"modifier_type must be one of {list(cls.SHAPE_MODIFIERS)}.")
        obj = _mesh_object(name)
        # Validate everything before touching the modifier stack (a bad call must change nothing).
        info: Dict[str, Any] = {}
        wanted: List[str] = []
        offset = Vector((1.0, 0.0, 0.0))
        n = 2
        t = 0.02
        r = 0.5
        if kind == "MIRROR":
            wanted = [str(a).strip().upper() for a in (axes if isinstance(axes, list) and axes else ["X"])]
            if any(a not in ("X", "Y", "Z") for a in wanted):
                raise ModelingError("axes must be a list of X, Y and/or Z.")
            info["axes"] = wanted
        elif kind == "ARRAY":
            n = int(count if count is not None else 2)
            if not 2 <= n <= 64:
                raise ModelingError("count must be between 2 and 64.")
            if relative_offset is not None:
                offset = _vec3(relative_offset, "relative_offset")
            info.update({"count": n, "relative_offset": [round(v, 4) for v in offset]})
        elif kind == "SOLIDIFY":
            t = float(thickness if thickness is not None else 0.02)
            if t == 0 or not math.isfinite(t):
                raise ModelingError("thickness must be a non-zero number (meters).")
            info["thickness"] = t
        elif kind == "DECIMATE":
            r = float(ratio if ratio is not None else 0.5)
            if not 0.02 <= r <= 1.0:
                raise ModelingError("ratio must be between 0.02 and 1.0.")
            info["ratio"] = r
        label = modifier_name.strip()[:MAX_NAME_LEN] if isinstance(modifier_name, str) and modifier_name.strip() else kind.capitalize()
        existing = obj.modifiers.get(label)
        mod = existing if existing is not None and existing.type == kind else obj.modifiers.new(name=label, type=kind)
        if kind == "MIRROR":
            for i, letter in enumerate(("X", "Y", "Z")):
                mod.use_axis[i] = letter in wanted
            mod.use_clip = True
            mod.use_mirror_merge = True
            mod.merge_threshold = 0.001
        elif kind == "ARRAY":
            mod.count = n
            mod.use_relative_offset = True
            mod.relative_offset_displace = offset
        elif kind == "SOLIDIFY":
            mod.thickness = t
        elif kind == "DECIMATE":
            mod.decimate_type = "COLLAPSE"
            mod.ratio = r
        bpy.context.view_layer.update()
        push_undo_step(f"AI: Add {kind} modifier on {obj.name}")
        out = {"object_name": obj.name, "modifier_name": mod.name, "modifier_type": kind, "exists": True}
        out.update(info)
        depsgraph = bpy.context.evaluated_depsgraph_get()
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        mesh.calc_loop_triangles()
        out["evaluated_triangle_count"] = len(mesh.loop_triangles)
        evaluated.to_mesh_clear()
        return out

    # ------------------------------------------------------------------ view
    VIEW_DIRECTIONS = {
        "FRONT": (math.pi / 2, 0.0, 0.0),
        "BACK": (math.pi / 2, 0.0, math.pi),
        "RIGHT": (math.pi / 2, 0.0, math.pi / 2),
        "LEFT": (math.pi / 2, 0.0, -math.pi / 2),
        "TOP": (0.0, 0.0, 0.0),
        "ISO": (math.radians(62), 0.0, math.radians(38)),
    }

    @classmethod
    def frame_view(cls, object_names: Any = None, direction: str = "ISO", shading: Optional[str] = None,
                   overlays: Optional[bool] = None) -> Dict[str, Any]:
        from adapter.readers.viewport_reader import ViewportReader

        key = str(direction or "ISO").strip().upper()
        if key not in cls.VIEW_DIRECTIONS:
            raise ModelingError(f"direction must be one of {sorted(cls.VIEW_DIRECTIONS)}.")
        if object_names:
            object_names = as_list(object_names)
            if not isinstance(object_names, list):
                raise ModelingError("object_names must be a list of names.")
            objs = []
            for n in object_names:
                o = bpy.data.objects.get(str(n).strip())
                if o is None:
                    raise ModelingError(f"Object '{n}' not found.")
                objs.append(o)
        else:
            objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        space, _region = ViewportReader()._resolve_view3d_context()
        r3d = space.region_3d
        points = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
        if points:
            lo = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
            hi = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
            center = (lo + hi) / 2
            radius = max((hi - lo).length / 2, 0.25)
        else:
            center, radius = Vector((0, 0, 0)), 3.0
        rx, ry, rz = cls.VIEW_DIRECTIONS[key]
        r3d.view_perspective = "PERSP"
        r3d.view_location = center
        r3d.view_rotation = Euler((rx, ry, rz), "XYZ").to_quaternion()
        r3d.view_distance = radius * 2.3
        if shading is not None:
            mode = str(shading).strip().upper()
            if mode not in ("SOLID", "MATERIAL", "WIREFRAME"):
                raise ModelingError("shading must be SOLID, MATERIAL or WIREFRAME.")
            space.shading.type = mode
        if overlays is not None:
            space.overlay.show_overlays = bool(overlays)
        return {"direction": key, "objects": [o.name for o in objs][:50], "center": [round(v, 3) for v in center],
                "radius": round(radius, 3), "shading": space.shading.type, "overlays": bool(space.overlay.show_overlays)}
