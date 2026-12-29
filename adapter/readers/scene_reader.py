"""Scene reader for extracting compact scene overview."""

import os
from typing import Any, Dict, List, Optional
import bpy

from core.scene_query import filter_scene_objects, summarize_blend_file


class SceneReader:
    """Extracts a deterministic, token-efficient summary of the active Blender scene."""

    @staticmethod
    def read(
        query: Optional[str] = None,
        object_type: Optional[str] = None,
        limit: Optional[int] = None,
        include_file_info: bool = False,
    ) -> Dict[str, Any]:
        """Read and serialize the active scene summary.

        Returns:
            Dict conforming to the inspect_scene grounding schema.
        """
        context = bpy.context
        scene = context.scene
        if not scene:
            raise RuntimeError("No active scene found in Blender context.")

        scene_name = scene.name
        unit_system = getattr(scene.unit_settings, "system", "METRIC")

        # Active collection
        active_collection_name = None
        if hasattr(context, "view_layer") and context.view_layer.active_layer_collection:
            active_collection_name = context.view_layer.active_layer_collection.name

        # All collections in the scene (sorted)
        collections: List[str] = sorted([col.name for col in bpy.data.collections])
        if not collections and hasattr(scene, "collection"):
            collections = [scene.collection.name]

        # Active & selected objects
        active_obj_name = None
        if hasattr(context, "view_layer") and context.view_layer.objects.active:
            active_obj_name = context.view_layer.objects.active.name

        selected_obj_names: List[str] = []
        if hasattr(context, "selected_objects"):
            selected_obj_names = sorted([obj.name for obj in context.selected_objects])

        # Active camera
        active_camera_name = scene.camera.name if scene.camera else None

        # Objects summary & type breakdown
        counts: Dict[str, int] = {}
        objects_summary: List[Dict[str, Any]] = []

        for obj in scene.objects:
            obj_type = str(obj.type).lower()
            counts[obj_type] = counts.get(obj_type, 0) + 1
            objects_summary.append({
                "is_linked": obj.library is not None,
                "name": obj.name,
                "type": obj.type,
            })

        # Deterministic sorting
        objects_summary.sort(key=lambda item: item["name"])
        counts["total"] = len(scene.objects)
        sorted_counts = dict(sorted(counts.items()))

        filtered_active = query is not None or object_type is not None or limit is not None
        matched_count = len(objects_summary)
        truncated = False
        if filtered_active:
            objects_summary, matched_count, truncated = filter_scene_objects(
                objects_summary, query=query, object_type=object_type, limit=limit
            )

        out: Dict[str, Any] = {
            "active_camera": active_camera_name,
            "active_collection": active_collection_name,
            "active_object": active_obj_name,
            "collections": collections,
            "counts": sorted_counts,
            "objects": objects_summary,
            "scene_name": scene_name,
            "selected_objects": selected_obj_names,
            "unit_system": unit_system,
        }
        if filtered_active:
            out["matched_count"] = matched_count
            out["truncated"] = truncated
        if include_file_info:
            datablock_names = (
                "meshes",
                "materials",
                "images",
                "lights",
                "cameras",
                "armatures",
                "actions",
                "node_groups",
                "collections",
                "objects",
                "libraries",
            )
            datablock_counts = {
                name: len(getattr(bpy.data, name, ()))
                for name in datablock_names
            }
            libraries = list(getattr(bpy.data, "libraries", ()))
            linked_libraries = [
                {
                    "name": getattr(lib, "name", ""),
                    "filepath": getattr(lib, "filepath", ""),
                }
                for lib in libraries
            ]
            missing_files: List[str] = []
            for img in getattr(bpy.data, "images", ()):
                if getattr(img, "packed_file", None) is not None:
                    continue
                if getattr(img, "source", "") != "FILE":
                    continue
                raw_path = getattr(img, "filepath", "") or ""
                if not raw_path:
                    continue
                resolved = bpy.path.abspath(raw_path)
                if resolved and not os.path.exists(resolved):
                    missing_files.append(resolved)
            for lib in libraries:
                raw_path = getattr(lib, "filepath", "") or ""
                if not raw_path:
                    continue
                resolved = bpy.path.abspath(raw_path)
                if resolved and not os.path.exists(resolved):
                    missing_files.append(resolved)
            out["blend_file"] = summarize_blend_file(
                filepath=getattr(bpy.data, "filepath", ""),
                is_dirty=getattr(bpy.data, "is_dirty", False),
                blender_version=getattr(bpy.app, "version", ()),
                render_engine=getattr(getattr(scene, "render", None), "engine", ""),
                datablock_counts=datablock_counts,
                linked_libraries=linked_libraries,
                missing_files=missing_files,
            )
        return out
