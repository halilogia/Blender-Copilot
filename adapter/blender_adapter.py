"""BlenderAdapter facade for centralized, thread-safe Blender API access.

Ensures main-thread execution, encapsulates readers, and normalizes
Blender exceptions into standardized ToolResult objects.
"""

import threading
from pathlib import Path
from typing import Any, Dict, Optional

from core.types import ToolResult
from adapter.readers.scene_reader import SceneReader
from adapter.readers.selection_reader import SelectionReader
from adapter.readers.object_reader import ObjectReader, ObjectNotFoundError
from adapter.readers.material_reader import (
    MaterialReader,
    MaterialNotFoundError,
    MaterialSlotError,
)
from adapter.readers.mesh_reader import (
    MeshReader,
    InvalidMeshDataTypeError,
)
from adapter.readers.viewport_reader import ViewportReader
from adapter.mutators.asset_mutator import import_asset as _import_asset
from adapter.mutators.modeling_mutator import ModelingError, ModelingMutator
from adapter.mutators.cinema_mutator import CinemaMutator
from adapter.mutators.character_mutator import CharacterMutator
from adapter.mutators.look_mutator import LookMutator
from adapter.mutators.model_qa_mutator import ModelQaMutator
from adapter.mutators.texture_mutator import TextureMutator
from adapter.mutators.world_mutator import WorldMutator
from adapter.task_ledger import LEDGER
from adapter.mutators.polish_mutator import PolishMutator
from adapter.mutators.prop_mutator import PropMutator
from adapter.mutators.video_mutator import VideoMutator
from adapter.mutators import (
    PrimitiveMutator,
    InvalidPrimitiveTypeError,
    CameraMutator,
    LightMutator,
    ShadingMutator,
    ModifierMutator,
    DuplicateMutator,
    TransformMutator,
    DeleteMutator,
    MaterialMutator,
)


class ThreadSafetyViolationError(RuntimeError):
    """Raised when BlenderAdapter is accessed from a background worker thread."""


def assert_main_thread() -> None:
    """Lightweight guard ensuring bpy access occurs solely on the main thread."""
    if threading.current_thread() is not threading.main_thread():
        raise ThreadSafetyViolationError(
            f"BlenderAdapter accessed from background thread '{threading.current_thread().name}'. "
            "All bpy interactions must occur on the main thread."
        )


class BlenderAdapter:
    """Centralized adapter for interacting with the Blender runtime."""

    def __init__(self, asset_library_root=None):
        self._scene_reader = SceneReader()
        self._selection_reader = SelectionReader()
        self._object_reader = ObjectReader()
        self._material_reader = MaterialReader()
        self._mesh_reader = MeshReader()
        self._viewport_reader = ViewportReader()
        self.asset_library_root = asset_library_root
        self.export_dir = str(Path.home() / "Documents" / "BlenderCopilot" / "exports")

    def inspect_scene(
        self,
        query: Optional[str] = None,
        object_type: Optional[str] = None,
        limit: Optional[int] = None,
        include_file_info: bool = False,
    ) -> ToolResult:
        """Inspect the active scene summary (optionally filtered/bounded).

        Returns:
            ToolResult conforming to inspect_scene contract.
        """
        assert_main_thread()
        tool_name = "inspect_scene"
        try:
            data = self._scene_reader.read(query=query, object_type=object_type, limit=limit, include_file_info=include_file_info)
            return ToolResult.ok(tool_name, data)
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"query": query, "object_type": object_type, "limit": limit},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="CONTEXT_UNAVAILABLE",
                message=f"Failed to inspect scene: {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def inspect_selection(self) -> ToolResult:
        """Inspect the current selection state and mode.

        Returns:
            ToolResult conforming to inspect_selection contract.
        """
        assert_main_thread()
        tool_name = "inspect_selection"
        try:
            data = self._selection_reader.read()
            return ToolResult.ok(tool_name, data)
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="CONTEXT_UNAVAILABLE",
                message=f"Failed to inspect selection: {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def inspect_object(self, name: str, include_evaluated: bool = False) -> ToolResult:
        """Inspect deep properties of an object by name.

        Args:
            name: Name of the object.
            include_evaluated: Whether to evaluate modifiers/depsgraph.

        Returns:
            ToolResult conforming to inspect_object contract.
        """
        assert_main_thread()
        tool_name = "inspect_object"

        if not name or not isinstance(name, str):
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message="Argument 'name' must be a non-empty string.",
                details={"provided_name": str(name)},
            )

        try:
            data = self._object_reader.read(name, include_evaluated=include_evaluated)
            return ToolResult.ok(tool_name, data)
        except ObjectNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="OBJECT_NOT_FOUND",
                message=str(not_found),
                details={"queried_name": name},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error inspecting object '{name}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def inspect_material(
        self,
        material_name: Optional[str] = None,
        object_name: Optional[str] = None,
        slot_index: Optional[int] = 0,
    ) -> ToolResult:
        """Inspect material properties via direct name or object slot binding.

        Returns:
            ToolResult conforming to inspect_material contract.
        """
        assert_main_thread()
        tool_name = "inspect_material"

        try:
            data = self._material_reader.read(
                material_name=material_name,
                object_name=object_name,
                slot_index=slot_index,
            )
            return ToolResult.ok(tool_name, data)
        except ObjectNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="OBJECT_NOT_FOUND",
                message=str(not_found),
                details={"object_name": object_name},
            )
        except MaterialNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="MATERIAL_NOT_FOUND",
                message=str(not_found),
                details={"material_name": material_name},
            )
        except MaterialSlotError as slot_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="SLOT_INDEX_OUT_OF_RANGE",
                message=str(slot_err),
                details={"object_name": object_name, "slot_index": slot_index},
            )
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error inspecting material: {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def inspect_mesh(self, object_name: str) -> ToolResult:
        """Inspect mesh geometry metrics, topology breakdown, and world bounding box.

        Returns:
            ToolResult conforming to inspect_mesh contract.
        """
        assert_main_thread()
        tool_name = "inspect_mesh"

        if not object_name or not isinstance(object_name, str):
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message="Argument 'object_name' must be a non-empty string.",
                details={"provided": str(object_name)},
            )

        try:
            data = self._mesh_reader.read(object_name=object_name)
            return ToolResult.ok(tool_name, data)
        except ObjectNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="OBJECT_NOT_FOUND",
                message=str(not_found),
                details={"object_name": object_name},
            )
        except InvalidMeshDataTypeError as type_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_DATA_TYPE",
                message=str(type_err),
                details={"object_name": object_name},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error inspecting mesh '{object_name}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def create_primitive(
        self,
        primitive_type: str,
        name: Optional[str] = None,
        location: Optional[Any] = None,
        rotation: Optional[Any] = None,
        scale: Optional[Any] = None,
        size: Optional[float] = None,
    ) -> ToolResult:
        """Create a new geometric primitive (CUBE, SPHERE, PLANE) in the scene.

        Returns:
            ToolResult conforming to create_primitive contract.
        """
        assert_main_thread()
        tool_name = "create_primitive"

        try:
            data = PrimitiveMutator.create(
                primitive_type=primitive_type,
                name=name,
                location=location,
                rotation=rotation,
                scale=scale,
                size=size,
            )
            return ToolResult.ok(tool_name, data)
        except InvalidPrimitiveTypeError as type_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_PRIMITIVE_TYPE",
                message=str(type_err),
                details={"primitive_type": str(primitive_type)},
            )
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"error": str(val_err)},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error creating primitive '{primitive_type}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def create_camera(
        self,
        name: Optional[str] = None,
        location: Optional[Any] = None,
        rotation: Optional[Any] = None,
        lens: Optional[float] = None,
        make_active: bool = True,
    ) -> ToolResult:
        """Create a new camera or modify an existing camera in the scene.

        Returns:
            ToolResult conforming to create_camera contract.
        """
        assert_main_thread()
        tool_name = "create_camera"

        try:
            data = CameraMutator.create_or_modify(
                name=name,
                location=location,
                rotation=rotation,
                lens=lens,
                make_active=make_active,
            )
            return ToolResult.ok(tool_name, data)
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"error": str(val_err)},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error creating/modifying camera: {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def create_light(
        self,
        name: Optional[str] = None,
        light_type: Optional[str] = None,
        location: Optional[Any] = None,
        rotation: Optional[Any] = None,
        energy: Optional[float] = None,
        color: Optional[Any] = None,
    ) -> ToolResult:
        """Create a new light or modify an existing light in the scene.

        Returns:
            ToolResult conforming to create_light contract.
        """
        assert_main_thread()
        tool_name = "create_light"

        try:
            data = LightMutator.create_or_modify(
                name=name,
                light_type=light_type,
                location=location,
                rotation=rotation,
                energy=energy,
                color=color,
            )
            return ToolResult.ok(tool_name, data)
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"error": str(val_err)},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error creating/modifying light: {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def set_shading(self, name: str, shading: str) -> ToolResult:
        """Set smooth or flat shading on all polygons of a target mesh object.

        Returns:
            ToolResult conforming to set_shading contract.
        """
        assert_main_thread()
        tool_name = "set_shading"

        try:
            data = ShadingMutator.set_shading(name=name, shading=shading)
            return ToolResult.ok(tool_name, data)
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"error": str(val_err)},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error setting shading on '{name}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def add_modifier(
        self,
        name: str,
        modifier_type: str,
        modifier_name: Optional[str] = None,
        width: Optional[float] = None,
        segments: Optional[int] = None,
        levels: Optional[int] = None,
        operation: Optional[str] = None,
        target_object: Optional[str] = None,
    ) -> ToolResult:
        """Add or update a modifier on a target mesh object.

        Returns:
            ToolResult conforming to add_modifier contract.
        """
        assert_main_thread()
        tool_name = "add_modifier"

        try:
            data = ModifierMutator.add_modifier(
                name=name,
                modifier_type=modifier_type,
                modifier_name=modifier_name,
                width=width,
                segments=segments,
                levels=levels,
                operation=operation,
                target_object=target_object,
            )
            return ToolResult.ok(tool_name, data)
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"error": str(val_err)},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error adding modifier to '{name}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )


    def transform_object(
        self,
        name: str,
        location: Optional[Any] = None,
        rotation: Optional[Any] = None,
        scale: Optional[Any] = None,
        relative: bool = False,
    ) -> ToolResult:
        """Transform object location, rotation, or scale.

        Returns:
            ToolResult conforming to transform_object contract.
        """
        assert_main_thread()
        tool_name = "transform_object"

        try:
            data = TransformMutator.transform(
                name=name,
                location=location,
                rotation=rotation,
                scale=scale,
                relative=relative,
            )
            return ToolResult.ok(tool_name, data)
        except ObjectNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="OBJECT_NOT_FOUND",
                message=str(not_found),
                details={"object_name": name},
            )
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"object_name": name},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error transforming object '{name}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def delete_object(self, name: str) -> ToolResult:
        """Delete object by exact name.

        Returns:
            ToolResult conforming to delete_object contract.
        """
        assert_main_thread()
        tool_name = "delete_object"

        try:
            data = DeleteMutator.delete(name=name)
            return ToolResult.ok(tool_name, data)
        except ObjectNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="OBJECT_NOT_FOUND",
                message=str(not_found),
                details={"object_name": name},
            )
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"object_name": name},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error deleting object '{name}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def duplicate_object(
        self,
        source_name: str,
        new_name: Optional[str] = None,
        location: Optional[Any] = None,
        rotation: Optional[Any] = None,
        scale: Optional[Any] = None,
    ) -> ToolResult:
        """Safely duplicate an existing object with independent data and optional transforms.

        Returns:
            ToolResult conforming to duplicate_object contract.
        """
        assert_main_thread()
        tool_name = "duplicate_object"

        try:
            data = DuplicateMutator.duplicate(
                source_name=source_name,
                new_name=new_name,
                location=location,
                rotation=rotation,
                scale=scale,
            )
            return ToolResult.ok(tool_name, data)
        except ObjectNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="OBJECT_NOT_FOUND",
                message=str(not_found),
                details={"source_name": source_name},
            )
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"source_name": source_name, "error": str(val_err)},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error duplicating object '{source_name}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def import_asset(self, path: str, name: Optional[str] = None) -> ToolResult:
        """Import a library asset file into the scene (v1.1 C, main thread only)."""
        assert_main_thread()
        return _import_asset(
            path=path,
            name=name,
            asset_library_root=getattr(self, "asset_library_root", None),
        )

    def set_material(
        self,
        object_name: Optional[str] = None,
        material_name: Optional[str] = None,
        slot_index: int = 0,
        base_color: Optional[Any] = None,
        metallic: Optional[float] = None,
        roughness: Optional[float] = None,
        emission_color: Optional[Any] = None,
        emission_strength: Optional[float] = None,
        alpha: Optional[float] = None,
        preset: Optional[str] = None,
        scale: Optional[float] = None,
        **layer_args: Any,
    ) -> ToolResult:
        """Set Principled BSDF shader properties (and character shading layers) on an object slot or material.

        Returns:
            ToolResult conforming to set_material contract.
        """
        assert_main_thread()
        tool_name = "set_material"

        try:
            data = MaterialMutator.set_material(
                object_name=object_name,
                material_name=material_name,
                slot_index=slot_index,
                base_color=base_color,
                metallic=metallic,
                roughness=roughness,
                emission_color=emission_color,
                emission_strength=emission_strength,
                alpha=alpha,
                preset=preset,
                scale=scale,
                **layer_args,
            )
            return ToolResult.ok(tool_name, data)
        except ObjectNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="OBJECT_NOT_FOUND",
                message=str(not_found),
                details={"object_name": object_name},
            )
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"object_name": object_name, "material_name": material_name},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error setting material: {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def assign_material(
        self,
        object_name: str,
        material_name: str,
        slot_index: int = 0,
    ) -> ToolResult:
        """Assign material to an object at the specified slot index.

        Returns:
            ToolResult conforming to assign_material contract.
        """
        assert_main_thread()
        tool_name = "assign_material"

        try:
            data = MaterialMutator.assign_material(
                object_name=object_name,
                material_name=material_name,
                slot_index=slot_index,
            )
            return ToolResult.ok(tool_name, data)
        except ObjectNotFoundError as not_found:
            return ToolResult.fail(
                tool=tool_name,
                error_type="OBJECT_NOT_FOUND",
                message=str(not_found),
                details={"object_name": object_name},
            )
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"object_name": object_name, "material_name": material_name},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="ADAPTER_INTERNAL_ERROR",
                message=f"Unexpected error assigning material: {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def capture_viewport(
        self,
        width: int = 512,
        height: int = 512,
        max_side=None,
        directions=None,
        object_names=None,
        shading=None,
        overlays=None,
    ) -> ToolResult:
        """Capture active 3D Viewport screenshot or multi-angle grid.

        Args:
            width: Desired image (or tile) width in pixels (default 512, or 256 per tile).
            height: Desired image (or tile) height in pixels (default 512, or 256 per tile).
            max_side: Optional cost-guard downscale bound (64-2048).
            directions: Optional list of up to 6 views (FRONT, BACK, LEFT, RIGHT, TOP, ISO).
            object_names: Optional list of objects to frame when using directions.
            shading: Optional temporary shading override (SOLID, MATERIAL, WIREFRAME, RENDERED).
            overlays: Optional temporary overlay visibility override.

        Returns:
            ToolResult containing image metadata and in-memory reference.
        """
        assert_main_thread()
        tool_name = "capture_viewport"
        try:
            if directions is not None:
                data = self._viewport_reader.capture_views(
                    directions=directions,
                    object_names=object_names,
                    width=width,
                    height=height,
                    shading=shading,
                    overlays=overlays,
                    max_side=max_side,
                )
            else:
                data = self._viewport_reader.capture(width=width, height=height, max_side=max_side)
            return ToolResult.ok(tool_name, data)
        except ValueError as val_err:
            return ToolResult.fail(
                tool=tool_name,
                error_type="INVALID_ARGUMENT",
                message=str(val_err),
                details={"width": width, "height": height, "max_side": max_side, "directions": directions},
            )
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="VIEWPORT_UNAVAILABLE",
                message=f"Failed to capture viewport: {str(exc)}",
                details={"exception": type(exc).__name__},
            )

    def get_viewport_screenshot(self, image_id: str) -> Optional[bytes]:
        """Retrieve raw PNG bytes for a captured viewport screenshot.

        Args:
            image_id: Unique identifier returned by capture_viewport.

        Returns:
            Raw PNG bytes if cached, else None.
        """
        assert_main_thread()
        return self._viewport_reader.get_image_bytes(image_id)

    # ------------------------------------------------------------------
    # Modeling (v1.2): allow-listed mesh building and editing, no arbitrary Python
    # ------------------------------------------------------------------
    def _modeling(self, tool_name: str, fn, **kwargs) -> ToolResult:
        assert_main_thread()
        try:
            return ToolResult.ok(tool_name, fn(**kwargs))
        except ModelingError as err:
            return ToolResult.fail(tool=tool_name, error_type="INVALID_ARGUMENT", message=str(err), details={"error": str(err)})
        except (TypeError, ValueError) as err:
            return ToolResult.fail(tool=tool_name, error_type="INVALID_ARGUMENT", message=str(err), details={"error": str(err)})
        except Exception as exc:
            return ToolResult.fail(tool=tool_name, error_type="MODELING_FAILED",
                                   message=f"{tool_name} failed: {exc}", details={"exception": type(exc).__name__})

    def create_mesh(self, **kwargs) -> ToolResult:
        return self._modeling("create_mesh", ModelingMutator.create_mesh, **kwargs)

    def create_extrusion(self, **kwargs) -> ToolResult:
        return self._modeling("create_extrusion", ModelingMutator.create_extrusion, **kwargs)

    def create_beam(self, **kwargs) -> ToolResult:
        return self._modeling("create_beam", ModelingMutator.create_beam, **kwargs)

    def loft_profiles(self, **kwargs) -> ToolResult:
        return self._modeling("loft_profiles", ModelingMutator.loft_profiles, **kwargs)

    def place_on_socket(self, **kwargs) -> ToolResult:
        return self._modeling("place_on_socket", ModelingMutator.place_on_socket, **kwargs)

    def create_from_spec(self, **kwargs) -> ToolResult:
        return self._modeling("create_from_spec", ModelingMutator.create_from_spec, **kwargs)

    def mesh_edit(self, **kwargs) -> ToolResult:
        return self._modeling("mesh_edit", ModelingMutator.mesh_edit, **kwargs)

    def join_objects(self, **kwargs) -> ToolResult:
        return self._modeling("join_objects", ModelingMutator.join_objects, **kwargs)

    def parent_object(self, **kwargs) -> ToolResult:
        return self._modeling("parent_object", ModelingMutator.parent_object, **kwargs)

    def apply_transform(self, **kwargs) -> ToolResult:
        return self._modeling("apply_transform", ModelingMutator.apply_transform, **kwargs)

    def set_origin(self, **kwargs) -> ToolResult:
        return self._modeling("set_origin", ModelingMutator.set_origin, **kwargs)

    def export_gltf(self, **kwargs) -> ToolResult:
        kwargs.setdefault("export_dir", self.export_dir)
        return self._modeling("export_gltf", ModelingMutator.export_gltf, **kwargs)

    def add_shape_modifier(self, **kwargs) -> ToolResult:
        return self._modeling("add_shape_modifier", ModelingMutator.add_shape_modifier, **kwargs)

    def frame_view(self, **kwargs) -> ToolResult:
        return self._modeling("frame_view", ModelingMutator.frame_view, **kwargs)

    # ------------------------------------------------------------------
    # Cinematic (v1.3): environment presets, camera moves, EEVEE renders
    # ------------------------------------------------------------------
    def create_prop(self, **kwargs) -> ToolResult:
        return self._modeling("create_prop", PropMutator.create_prop, **kwargs)

    def polish_model(self, **kwargs) -> ToolResult:
        return self._modeling("polish_model", PolishMutator.polish_model, **kwargs)

    def character_library(self, **kwargs) -> ToolResult:
        kwargs.setdefault("export_dir", self.export_dir)
        return self._modeling("character_library", CharacterMutator.character_library, **kwargs)

    def rig_character(self, **kwargs) -> ToolResult:
        return self._modeling("rig_character", CharacterMutator.rig_character, **kwargs)

    def animate_sequence(self, **kwargs) -> ToolResult:
        return self._modeling("animate_sequence", CharacterMutator.animate_sequence, **kwargs)

    def animate_character(self, **kwargs) -> ToolResult:
        return self._modeling("animate_character", CharacterMutator.animate_character, **kwargs)

    def set_environment(self, **kwargs) -> ToolResult:
        return self._modeling("set_environment", CinemaMutator.set_environment, **kwargs)

    def camera_move(self, **kwargs) -> ToolResult:
        return self._modeling("camera_move", CinemaMutator.camera_move, **kwargs)

    def _attach_image(self, result: ToolResult, path_key: str) -> ToolResult:
        """Put a rendered PNG into the in-memory image store so agents (and MCP clients) can look at it."""
        import hashlib

        try:
            data = result.data
            if not result.success or not isinstance(data, dict) or not data.get(path_key):
                return result
            png = Path(data[path_key]).read_bytes()
            image_id = "rn_" + hashlib.sha1(png).hexdigest()[:12]
            cache = self._viewport_reader._cache
            if len(cache) >= self._viewport_reader.MAX_CACHE_SIZE:
                cache.popitem(last=False)
            cache[image_id] = png
            data.update({"image_id": image_id, "mime_type": "image/png", "byte_size": len(png)})
        except Exception:
            pass
        return result

    def set_look(self, **kwargs) -> ToolResult:
        return self._modeling("set_look", LookMutator.set_look, **kwargs)

    def task_ensure_baseline(self) -> None:
        """Called by the dispatcher before each tool: the snapshot a task is compared with is taken before its first tool."""
        LEDGER.ensure_baseline()

    def task_begin(self, label: str = "") -> None:
        LEDGER.begin(label)

    def task_peek(self) -> Dict[str, Any]:
        """The open task's changes without closing it (for the panel)."""
        return LEDGER.report(close=False)

    def task_undo(self) -> Dict[str, Any]:
        """Undo the open task (the panel's button); the tool task_rollback is the gated version for agents."""
        return LEDGER.rollback()

    def task_open_steps(self) -> int:
        return LEDGER._steps() if LEDGER.is_open else 0

    def task_report(self, **kwargs) -> ToolResult:
        return self._modeling("task_report", lambda close=True: LEDGER.report(bool(close)), **kwargs)

    def task_rollback(self, **kwargs) -> ToolResult:
        return self._modeling("task_rollback", LEDGER.rollback, **kwargs)

    def create_terrain(self, **kwargs) -> ToolResult:
        return self._modeling("create_terrain", WorldMutator.create_terrain, **kwargs)

    def scatter(self, **kwargs) -> ToolResult:
        return self._modeling("scatter", WorldMutator.scatter, **kwargs)

    def unwrap_uv(self, **kwargs) -> ToolResult:
        return self._modeling("unwrap_uv", TextureMutator.unwrap_uv, **kwargs)

    def bake_material(self, **kwargs) -> ToolResult:
        return self._modeling("bake_material", TextureMutator.bake_material, **kwargs)

    def check_model(self, **kwargs) -> ToolResult:
        return self._modeling("check_model", ModelQaMutator.check_model, **kwargs)

    def check_shot(self, **kwargs) -> ToolResult:
        return self._modeling("check_shot", LookMutator.check_shot, **kwargs)

    def camera_settings(self, **kwargs) -> ToolResult:
        return self._modeling("camera_settings", LookMutator.camera_settings, **kwargs)

    def render_contact_sheet(self, **kwargs) -> ToolResult:
        kwargs.setdefault("export_dir", self.export_dir)
        return self._attach_image(self._modeling("render_contact_sheet", LookMutator.render_contact_sheet, **kwargs), "path")

    def make_soundtrack(self, **kwargs) -> ToolResult:
        kwargs.setdefault("export_dir", self.export_dir)
        return self._modeling("make_soundtrack", VideoMutator.make_soundtrack, **kwargs)

    def edit_video(self, **kwargs) -> ToolResult:
        kwargs.setdefault("export_dir", self.export_dir)
        return self._modeling("edit_video", VideoMutator.edit_video, **kwargs)

    def render_shots(self, **kwargs) -> ToolResult:
        kwargs.setdefault("export_dir", self.export_dir)
        return self._modeling("render_shots", VideoMutator.render_shots, **kwargs)

    def render_image(self, **kwargs) -> ToolResult:
        kwargs.setdefault("export_dir", self.export_dir)
        return self._attach_image(self._modeling("render_image", CinemaMutator.render_image, **kwargs), "path")

    def render_animation(self, **kwargs) -> ToolResult:
        kwargs.setdefault("export_dir", self.export_dir)
        if "format" in kwargs:
            kwargs["video_format"] = kwargs.pop("format")
        return self._attach_image(self._modeling("render_animation", CinemaMutator.render_animation, **kwargs), "preview_path")
