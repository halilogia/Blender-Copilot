"""Offline unit tests for summarize_blend_file and InspectSceneTool include_file_info.

Pure Python. Zero Blender (bpy) dependencies.
"""

import unittest

from core.scene_query import summarize_blend_file
from core.types import ToolResult
from tools.read_only.inspect_scene import InspectSceneTool


class TestSummarizeBlendFile(unittest.TestCase):
    def test_normalizes_sorts_and_drops_zero_counts(self):
        summary = summarize_blend_file(
            filepath="/tmp/scene.blend",
            is_dirty=1,  # type: ignore[arg-type]
            blender_version=(4, 2, 1),
            render_engine="CYCLES",
            datablock_counts={
                "objects": 5,
                "meshes": 3,
                "armatures": 0,
                "lights": -1,
                "actions": False,  # type: ignore[dict-item]
                "cameras": 1,
            },
            linked_libraries=[
                {"name": "props.blend", "filepath": "//lib/props.blend"},
                {"name": "char.blend", "filepath": "//lib/b.blend"},
                {"name": "char.blend", "filepath": "//lib/a.blend"},
            ],
            missing_files=[
                "/tex/wood.png",
                "/tex/brick.png",
                "/tex/wood.png",
                "",
            ],
        )

        self.assertEqual(summary["filepath"], "/tmp/scene.blend")
        self.assertIs(summary["is_dirty"], True)
        self.assertEqual(summary["blender_version"], "4.2.1")
        self.assertEqual(summary["render_engine"], "CYCLES")
        self.assertEqual(
            list(summary["datablock_counts"].items()),
            [("cameras", 1), ("meshes", 3), ("objects", 5)],
        )
        self.assertEqual(
            summary["linked_libraries"],
            [
                {"filepath": "//lib/a.blend", "name": "char.blend"},
                {"filepath": "//lib/b.blend", "name": "char.blend"},
                {"filepath": "//lib/props.blend", "name": "props.blend"},
            ],
        )
        self.assertEqual(summary["missing_files"], ["/tex/brick.png", "/tex/wood.png"])
        self.assertNotIn("linked_libraries_truncated", summary)
        self.assertNotIn("missing_files_truncated", summary)

    def test_truncates_lists_and_sets_flags_only_when_capped(self):
        libs = [{"name": f"lib_{i:02d}.blend", "filepath": f"//l{i}.blend"} for i in range(5)]
        missing = [f"/missing/{i:02d}.png" for i in range(4)]

        capped = summarize_blend_file(
            filepath="",
            is_dirty=False,
            blender_version=None,
            render_engine=None,
            datablock_counts={},
            linked_libraries=libs,
            missing_files=missing,
            max_items=3,
        )
        self.assertEqual(capped["filepath"], "")
        self.assertEqual(capped["blender_version"], "")
        self.assertEqual(capped["render_engine"], "")
        self.assertEqual(len(capped["linked_libraries"]), 3)
        self.assertEqual(len(capped["missing_files"]), 3)
        self.assertIs(capped["linked_libraries_truncated"], True)
        self.assertIs(capped["missing_files_truncated"], True)

        only_libs_capped = summarize_blend_file(
            filepath="",
            is_dirty=False,
            blender_version="4.3.0",
            render_engine="BLENDER_EEVEE_NEXT",
            datablock_counts={"objects": 1},
            linked_libraries=libs,
            missing_files=missing[:2],
            max_items=3,
        )
        self.assertIs(only_libs_capped["linked_libraries_truncated"], True)
        self.assertNotIn("missing_files_truncated", only_libs_capped)

    def test_invalid_max_items_raises(self):
        for bad in (0, -2, True, "10"):
            with self.assertRaises(ValueError):
                summarize_blend_file("", False, "4.2", "", {}, [], [], max_items=bad)  # type: ignore[arg-type]


class TestInspectSceneToolFileInfo(unittest.TestCase):
    def test_schema_declares_optional_boolean_include_file_info(self):
        tool = InspectSceneTool()
        prop = tool.input_schema["properties"]["include_file_info"]
        self.assertEqual(prop["type"], "boolean")
        self.assertNotIn("include_file_info", tool.input_schema.get("required", []))

    def test_passthrough_with_supporting_adapter(self):
        seen = {}

        class _SupportingAdapter:
            def inspect_scene(self, query=None, object_type=None, limit=None, include_file_info=False):
                seen["kwargs"] = {
                    "query": query,
                    "object_type": object_type,
                    "limit": limit,
                    "include_file_info": include_file_info,
                }
                return ToolResult.ok("inspect_scene", {"ok": True})

        tool = InspectSceneTool()
        res = tool.execute(_SupportingAdapter(), include_file_info=True)
        self.assertTrue(res.success)
        self.assertIs(seen["kwargs"]["include_file_info"], True)

        res2 = tool.execute(_SupportingAdapter(), include_file_info=False)
        self.assertTrue(res2.success)
        self.assertIs(seen["kwargs"]["include_file_info"], False)

        res3 = tool.execute(_SupportingAdapter())
        self.assertTrue(res3.success)
        self.assertIs(seen["kwargs"]["include_file_info"], False)

    def test_legacy_adapter_without_include_file_info_falls_back(self):
        calls = []

        class _LegacyAdapter:
            def inspect_scene(self):
                calls.append(())
                return ToolResult.ok("inspect_scene", {"legacy": True})

        tool = InspectSceneTool()
        res = tool.execute(_LegacyAdapter(), include_file_info=True)
        self.assertTrue(res.success)
        self.assertEqual(res.data, {"legacy": True})
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
