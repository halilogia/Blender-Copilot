"""Mesh editing, extrusion, and lofting mutators for Blender Copilot.

Uses bpy/bmesh only on the Blender main thread.
"""

import math
from typing import Any, Dict, List, Optional, Sequence

import bmesh
import bpy
from mathutils import Euler, Vector

from adapter.mutators._common import (
    DIRECTION_AXES,
    MAX_NAME_LEN,
    MAX_RESULT_VERTICES,
    MAX_VERTICES,
    ModelingError,
    _isolated_selection,
    _link,
    _mesh_object,
    _summary,
    _unique_mesh,
    _vec3,
    as_list,
)
from adapter.mutators.undo_manager import push_undo_step


class MeshEditMutator:
    """Extrusion, multi-profile lofting, and allow-listed BMesh/object-level mesh editing."""

    OPERATIONS = (
        "EXTRUDE_FACES", "INSET_FACES", "BEVEL_EDGES", "SUBDIVIDE", "TRIANGULATE", "RECALC_NORMALS",
        "MERGE_BY_DISTANCE", "SCALE_TO_HEIGHT_TAPER", "FLIP_NORMALS", "DELETE_FACES", "DISSOLVE_PLANAR",
        "LOOP_CUT", "KNIFE_PLANE", "BRIDGE_FACES", "SEPARATE", "APPLY_MODIFIERS",
    )
    AXES = {"X": 0, "Y": 1, "Z": 2}

    @classmethod
    def _loft(cls, ring0: Sequence[Vector], ring1: Sequence[Vector], base: str, cap: bool, smooth: bool,
              location: Any, rotation: Any, scale: Any, undo_label: str) -> "bpy.types.Object":
        """A closed solid from two rings of equal size: side quads plus (optionally) both end caps, normals pointing out."""
        if len(ring0) != len(ring1) or len(ring0) < 3:
            raise ModelingError("A solid needs two rings of at least three points each.")
        if len(ring0) * 2 > MAX_VERTICES:
            raise ModelingError(f"Too large: at most {MAX_VERTICES} vertices per call.")
        bm = bmesh.new()
        try:
            a = [bm.verts.new(tuple(p)) for p in ring0]
            b = [bm.verts.new(tuple(p)) for p in ring1]
            n = len(a)
            for i in range(n):
                j = (i + 1) % n
                bm.faces.new((a[i], a[j], b[j], b[i]))
            if cap:
                bm.faces.new(a[::-1])
                bm.faces.new(b)
            bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
            mesh = bpy.data.meshes.new(f"{base}_mesh")
            bm.to_mesh(mesh)
        finally:
            bm.free()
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
        push_undo_step(f"{undo_label} ({obj.name})")
        return obj

    @classmethod
    def create_extrusion(cls, profile: Any, axis: str = "Y", start: float = 0.0, end: float = 1.0, taper: float = 1.0,
                         cap: bool = True, name: Optional[str] = None, location: Any = None, rotation: Any = None,
                         scale: Any = None, smooth: bool = False) -> Dict[str, Any]:
        """Extrude a 2D outline along an axis: a gable roof, a truck body, a building wing in one call."""
        pts = as_list(profile)
        if not isinstance(pts, list) or not 3 <= len(pts) <= 64:
            raise ModelingError("profile must be a list of 3 to 64 [u, v] points (the outline, in order around it).")
        poly: List[tuple] = []
        for i, p in enumerate(pts):
            if isinstance(p, dict) and len(p) == 1:
                p = next(iter(p.values()))
            if not isinstance(p, (list, tuple)) or len(p) != 2:
                raise ModelingError(f"profile[{i}] must be [u, v].")
            try:
                u, v = float(p[0]), float(p[1])
            except (TypeError, ValueError):
                raise ModelingError(f"profile[{i}] must contain numbers only.")
            if not (math.isfinite(u) and math.isfinite(v)):
                raise ModelingError(f"profile[{i}] must be finite numbers.")
            poly.append((u, v))
        ax = str(axis).strip().upper().lstrip("+")
        if ax not in ("X", "Y", "Z"):
            raise ModelingError("axis must be X, Y or Z: the direction the outline is extruded along.")
        try:
            a0, a1, k = float(start), float(end), float(taper)
        except (TypeError, ValueError):
            raise ModelingError("start, end and taper must be numbers.")
        if not all(math.isfinite(x) for x in (a0, a1, k)) or a0 == a1:
            raise ModelingError("start and end must be different finite numbers.")
        if k <= 0:
            raise ModelingError("taper must be greater than 0 (1 = straight; 0.5 = the far end is half size).")

        def place(u: float, v: float, a: float) -> Vector:
            # axis Y: outline in the XZ plane; axis X: in the YZ plane; axis Z: in the XY plane
            return Vector((u, a, v)) if ax == "Y" else Vector((a, u, v)) if ax == "X" else Vector((u, v, a))

        cu = sum(p[0] for p in poly) / len(poly)
        cv = sum(p[1] for p in poly) / len(poly)
        ring0 = [place(u, v, a0) for u, v in poly]
        ring1 = [place(cu + (u - cu) * k, cv + (v - cv) * k, a1) for u, v in poly]
        base = name.strip()[:MAX_NAME_LEN] if isinstance(name, str) and name.strip() else "Extrusion"
        obj = cls._loft(ring0, ring1, base, bool(cap), bool(smooth), location, rotation, scale, "AI: Create extrusion")
        out = _summary(obj)
        out["created"] = True
        return out

    @classmethod
    def loft_profiles(cls, profiles: Any, heights: Any = None, axis: str = "Z", cap: bool = True,
                      name: Optional[str] = None, location: Any = None, rotation: Any = None,
                      scale: Any = None, smooth: bool = False) -> Dict[str, Any]:
        """A closed or open solid lofted through N >= 2 cross-section rings of equal vertex count.

        Ideal for aerodynamic bodies, bottles, hulls, aircraft fuselages, columns, and organic transitions.
        Each profile is a ring of points. If points are 3D [x, y, z], they define 3D loops directly.
        If points are 2D [u, v], heights (list of numbers) places each ring along axis (X, Y, or Z).
        """
        raw_profiles = as_list(profiles)
        if not isinstance(raw_profiles, list) or len(raw_profiles) < 2:
            raise ModelingError("profiles must be a list of at least 2 profile rings.")

        raw_heights = as_list(heights) if heights is not None else None
        ax = str(axis).strip().upper().lstrip("+")
        if ax not in ("X", "Y", "Z"):
            raise ModelingError("axis must be X, Y or Z.")

        def make_pt(u: float, v: float, a: float) -> Vector:
            return Vector((u, a, v)) if ax == "Y" else Vector((a, u, v)) if ax == "X" else Vector((u, v, a))

        parsed_rings: List[List[Vector]] = []
        for r_idx, r in enumerate(raw_profiles):
            pts = r
            h = None
            if isinstance(r, dict) and ("points" in r or "vertices" in r):
                pts = r.get("points") or r.get("vertices")
                h_val = r.get("height", r.get("position", r.get("z")))
                if h_val is not None:
                    try:
                        h = float(h_val)
                    except (TypeError, ValueError) as err:
                        raise ModelingError(f"Profile {r_idx} height must be a number, got '{h_val}': {err}")
            if h is None and raw_heights is not None and r_idx < len(raw_heights):
                try:
                    h = float(raw_heights[r_idx])
                except (TypeError, ValueError) as err:
                    raise ModelingError(f"heights[{r_idx}] must be a number, got '{raw_heights[r_idx]}': {err}")

            pts_list = as_list(pts)
            if not isinstance(pts_list, list) or len(pts_list) < 3:
                raise ModelingError(f"Profile ring {r_idx} must contain at least 3 points.")

            ring_vecs: List[Vector] = []
            for p_idx, p in enumerate(pts_list):
                if isinstance(p, dict) and len(p) == 1:
                    p = next(iter(p.values()))
                if not isinstance(p, (list, tuple)):
                    raise ModelingError(f"Profile {r_idx} point {p_idx} must be a list of coordinates.")
                if len(p) == 2:
                    if h is None:
                        raise ModelingError(f"2D profile points [u, v] require heights parameter (none given for ring {r_idx}).")
                    try:
                        u, v = float(p[0]), float(p[1])
                    except (TypeError, ValueError) as err:
                        raise ModelingError(f"Profile {r_idx} point {p_idx} must contain numbers only: {err}")
                    if not (math.isfinite(u) and math.isfinite(v)):
                        raise ModelingError(f"Profile {r_idx} point {p_idx} must be finite numbers.")
                    ring_vecs.append(make_pt(u, v, h))
                elif len(p) == 3:
                    ring_vecs.append(_vec3(p, f"profile[{r_idx}][{p_idx}]"))
                else:
                    raise ModelingError(f"Profile {r_idx} point {p_idx} must have 2 or 3 coordinates.")
            parsed_rings.append(ring_vecs)

        k = len(parsed_rings[0])
        for r_idx, r in enumerate(parsed_rings):
            if len(r) != k:
                raise ModelingError(f"All profile rings must have the same number of points. Ring 0 has {k}, but ring {r_idx} has {len(r)}.")

        if len(parsed_rings) * k > MAX_VERTICES:
            raise ModelingError(f"Too large: at most {MAX_VERTICES} vertices per call.")

        bm = bmesh.new()
        try:
            bm_rings = []
            for r in parsed_rings:
                bm_rings.append([bm.verts.new(tuple(v)) for v in r])
            bm.verts.ensure_lookup_table()

            # Bridge consecutive rings with quad strips
            for r in range(len(parsed_rings) - 1):
                r0 = bm_rings[r]
                r1 = bm_rings[r + 1]
                for i in range(k):
                    j = (i + 1) % k
                    bm.faces.new((r0[i], r0[j], r1[j], r1[i]))

            # End caps
            if cap:
                bm.faces.new(bm_rings[0][::-1])
                bm.faces.new(bm_rings[-1])

            bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
            base = name.strip()[:MAX_NAME_LEN] if isinstance(name, str) and name.strip() else "Loft"
            mesh = bpy.data.meshes.new(f"{base}_mesh")
            bm.to_mesh(mesh)
        finally:
            bm.free()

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
        push_undo_step(f"AI: Loft profiles ({obj.name})")
        out = _summary(obj)
        out["created"] = True
        out["profile_count"] = len(parsed_rings)
        out["points_per_profile"] = k
        return out

    @classmethod
    def _select_faces(cls, bm: "bmesh.types.BMesh", selector: Any, obj: Any = None) -> List["bmesh.types.BMFace"]:
        """Faces by normal direction, and/or material, area, nearness to a point (all given conditions must hold)."""
        if selector in (None, {}, "ALL"):
            return list(bm.faces)
        if not isinstance(selector, dict):
            raise ModelingError("faces selector must be an object like {\"direction\": \"+Z\", \"threshold\": 0.9}.")
        bm.faces.ensure_lookup_table()
        picked = list(bm.faces)
        if selector.get("material") is not None:
            want = selector["material"]
            names = [s.material.name if s.material else "" for s in obj.material_slots] if obj is not None else []
            if isinstance(want, str) and not want.strip().lstrip("-").isdigit():
                if want not in names:
                    raise ModelingError(f"material '{want}' is not on this object (slots: {names}).")
                index = names.index(want)
            else:
                index = int(want)
            picked = [f for f in picked if f.material_index == index]
        if selector.get("min_area") is not None:
            picked = [f for f in picked if f.calc_area() >= float(selector["min_area"])]
        if selector.get("max_area") is not None:
            picked = [f for f in picked if f.calc_area() <= float(selector["max_area"])]
        if selector.get("near") is not None:
            point = _vec3(selector["near"], "near")
            radius = float(selector.get("radius", 0.25))
            picked = [f for f in picked if (f.calc_center_median() - point).length <= radius]
        direction = selector.get("direction")
        threshold = float(selector.get("threshold", 0.9))
        if direction is None:
            return picked
        if isinstance(direction, str):
            key = direction.strip().upper()
            if key not in DIRECTION_AXES:
                raise ModelingError(f"direction must be one of {sorted(DIRECTION_AXES)} or a [x, y, z] vector.")
            axis = Vector(DIRECTION_AXES[key])
        else:
            axis = _vec3(direction, "direction")
            if axis.length == 0:
                raise ModelingError("direction must not be a zero vector.")
            axis.normalize()
        return [f for f in picked if f.normal.dot(axis) >= threshold]

    @classmethod
    def mesh_edit(cls, object_name: str, operation: str, faces: Any = None, distance: Optional[float] = None,
                  thickness: Optional[float] = None, depth: Optional[float] = None, width: Optional[float] = None,
                  segments: Optional[int] = None, cuts: Optional[int] = None, merge_distance: Optional[float] = None,
                  sharp_angle: Optional[float] = None, top_scale: Optional[float] = None, axis: Any = None,
                  position: Optional[float] = None, keep: Any = None, faces_b: Any = None, angle: Optional[float] = None,
                  by: Any = None) -> Dict[str, Any]:
        op = str(operation or "").strip().upper()
        if op not in cls.OPERATIONS:
            raise ModelingError(f"operation must be one of {list(cls.OPERATIONS)}.")
        obj = _mesh_object(object_name)
        mesh = _unique_mesh(obj)
        if op in ("SEPARATE", "APPLY_MODIFIERS"):
            return cls._object_level_edit(obj, op, by)
        bm = bmesh.new()
        try:
            bm.from_mesh(mesh)
            bm.faces.ensure_lookup_table()
            touched = 0
            if op in ("EXTRUDE_FACES", "INSET_FACES"):
                picked = cls._select_faces(bm, faces, obj)
                if not picked:
                    raise ModelingError("No face matches the selector (check direction / threshold).")
                touched = len(picked)
                if op == "EXTRUDE_FACES":
                    dist = float(distance if distance is not None else 0.2)
                    normal = Vector((0, 0, 0))
                    for f in picked:
                        normal += f.normal
                    normal = normal.normalized() if normal.length > 1e-9 else Vector((0, 0, 1))
                    res = bmesh.ops.extrude_face_region(bm, geom=picked)
                    new_verts = [g for g in res["geom"] if isinstance(g, bmesh.types.BMVert)]
                    bmesh.ops.translate(bm, vec=normal * dist, verts=new_verts)
                else:
                    t = float(thickness if thickness is not None else 0.05)
                    if t <= 0:
                        raise ModelingError("thickness must be positive.")
                    bmesh.ops.inset_region(bm, faces=picked, thickness=t, depth=float(depth or 0.0), use_even_offset=True)
            elif op == "BEVEL_EDGES":
                w = float(width if width is not None else 0.03)
                if w <= 0:
                    raise ModelingError("width must be positive.")
                seg = int(segments if segments is not None else 2)
                if not 1 <= seg <= 8:
                    raise ModelingError("segments must be between 1 and 8.")
                if sharp_angle is not None:
                    limit = math.radians(float(sharp_angle))
                    edges = [e for e in bm.edges if e.is_manifold and e.calc_face_angle(0.0) >= limit]
                else:
                    edges = list(bm.edges)
                if not edges:
                    raise ModelingError("No edge matches (lower sharp_angle).")
                touched = len(edges)
                bmesh.ops.bevel(bm, geom=edges, offset=w, segments=seg, affect="EDGES")
            elif op == "SUBDIVIDE":
                n = int(cuts if cuts is not None else 1)
                if not 1 <= n <= 4:
                    raise ModelingError("cuts must be between 1 and 4.")
                touched = len(bm.edges)
                bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=n, use_grid_fill=True)
            elif op == "TRIANGULATE":
                touched = len(bm.faces)
                bmesh.ops.triangulate(bm, faces=list(bm.faces))
            elif op == "RECALC_NORMALS":
                touched = len(bm.faces)
                bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
            elif op == "MERGE_BY_DISTANCE":
                d = float(merge_distance if merge_distance is not None else 0.0001)
                if d < 0:
                    raise ModelingError("merge_distance must not be negative.")
                before = len(bm.verts)
                bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=d)
                touched = before - len(bm.verts)
            elif op in ("FLIP_NORMALS", "DELETE_FACES"):
                picked = cls._select_faces(bm, faces, obj)
                if not picked:
                    raise ModelingError("No face matches the selector (check direction / threshold / material / near).")
                touched = len(picked)
                if op == "FLIP_NORMALS":
                    bmesh.ops.reverse_faces(bm, faces=picked)
                else:
                    if len(picked) == len(bm.faces):
                        raise ModelingError("That would delete every face; narrow the selector.")
                    bmesh.ops.delete(bm, geom=picked, context="FACES")
            elif op == "DISSOLVE_PLANAR":
                limit = float(angle if angle is not None else 5.0)
                if not 0.0 <= limit <= 90.0:
                    raise ModelingError("angle must be between 0 and 90 degrees.")
                before = len(bm.faces)
                bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(limit), verts=list(bm.verts), edges=list(bm.edges))
                touched = before - len(bm.faces)
            elif op in ("LOOP_CUT", "KNIFE_PLANE"):
                key = str(axis or "").strip().upper()
                if key not in cls.AXES:
                    raise ModelingError("axis must be X, Y or Z (the cut runs across that axis, in the object's local space).")
                ai = cls.AXES[key]
                normal = Vector((1.0 if ai == 0 else 0.0, 1.0 if ai == 1 else 0.0, 1.0 if ai == 2 else 0.0))
                before = len(bm.verts)
                values = [v.co[ai] for v in bm.verts]
                if not values:
                    raise ModelingError("The mesh is empty.")
                lo, hi = min(values), max(values)
                if op == "LOOP_CUT":
                    n = int(cuts if cuts is not None else 1)
                    if not 1 <= n <= 8:
                        raise ModelingError("cuts must be between 1 and 8.")
                    positions = [lo + (hi - lo) * (i + 1) / (n + 1) for i in range(n)]
                    side = None
                else:
                    if position is None:
                        raise ModelingError("KNIFE_PLANE needs position (the local coordinate along the axis).")
                    positions = [float(position)]
                    side = str(keep or "both").strip().lower()
                    if side not in ("both", "above", "below"):
                        raise ModelingError("keep must be both, above or below.")
                for where in positions:
                    geom = list(bm.verts) + list(bm.edges) + list(bm.faces)
                    bmesh.ops.bisect_plane(bm, geom=geom, plane_co=normal * where, plane_no=normal, dist=1e-6,
                                           clear_inner=side == "above", clear_outer=side == "below")
                if side in ("above", "below"):
                    if not bm.faces:
                        raise ModelingError("The cut left nothing: position is outside the mesh on the wrong side.")
                    hole = [e for e in bm.edges if len(e.link_faces) == 1]
                    if hole:
                        bmesh.ops.holes_fill(bm, edges=hole, sides=64)
                    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
                touched = len(bm.verts) - before
            elif op == "BRIDGE_FACES":
                group_a = cls._select_faces(bm, faces, obj)
                group_b = cls._select_faces(bm, faces_b, obj)
                if faces in (None, {}, "ALL") or faces_b in (None, {}, "ALL"):
                    raise ModelingError("BRIDGE_FACES needs two selectors: faces and faces_b (use near: [x, y, z] to pick one face among parallel ones).")
                if not group_a or not group_b:
                    raise ModelingError("A selector matched no face (faces / faces_b: check direction, threshold and near).")
                if set(group_a) & set(group_b):
                    raise ModelingError("faces and faces_b pick the same face; make them select different sides.")
                touched = len(group_a) + len(group_b)
                edges = {e for f in group_a + group_b for e in f.edges}
                bmesh.ops.delete(bm, geom=group_a + group_b, context="FACES_ONLY")
                loops = [e for e in edges if e.is_valid and len(e.link_faces) == 1]
                if len(loops) < 6:
                    raise ModelingError("Nothing to bridge: the two face groups have no open outline.")
                try:
                    bmesh.ops.bridge_loops(bm, edges=loops, use_pairs=False, use_cyclic=False, use_merge=False)
                except Exception as err:
                    raise ModelingError(f"The two openings cannot be bridged (they need the same number of edges): {err}")
                bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
            elif op == "SCALE_TO_HEIGHT_TAPER":
                ts = float(top_scale if top_scale is not None else 0.5)
                if ts < 0:
                    raise ModelingError("top_scale must not be negative.")
                zs = [v.co.z for v in bm.verts]
                if not zs:
                    raise ModelingError("The mesh is empty.")
                lo, hi = min(zs), max(zs)
                span = (hi - lo) or 1.0
                for v in bm.verts:
                    k = 1.0 + ((v.co.z - lo) / span) * (ts - 1.0)
                    v.co.x *= k
                    v.co.y *= k
                touched = len(bm.verts)
            if len(bm.verts) > MAX_RESULT_VERTICES:
                raise ModelingError(f"The result would exceed {MAX_RESULT_VERTICES} vertices; use fewer cuts or segments.")
            bm.normal_update()
            bm.to_mesh(mesh)
        finally:
            bm.free()
        mesh.update()
        bpy.context.view_layer.update()
        push_undo_step(f"AI: Mesh edit {op} ({obj.name})")
        out = _summary(obj)
        out.update({"operation": op, "elements_affected": touched})
        return out

    @classmethod
    def _object_level_edit(cls, obj: "bpy.types.Object", op: str, by: Any) -> Dict[str, Any]:
        """SEPARATE (split loose parts or materials into objects) and APPLY_MODIFIERS (bake modifiers into the mesh)."""
        if op == "APPLY_MODIFIERS":
            if not obj.modifiers:
                raise ModelingError(f"'{obj.name}' has no modifiers to apply.")
            count = len(obj.modifiers)
            depsgraph = bpy.context.evaluated_depsgraph_get()
            baked = bpy.data.meshes.new_from_object(obj.evaluated_get(depsgraph), depsgraph=depsgraph)
            old = obj.data
            obj.modifiers.clear()
            obj.data = baked
            if old.users == 0:
                bpy.data.meshes.remove(old)
            bpy.context.view_layer.update()
            push_undo_step(f"AI: Apply modifiers ({obj.name})")
            out = _summary(obj)
            out.update({"operation": op, "elements_affected": count})
            return out
        kind = str(by or "loose").strip().lower()
        if kind not in ("loose", "material"):
            raise ModelingError("by must be loose (disconnected parts) or material.")
        before = {o.name for o in bpy.data.objects}
        with _isolated_selection(obj):
            bpy.ops.object.mode_set(mode="EDIT")
            try:
                bpy.ops.mesh.select_all(action="SELECT")
                bpy.ops.mesh.separate(type="LOOSE" if kind == "loose" else "MATERIAL")
            finally:
                bpy.ops.object.mode_set(mode="OBJECT")
        created = sorted(o.name for o in bpy.data.objects if o.name not in before)
        bpy.context.view_layer.update()
        push_undo_step(f"AI: Separate {kind} ({obj.name})")
        out = _summary(obj)
        out.update({"operation": op, "elements_affected": len(created), "created_objects": created})
        return out
