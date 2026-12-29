"""Unit tests for pure-Python multi-angle viewport grid and scene filtering (no bpy)."""

import unittest

from adapter.readers.viewport_reader import encode_png_rgba
from core.scene_query import filter_scene_objects
from core.viewport_grid import (
    compose_rgba_grid,
    draw_bitmap_label,
    flip_rgba_vertical,
    normalize_directions,
)
from tools.read_only.capture_viewport import CaptureViewportTool
from tools.read_only.inspect_scene import InspectSceneTool


class _MultiViewAdapter:
    def __init__(self):
        self.calls = []

    def capture_viewport(self, **kwargs):
        self.calls.append(kwargs)
        from core.types import ToolResult

        return ToolResult.ok("capture_viewport", kwargs)

    def inspect_scene(self, **kwargs):
        self.calls.append(kwargs)
        from core.types import ToolResult

        return ToolResult.ok("inspect_scene", kwargs)


class TestViewportGridPurePython(unittest.TestCase):
    def test_normalize_directions(self):
        self.assertEqual(
            normalize_directions(["front", " ISO ", "top"]),
            ["FRONT", "ISO", "TOP"],
        )
        with self.assertRaises(ValueError):
            normalize_directions("FRONT")
        with self.assertRaises(ValueError):
            normalize_directions([])
        with self.assertRaises(ValueError):
            normalize_directions(["FRONT"] * 7)
        with self.assertRaises(ValueError):
            normalize_directions(["BOTTOM_INVALID"])

    def test_flip_rgba_vertical(self):
        top = bytes([255, 0, 0, 255, 0, 255, 0, 255])
        bottom = bytes([0, 0, 255, 255, 255, 255, 0, 255])
        flipped = flip_rgba_vertical(2, 2, top + bottom)
        self.assertEqual(flipped, bottom + top)

    def test_compose_grid_and_label_and_png(self):
        tile_w, tile_h = 80, 60
        red = bytes([200, 30, 30, 255] * (tile_w * tile_h))
        green = bytes([30, 200, 30, 255] * (tile_w * tile_h))
        blue = bytes([30, 30, 200, 255] * (tile_w * tile_h))
        yellow = bytes([200, 200, 30, 255] * (tile_w * tile_h))

        out_w, out_h, cols, rows, rgba = compose_rgba_grid(
            [("FRONT", red), ("RIGHT", green), ("TOP", blue), ("ISO", yellow)],
            tile_w,
            tile_h,
            divider=2,
        )
        self.assertEqual((cols, rows), (2, 2))
        self.assertEqual((out_w, out_h), (162, 122))
        self.assertEqual(len(rgba), out_w * out_h * 4)

        png = encode_png_rgba(out_w, out_h, rgba, flip_vertical=False)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_draw_bitmap_label_modifies_canvas(self):
        canvas = bytearray(bytes([0, 0, 0, 255]) * (64 * 64))
        before = bytes(canvas)
        draw_bitmap_label(canvas, 64, 64, "ISO", x=4, y=4, scale=1)
        self.assertNotEqual(bytes(canvas), before)

    def test_capture_viewport_tool_multi_angle_defaults(self):
        tool = CaptureViewportTool()
        adapter = _MultiViewAdapter()
        res = tool.execute(adapter, directions=["FRONT", "RIGHT", "TOP", "ISO"], shading="WIREFRAME", overlays=False)
        self.assertTrue(res.success)
        self.assertEqual(adapter.calls[-1]["width"], 256)
        self.assertEqual(adapter.calls[-1]["height"], 256)
        self.assertEqual(adapter.calls[-1]["directions"], ["FRONT", "RIGHT", "TOP", "ISO"])
        self.assertEqual(adapter.calls[-1]["shading"], "WIREFRAME")
        self.assertEqual(adapter.calls[-1]["overlays"], False)


class TestSceneQueryFiltering(unittest.TestCase):
    def setUp(self):
        self.items = [
            {"name": "Camera", "type": "CAMERA", "is_linked": False},
            {"name": "Pine_01", "type": "MESH", "is_linked": False},
            {"name": "Pine_02", "type": "MESH", "is_linked": False},
            {"name": "SunLight", "type": "LIGHT", "is_linked": False},
        ]

    def test_filter_by_query_type_and_limit(self):
        objs, matched, trunc = filter_scene_objects(self.items, query="pine", object_type="mesh", limit=1)
        self.assertEqual([o["name"] for o in objs], ["Pine_01"])
        self.assertEqual(matched, 2)
        self.assertTrue(trunc)

    def test_invalid_limit_raises(self):
        with self.assertRaises(ValueError):
            filter_scene_objects(self.items, limit=0)
        with self.assertRaises(ValueError):
            filter_scene_objects(self.items, limit=True)

    def test_inspect_scene_tool_forwards_filters(self):
        tool = InspectSceneTool()
        adapter = _MultiViewAdapter()
        res = tool.execute(adapter, query="Pine", object_type="MESH", limit=10)
        self.assertTrue(res.success)
        self.assertEqual(adapter.calls[-1], {"query": "Pine", "object_type": "MESH", "limit": 10})


if __name__ == "__main__":
    unittest.main()
