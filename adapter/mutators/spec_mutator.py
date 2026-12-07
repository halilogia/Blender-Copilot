"""Spec and socket placement mutators for Blender Copilot.

Uses bpy/bmesh only on the Blender main thread.
"""

import json
import math
from typing import Any, Dict, List, Optional

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector

from adapter.mutators._common import MAX_NAME_LEN, ModelingError, _link, _vec3
from adapter.mutators.undo_manager import push_undo_step


def _hex_to_rgb(hex_code: str) -> List[float]:
    h = hex_code.lstrip("#")
    if len(h) == 6:
        return [int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0, 1.0]
    return [0.5, 0.5, 0.5, 1.0]


_COLOR_PRESETS = {
    "olive_paint": [0.28, 0.35, 0.18, 1.0],
    "dark_rubber": [0.08, 0.08, 0.08, 1.0],
    "dark_glass": [0.12, 0.15, 0.18, 1.0],
    "brushed_metal": [0.65, 0.65, 0.68, 1.0],
    "headlight_emissive": [0.95, 0.95, 0.90, 1.0],
    "wood_or_metal": [0.45, 0.32, 0.20, 1.0],
    "steel_edge": [0.25, 0.25, 0.27, 1.0],
}


class SpecMutator:
    """Compiles AssetSpec IRs and attaches parts to predefined sockets."""

    @classmethod
    def place_on_socket(cls, object_name: str, target_object: str, socket_name: Optional[str] = None,
                        socket_location: Any = None, relative_rotation: Any = None,
                        relative_scale: Any = None, parent: bool = True) -> Dict[str, Any]:
        """Attach an object to a predefined socket or local offset on target_object.

        Snaps secondary parts (wheels, turrets, spoilers, lights, lids) to mathematically
        exact attachment points without coordinate guesswork.
        """
        obj = bpy.data.objects.get(str(object_name).strip()) if object_name else None
        if obj is None:
            raise ModelingError(f"Object '{object_name}' not found.")
        target = bpy.data.objects.get(str(target_object).strip()) if target_object else None
        if target is None:
            raise ModelingError(f"Target object '{target_object}' not found.")
        if obj is target:
            raise ModelingError("An object cannot be placed on itself.")

        sock_pos = None
        sock_rot = Vector((0.0, 0.0, 0.0))

        if socket_location is not None:
            sock_pos = _vec3(socket_location, "socket_location")
            if relative_rotation is not None:
                sock_rot = _vec3(relative_rotation, "relative_rotation")
        elif socket_name:
            s_name = str(socket_name).strip()
            sockets_prop = target.get("sockets")
            if isinstance(sockets_prop, str) and sockets_prop.strip().startswith("{"):
                try:
                    sockets_prop = json.loads(sockets_prop)
                except Exception:
                    sockets_prop = None
            elif hasattr(sockets_prop, "to_dict"):
                sockets_prop = sockets_prop.to_dict()
            elif hasattr(sockets_prop, "keys"):
                conv = {}
                for k in sockets_prop.keys():
                    val = sockets_prop[k]
                    if hasattr(val, "to_dict"):
                        conv[k] = val.to_dict()
                    elif hasattr(val, "keys"):
                        conv[k] = {vk: val[vk] for vk in val.keys()}
                    else:
                        conv[k] = val
                sockets_prop = conv
            found_sock = None
            if isinstance(sockets_prop, dict):
                found_sock = sockets_prop.get(s_name)
                if not found_sock:
                    for k, v in sockets_prop.items():
                        if k.lower() == s_name.lower():
                            found_sock = v
                            break
            if not found_sock:
                cand_names = [f"{target.name}_{s_name}", f"{target.name}_socket_{s_name}", s_name, f"socket_{s_name}"]
                for cn in cand_names:
                    cand = bpy.data.objects.get(cn)
                    if cand and (cand.parent == target or cand.parent is None):
                        sock_pos = Vector(cand.location)
                        sock_rot = Vector(cand.rotation_euler)
                        found_sock = {"location": list(sock_pos), "rotation": list(sock_rot)}
                        break

            if found_sock:
                loc = found_sock.get("location") or found_sock.get("position", [0.0, 0.0, 0.0])
                sock_pos = Vector((float(loc[0]), float(loc[1]), float(loc[2])))
                rot = found_sock.get("rotation", [0.0, 0.0, 0.0])
                if any(abs(float(a)) > 2 * math.pi + 0.01 for a in rot):
                    sock_rot = Vector([math.radians(float(a)) for a in rot])
                else:
                    sock_rot = Vector([float(a) for a in rot])
            else:
                avail = list(sockets_prop.keys()) if isinstance(sockets_prop, dict) else []
                raise ModelingError(f"Socket '{socket_name}' not found on '{target.name}'. Available sockets: {avail}")
        else:
            raise ModelingError("Either socket_name or socket_location must be provided.")

        if relative_rotation is not None and socket_location is None:
            r_add = _vec3(relative_rotation, "relative_rotation")
            if any(abs(float(a)) > 2 * math.pi + 0.01 for a in r_add):
                r_add = Vector([math.radians(float(a)) for a in r_add])
            sock_rot = sock_rot + r_add

        if parent:
            obj.parent = target
            obj.matrix_parent_inverse = Matrix.Identity(4)
            obj.location = sock_pos
            obj.rotation_euler = Euler((sock_rot.x, sock_rot.y, sock_rot.z), "XYZ")
            if relative_scale is not None:
                obj.scale = _vec3(relative_scale, "relative_scale")
        else:
            world_mat = target.matrix_world @ Matrix.Translation(sock_pos)
            obj.location = world_mat.translation
            target_rot = target.rotation_euler.to_matrix()
            sock_rot_mat = Euler((sock_rot.x, sock_rot.y, sock_rot.z), "XYZ").to_matrix()
            obj.rotation_euler = (target_rot @ sock_rot_mat).to_euler("XYZ")
            if relative_scale is not None:
                obj.scale = _vec3(relative_scale, "relative_scale")

        bpy.context.view_layer.update()
        push_undo_step(f"AI: Place {obj.name} on {target.name}:{socket_name or 'socket'}")
        return {
            "object_name": obj.name,
            "target_object": target.name,
            "socket_name": socket_name,
            "parent": target.name if parent else None,
            "local_location": [round(v, 4) for v in obj.location],
            "world_location": [round(v, 4) for v in (obj.matrix_world.translation)],
            "rotation": [round(v, 4) for v in obj.rotation_euler],
        }

    @classmethod
    def create_from_spec(cls, spec: Any, name: Optional[str] = None) -> Dict[str, Any]:
        """Compile a high-level AssetSpec IR into a complete, mathematically coupled 3D asset in Blender."""
        from core.asset_spec import AssetSpec, solve_asset_constraints, SpecValidationError, CollisionType

        if isinstance(spec, str):
            text = spec.strip()
            try:
                spec = json.loads(text)
            except Exception as err:
                raise ModelingError(f"spec JSON could not be parsed: {err}")
        if isinstance(spec, dict):
            spec_obj = AssetSpec.from_dict(spec)
        elif isinstance(spec, AssetSpec):
            spec_obj = spec
        else:
            raise ModelingError("spec must be an AssetSpec object or a JSON dictionary.")

        try:
            plan = solve_asset_constraints(spec_obj)
        except SpecValidationError as err:
            raise ModelingError(f"Asset constraint error: {err.message}")
        except Exception as err:
            raise ModelingError(f"Failed to solve asset constraints: {err}")

        base_prefix = name.strip()[:MAX_NAME_LEN] if isinstance(name, str) and name.strip() else spec_obj.asset_id

        created_objs: Dict[str, bpy.types.Object] = {}
        root_obj: Optional[bpy.types.Object] = None

        for part in plan.parts:
            part_name = f"{base_prefix}_{part.name}"
            prim = str(part.primitive).upper()
            dx, dy, dz = part.dimensions

            bm = bmesh.new()
            try:
                if prim == "CUBE":
                    bmesh.ops.create_cube(bm, size=1.0)
                    bmesh.ops.scale(bm, vec=Vector((dx, dy, dz)), verts=bm.verts)
                    if part.bevel_width > 0:
                        bmesh.ops.bevel(bm, geom=list(bm.edges), offset=part.bevel_width, segments=2, affect="EDGES")
                elif prim == "CYLINDER":
                    segments = int(part.meta.get("segments", 16)) if part.meta else 16
                    if abs(dx - dz) < 1e-4 and abs(dx - dy) > 1e-4:
                        rx = dx * 0.5
                        rz = dz * 0.5
                        pts_neg = [Vector((rx * math.cos(2 * math.pi * i / segments), -dy * 0.5, rz * math.sin(2 * math.pi * i / segments))) for i in range(segments)]
                        pts_pos = [Vector((rx * math.cos(2 * math.pi * i / segments), dy * 0.5, rz * math.sin(2 * math.pi * i / segments))) for i in range(segments)]
                    elif abs(dy - dz) < 1e-4 and abs(dy - dx) > 1e-4:
                        ry = dy * 0.5
                        rz = dz * 0.5
                        pts_neg = [Vector((-dx * 0.5, ry * math.cos(2 * math.pi * i / segments), rz * math.sin(2 * math.pi * i / segments))) for i in range(segments)]
                        pts_pos = [Vector((dx * 0.5, ry * math.cos(2 * math.pi * i / segments), rz * math.sin(2 * math.pi * i / segments))) for i in range(segments)]
                    else:
                        rx = dx * 0.5
                        ry = dy * 0.5
                        pts_neg = [Vector((rx * math.cos(2 * math.pi * i / segments), ry * math.sin(2 * math.pi * i / segments), -dz * 0.5)) for i in range(segments)]
                        pts_pos = [Vector((rx * math.cos(2 * math.pi * i / segments), ry * math.sin(2 * math.pi * i / segments), dz * 0.5)) for i in range(segments)]
                    v0 = [bm.verts.new(tuple(p)) for p in pts_neg]
                    v1 = [bm.verts.new(tuple(p)) for p in pts_pos]
                    for i in range(segments):
                        j = (i + 1) % segments
                        bm.faces.new((v0[i], v0[j], v1[j], v1[i]))
                    bm.faces.new(v0[::-1])
                    bm.faces.new(v1)

                    if part.bevel_width > 0:
                        v_caps = set(v0) | set(v1)
                        cap_edges = [e for e in bm.edges if (e.verts[0] in v_caps and e.verts[1] in v_caps)]
                        geom_edges = cap_edges if cap_edges else list(bm.edges)
                        bmesh.ops.bevel(bm, geom=geom_edges, offset=part.bevel_width, segments=2, affect="EDGES")
                else:
                    bmesh.ops.create_cube(bm, size=1.0)
                    bmesh.ops.scale(bm, vec=Vector((dx, dy, dz)), verts=bm.verts)

                bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
                mesh = bpy.data.meshes.new(f"{part_name}_mesh")
                bm.to_mesh(mesh)
            finally:
                bm.free()

            mesh.update()
            obj = bpy.data.objects.new(part_name, mesh)
            _link(obj)

            obj.location = Vector(part.location)
            rot = part.rotation
            is_deg = any(abs(float(a)) > 2 * math.pi + 0.01 for a in rot)
            angles = [math.radians(float(a)) if is_deg else float(a) for a in rot]
            obj.rotation_euler = Euler(angles, "XYZ")

            slot_id = part.material_slot
            mat_val = plan.materials.get(slot_id, "#888888")
            mat_name = f"{base_prefix}_{slot_id}"
            mat = bpy.data.materials.get(mat_name)
            if mat is None:
                mat = bpy.data.materials.new(name=mat_name)
                mat.use_nodes = True
                bsdf = mat.node_tree.nodes.get("Principled BSDF")
                if bsdf:
                    if isinstance(mat_val, str) and mat_val in _COLOR_PRESETS:
                        rgba = _COLOR_PRESETS[mat_val]
                    elif isinstance(mat_val, str) and mat_val.startswith("#"):
                        rgba = _hex_to_rgb(mat_val)
                    elif isinstance(mat_val, (list, tuple)) and len(mat_val) >= 3:
                        rgba = [float(v) for v in mat_val[:3]] + [1.0 if len(mat_val) < 4 else float(mat_val[3])]
                    else:
                        rgba = [0.5, 0.5, 0.5, 1.0]

                    bsdf.inputs["Base Color"].default_value = tuple(rgba)
                    if "glass" in slot_id or "glass" in str(mat_val):
                        if "Roughness" in bsdf.inputs:
                            bsdf.inputs["Roughness"].default_value = 0.08
                        if "Transmission Weight" in bsdf.inputs:
                            bsdf.inputs["Transmission Weight"].default_value = 0.85
                    elif "light" in slot_id or "emissive" in str(mat_val):
                        if "Emission Color" in bsdf.inputs:
                            bsdf.inputs["Emission Color"].default_value = tuple(rgba)
                        if "Emission Strength" in bsdf.inputs:
                            bsdf.inputs["Emission Strength"].default_value = 5.0
                    elif "metal" in slot_id or "steel" in str(mat_val):
                        if "Metallic" in bsdf.inputs:
                            bsdf.inputs["Metallic"].default_value = 0.8
                        if "Roughness" in bsdf.inputs:
                            bsdf.inputs["Roughness"].default_value = 0.3
                    elif "rubber" in slot_id or "tire" in slot_id:
                        if "Roughness" in bsdf.inputs:
                            bsdf.inputs["Roughness"].default_value = 0.85

            obj.data.materials.append(mat)
            created_objs[part.name] = obj
            if root_obj is None:
                root_obj = obj

        bpy.context.view_layer.update()
        for part in plan.parts:
            if part.parent_part and part.parent_part in created_objs:
                child = created_objs[part.name]
                parent = created_objs[part.parent_part]
                world = child.matrix_world.copy()
                child.parent = parent
                child.matrix_parent_inverse = parent.matrix_world.inverted()
                child.matrix_world = world

        if root_obj:
            sockets_dict = {k: v.to_dict() for k, v in plan.sockets.items()}
            root_obj["sockets"] = json.dumps(sockets_dict)
            root_obj["asset_id"] = plan.asset_id
            root_obj["family"] = spec_obj.family.value
            root_obj["recipe"] = spec_obj.recipe
            root_obj["collision"] = plan.export.collision.value
            if plan.export.collision == CollisionType.COMPOUND_CONVEX:
                root_obj["godot_collision"] = "compound_convex"

        bpy.context.view_layer.update()
        push_undo_step(f"AI: Create from spec ({base_prefix})")

        depsgraph = bpy.context.evaluated_depsgraph_get()
        total_tris = 0
        for o in created_objs.values():
            ev = o.evaluated_get(depsgraph)
            m = ev.to_mesh()
            m.calc_loop_triangles()
            total_tris += len(m.loop_triangles)
            ev.to_mesh_clear()

        return {
            "asset_id": plan.asset_id,
            "root_object": root_obj.name if root_obj else None,
            "created_objects": [o.name for o in created_objs.values()],
            "part_count": len(created_objs),
            "socket_count": len(plan.sockets),
            "triangle_count": total_tris,
            "export_spec": plan.export.to_dict(),
        }
