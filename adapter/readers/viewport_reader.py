"""ViewportReader for capturing active 3D Viewport images in Blender.

Provides main-thread viewport rendering via GPU offscreen buffer and
in-memory PNG encoding using standard library zlib and struct.
Zero filesystem writes, zero scene mutation.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import struct
from typing import Any, Dict, Iterable, List, Optional, Tuple
import zlib

from core.viewport_grid import (
    VIEW_EULER_ANGLES,
    compose_rgba_grid,
    flip_rgba_vertical,
    normalize_directions,
)

try:
    import bpy
    import gpu
except ImportError:
    bpy = None
    gpu = None


def perspective_matrices(r3d: Any, space: Any, width: int, height: int):
    """View and projection matrices computed from the viewport's own parameters.

    ``RegionView3D.view_matrix`` is only refreshed by a redraw, so after ``view_location`` / ``view_rotation`` /
    ``view_distance`` change (frame_view) it is stale in background mode. This derives both matrices directly:
    view = inverse(T(location) @ R(rotation) @ T(0, 0, distance)); projection from the viewport lens (Blender's
    viewport sensor is 72 mm on the longer side) and the requested aspect. Perspective views only; returns
    None for orthographic and camera views (the caller keeps Blender's own matrices there).
    """
    if getattr(r3d, "view_perspective", "PERSP") != "PERSP":
        return None
    from mathutils import Matrix

    view = (
        Matrix.Translation(r3d.view_location)
        @ r3d.view_rotation.to_matrix().to_4x4()
        @ Matrix.Translation((0.0, 0.0, r3d.view_distance))
    ).inverted()
    near, far = float(space.clip_start), float(space.clip_end)
    half_long = near * 36.0 / float(space.lens)
    if width >= height:
        half_x, half_y = half_long, half_long * height / width
    else:
        half_x, half_y = half_long * width / height, half_long
    projection = Matrix((
        (near / half_x, 0.0, 0.0, 0.0),
        (0.0, near / half_y, 0.0, 0.0),
        (0.0, 0.0, -(far + near) / (far - near), -2.0 * far * near / (far - near)),
        (0.0, 0.0, -1.0, 0.0),
    ))
    return view, projection


def directional_matrices(
    center: Any,
    radius: float,
    euler_xyz: Tuple[float, float, float],
    space: Any,
    width: int,
    height: int,
):
    """Compute view and projection matrices for a target bounding sphere and Euler angle."""
    from mathutils import Euler, Matrix

    distance = max(float(radius), 0.25) * 2.3
    view = (
        Matrix.Translation(center)
        @ Euler(euler_xyz, "XYZ").to_matrix().to_4x4()
        @ Matrix.Translation((0.0, 0.0, distance))
    ).inverted()
    near, far = float(space.clip_start), float(space.clip_end)
    half_long = near * 36.0 / float(space.lens)
    if width >= height:
        half_x, half_y = half_long, half_long * height / width
    else:
        half_x, half_y = half_long * width / height, half_long
    projection = Matrix((
        (near / half_x, 0.0, 0.0, 0.0),
        (0.0, near / half_y, 0.0, 0.0),
        (0.0, 0.0, -(far + near) / (far - near), -2.0 * far * near / (far - near)),
        (0.0, 0.0, -1.0, 0.0),
    ))
    return view, projection


def encode_png_rgba(
    width: int,
    height: int,
    rgba_bytes: bytes,
    flip_vertical: bool = True,
) -> bytes:
    """Encode raw RGBA bytes into standard PNG bytes in-memory.

    Uses standard library zlib and struct. Zero third-party dependencies.

    Args:
        width: Image width in pixels.
        height: Image height in pixels.
        rgba_bytes: Flat RGBA byte sequence of length width * height * 4.
        flip_vertical: True when input is bottom-up OpenGL RGBA; False for top-down RGBA.

    Returns:
        Standard PNG binary bytes starting with b'\\x89PNG\\r\\n\\x1a\\n'.
    """
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)

    row_stride = width * 4
    raw_scanlines = bytearray()
    row_range = range(height - 1, -1, -1) if flip_vertical else range(height)
    for y in row_range:
        raw_scanlines.append(0)  # Filter type 0 (None)
        start = y * row_stride
        raw_scanlines.extend(rgba_bytes[start : start + row_stride])

    idat = zlib.compress(bytes(raw_scanlines), level=6)
    return header + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def compute_fit_size(width: int, height: int, max_side: int) -> Tuple[int, int]:
    """Compute aspect-preserving fit size so longest side <= max_side.

    Pure Python. Returns (new_w, new_h). If already within bound, returns input.
    """
    longest = max(width, height)
    if longest <= max_side or longest <= 0:
        return width, height
    scale = max_side / float(longest)
    new_w = max(1, int(width * scale))
    new_h = max(1, int(height * scale))
    return new_w, new_h


def downscale_rgba_nearest(
    src: bytes, src_w: int, src_h: int, dst_w: int, dst_h: int
) -> bytes:
    """Downscale flat RGBA bytes with nearest-neighbor sampling.

    Pure Python stdlib only. Used as LLM cost guard (e.g. 512 -> 256 thumbnail).
    Raises ValueError on dimension mismatch.
    """
    if len(src) != src_w * src_h * 4:
        raise ValueError(
            f"RGBA buffer size mismatch: got {len(src)}, expected {src_w * src_h * 4}."
        )
    if dst_w <= 0 or dst_h <= 0:
        raise ValueError(f"Destination dimensions must be positive, got {(dst_w, dst_h)}.")
    if dst_w == src_w and dst_h == src_h:
        return bytes(src)
    out = bytearray(dst_w * dst_h * 4)
    for y in range(dst_h):
        src_y = min(src_h - 1, int(y * src_h / dst_h))
        for x in range(dst_w):
            src_x = min(src_w - 1, int(x * src_w / dst_w))
            src_off = (src_y * src_w + src_x) * 4
            dst_off = (y * dst_w + x) * 4
            out[dst_off : dst_off + 4] = src[src_off : src_off + 4]
    return bytes(out)


class ViewportReader:
    """Reads and captures rendered 3D Viewport imagery into in-memory PNG format."""

    DEFAULT_WIDTH: int = 512
    DEFAULT_HEIGHT: int = 512
    MIN_DIMENSION: int = 64
    MAX_DIMENSION: int = 2048
    MAX_CACHE_SIZE: int = 48
    THUMBNAIL_SIDE: int = 256

    def __init__(self):
        # Bounded in-memory image store: image_id -> png_bytes
        self._cache: OrderedDict[str, bytes] = OrderedDict()

    def _resolve_view3d_context(self) -> Tuple[Any, Any]:
        """Resolve available 3D Viewport space and region in Blender.

        Searches active area, active screen, and available screens in order.

        Returns:
            Tuple of (SpaceView3D, Region).

        Raises:
            RuntimeError: If no 3D Viewport area is found.
        """
        # 1. Active area if VIEW_3D
        if bpy.context and hasattr(bpy.context, "area") and bpy.context.area:
            if bpy.context.area.type == "VIEW_3D":
                space = bpy.context.area.spaces.active
                region = next((r for r in bpy.context.area.regions if r.type == "WINDOW"), None)
                if space and region and hasattr(space, "region_3d") and space.region_3d:
                    return space, region

        # 2. Active screen's areas
        if bpy.context and hasattr(bpy.context, "screen") and bpy.context.screen:
            for area in bpy.context.screen.areas:
                if area.type == "VIEW_3D":
                    space = area.spaces.active
                    region = next((r for r in area.regions if r.type == "WINDOW"), None)
                    if space and region and hasattr(space, "region_3d") and space.region_3d:
                        return space, region

        # 3. Fallback across all screens (e.g. Layout, Modeling, Shading)
        for screen in bpy.data.screens:
            for area in screen.areas:
                if area.type == "VIEW_3D":
                    space = area.spaces.active
                    region = next((r for r in area.regions if r.type == "WINDOW"), None)
                    if space and region and hasattr(space, "region_3d") and space.region_3d:
                        return space, region

        raise RuntimeError("No 3D Viewport (VIEW_3D) area found in current Blender session.")

    def capture(
        self,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        max_side: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Render active 3D Viewport into an in-memory PNG image.

        Guarantees zero scene mutation and zero filesystem leakage.

        Args:
            width: Desired image width in pixels (64 to 2048).
            height: Desired image height in pixels (64 to 2048).
            max_side: Optional cost-guard bound; longest side is downscaled
                with nearest-neighbor to fit within max_side (64-2048).
                None disables downscaling (backward compatible).

        Returns:
            Machine-readable metadata dict conforming to capture_viewport contract.
        """
        # Validate dimensions
        if not isinstance(width, int) or isinstance(width, bool) or width < self.MIN_DIMENSION or width > self.MAX_DIMENSION:
            raise ValueError(f"width must be an integer between {self.MIN_DIMENSION} and {self.MAX_DIMENSION}, got {width}.")
        if not isinstance(height, int) or isinstance(height, bool) or height < self.MIN_DIMENSION or height > self.MAX_DIMENSION:
            raise ValueError(f"height must be an integer between {self.MIN_DIMENSION} and {self.MAX_DIMENSION}, got {height}.")
        if max_side is not None:
            if not isinstance(max_side, int) or isinstance(max_side, bool) or max_side < self.MIN_DIMENSION or max_side > self.MAX_DIMENSION:
                raise ValueError(
                    f"max_side must be an integer between {self.MIN_DIMENSION} and {self.MAX_DIMENSION}, got {max_side}."
                )

        if bpy is None or gpu is None:
            raise RuntimeError("Blender runtime (bpy/gpu) is not available.")

        # Find 3D Viewport
        space, region = self._resolve_view3d_context()
        r3d = space.region_3d

        # Ensure GPU subsystem initialized (required in background mode)
        if hasattr(gpu, "init"):
            try:
                gpu.init()
            except Exception:
                pass

        # Create offscreen surface and render viewport
        off = gpu.types.GPUOffScreen(width, height)
        matrices = perspective_matrices(r3d, space, width, height)
        view_matrix, projection_matrix = matrices if matrices is not None else (r3d.view_matrix, r3d.window_matrix)
        try:
            off.draw_view3d(
                scene=bpy.context.scene,
                view_layer=bpy.context.view_layer,
                view3d=space,
                region=region,
                view_matrix=view_matrix,
                projection_matrix=projection_matrix,
                do_color_management=True,
                draw_background=True,
            )
            buf = off.texture_color.read()
            raw_bytes = bytes(buf)
        finally:
            off.free()

        # Optional cost-guard downscale before PNG encode
        out_w, out_h = width, height
        downscaled = False
        if max_side is not None:
            fit_w, fit_h = compute_fit_size(width, height, max_side)
            if (fit_w, fit_h) != (width, height):
                raw_bytes = downscale_rgba_nearest(raw_bytes, width, height, fit_w, fit_h)
                out_w, out_h = fit_w, fit_h
                downscaled = True

        # Encode to PNG in-memory
        png_bytes = encode_png_rgba(out_w, out_h, raw_bytes)
        image_hash = hashlib.sha256(png_bytes).hexdigest()[:12]
        image_id = f"vp_{image_hash}"

        # Store in bounded LRU cache
        if len(self._cache) >= self.MAX_CACHE_SIZE:
            self._cache.popitem(last=False)
        self._cache[image_id] = png_bytes

        meta: Dict[str, Any] = {
            "image_id": image_id,
            "width": out_w,
            "height": out_h,
            "format": "PNG",
            "mime_type": "image/png",
            "byte_size": len(png_bytes),
            "channels": 4,
        }
        if downscaled:
            meta["downscaled"] = True
            meta["requested"] = f"{width}x{height}"
        return meta

    def capture_views(
        self,
        directions: Iterable[str],
        object_names: Optional[Iterable[str]] = None,
        width: int = 256,
        height: int = 256,
        shading: Optional[str] = None,
        overlays: Optional[bool] = None,
        max_side: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Render multiple framed directions into one labeled grid PNG in-memory.

        Zero scene mutation and restores temporary viewport shading/overlay flags.
        """
        dirs = normalize_directions(directions)
        if not isinstance(width, int) or isinstance(width, bool) or width < self.MIN_DIMENSION or width > 1024:
            raise ValueError(f"tile width must be an integer between {self.MIN_DIMENSION} and 1024, got {width}.")
        if not isinstance(height, int) or isinstance(height, bool) or height < self.MIN_DIMENSION or height > 1024:
            raise ValueError(f"tile height must be an integer between {self.MIN_DIMENSION} and 1024, got {height}.")
        if max_side is not None:
            if not isinstance(max_side, int) or isinstance(max_side, bool) or max_side < self.MIN_DIMENSION or max_side > self.MAX_DIMENSION:
                raise ValueError(
                    f"max_side must be an integer between {self.MIN_DIMENSION} and {self.MAX_DIMENSION}, got {max_side}."
                )
        shading_mode = None
        if shading is not None:
            shading_mode = str(shading).strip().upper()
            if shading_mode not in ("SOLID", "MATERIAL", "WIREFRAME", "RENDERED"):
                raise ValueError("shading must be SOLID, MATERIAL, WIREFRAME or RENDERED.")

        if bpy is None or gpu is None:
            raise RuntimeError("Blender runtime (bpy/gpu) is not available.")
        from mathutils import Vector

        if object_names is not None:
            if isinstance(object_names, (str, bytes)):
                raise ValueError("object_names must be a list of object names.")
            names_list = [str(n).strip() for n in object_names if str(n).strip()]
            objs = []
            for n in names_list:
                o = bpy.data.objects.get(n)
                if o is None:
                    raise ValueError(f"Object '{n}' not found.")
                objs.append(o)
        else:
            objs = [o for o in bpy.context.scene.objects if o.type == "MESH" and not o.hide_viewport]

        points = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
        if points:
            lo = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
            hi = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
            center = (lo + hi) / 2.0
            radius = max((hi - lo).length / 2.0, 0.25)
        else:
            center, radius = Vector((0.0, 0.0, 0.0)), 3.0

        space, region = self._resolve_view3d_context()
        if hasattr(gpu, "init"):
            try:
                gpu.init()
            except Exception:
                pass

        orig_shading = space.shading.type
        orig_overlays = bool(space.overlay.show_overlays)
        tiles: List[Tuple[str, bytes]] = []
        off = gpu.types.GPUOffScreen(width, height)
        try:
            if shading_mode is not None:
                space.shading.type = shading_mode
            if overlays is not None:
                space.overlay.show_overlays = bool(overlays)
            for label in dirs:
                view_mat, proj_mat = directional_matrices(
                    center, radius, VIEW_EULER_ANGLES[label], space, width, height
                )
                off.draw_view3d(
                    scene=bpy.context.scene,
                    view_layer=bpy.context.view_layer,
                    view3d=space,
                    region=region,
                    view_matrix=view_mat,
                    projection_matrix=proj_mat,
                    do_color_management=True,
                    draw_background=True,
                )
                raw_bytes = bytes(off.texture_color.read())
                tiles.append((label, flip_rgba_vertical(width, height, raw_bytes)))
        finally:
            off.free()
            space.shading.type = orig_shading
            space.overlay.show_overlays = orig_overlays

        out_w, out_h, cols, rows, grid_rgba = compose_rgba_grid(tiles, width, height)
        downscaled = False
        if max_side is not None:
            fit_w, fit_h = compute_fit_size(out_w, out_h, max_side)
            if (fit_w, fit_h) != (out_w, out_h):
                grid_rgba = downscale_rgba_nearest(grid_rgba, out_w, out_h, fit_w, fit_h)
                out_w, out_h = fit_w, fit_h
                downscaled = True

        png_bytes = encode_png_rgba(out_w, out_h, grid_rgba, flip_vertical=False)
        image_hash = hashlib.sha256(png_bytes).hexdigest()[:12]
        image_id = f"vp_{image_hash}"
        if len(self._cache) >= self.MAX_CACHE_SIZE:
            self._cache.popitem(last=False)
        self._cache[image_id] = png_bytes

        meta: Dict[str, Any] = {
            "image_id": image_id,
            "width": out_w,
            "height": out_h,
            "tile_width": width,
            "tile_height": height,
            "directions": dirs,
            "columns": cols,
            "rows": rows,
            "objects": [o.name for o in objs][:50],
            "format": "PNG",
            "mime_type": "image/png",
            "byte_size": len(png_bytes),
            "channels": 4,
        }
        if downscaled:
            meta["downscaled"] = True
        return meta

    def get_image_bytes(self, image_id: str) -> Optional[bytes]:
        """Retrieve raw PNG bytes from in-memory cache."""
        return self._cache.get(image_id)

    def clear_cache(self) -> None:
        """Clear all cached images from memory."""
        self._cache.clear()
