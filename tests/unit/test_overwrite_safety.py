"""Unit tests for overwrite protection in export_gltf and character_library (pure Python, mocked bpy)."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

if "bpy" not in sys.modules:
    sys.modules["bpy"] = MagicMock()
if "bmesh" not in sys.modules:
    sys.modules["bmesh"] = MagicMock()
if "mathutils" not in sys.modules:
    sys.modules["mathutils"] = MagicMock()

from adapter.mutators import character_mutator as character_module
from adapter.mutators import export_mutator as export_module
from adapter.mutators._common import ModelingError
from bridge.exposure_policy import ExposurePolicy
from bridge.tool_host import RegistryToolHost
from core.types import RiskLevel
from tools.mutations.character_library import CharacterLibraryTool
from tools.mutations.export_gltf import ExportGltfTool
from tools.registry import ToolRegistry


class _Obj:
    def __init__(self, name):
        self.name = name
        self.type = "LIGHT"
        self.parent = None
        self.children_recursive = []
        self._selected = False

    def select_get(self):
        return self._selected

    def select_set(self, value):
        self._selected = bool(value)


class _Objects(list):
    active = None


class _FakeExportBpy:
    def __init__(self, obj):
        objects = _Objects([obj])
        self.data = SimpleNamespace(objects=SimpleNamespace(get=lambda name: obj if name == obj.name else None))
        self.context = SimpleNamespace(
            view_layer=SimpleNamespace(objects=objects, update=lambda: None),
            evaluated_depsgraph_get=lambda: None,
        )

        def export(filepath, **kwargs):
            Path(filepath).write_bytes(b"NEW-GLB")
            return {"FINISHED"}

        self.ops = SimpleNamespace(export_scene=SimpleNamespace(gltf=export))


class _FakeRig(dict):
    __hash__ = object.__hash__

    def __init__(self, name):
        super().__init__(character_roles="{}")
        self.name = name
        self.children_recursive = []


class _FakeCharacterBpy:
    def __init__(self, rig):
        self.data = SimpleNamespace(
            objects=SimpleNamespace(get=lambda name: rig if name == rig.name else None),
            libraries=SimpleNamespace(write=MagicMock(side_effect=self._write)),
        )
        self.written = []

    def _write(self, path, parts, fake_user=False):
        self.written.append((path, parts, fake_user))
        Path(path).write_bytes(b"NEW-BLEND")


class TestOverwriteProtection(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_export_refuses_existing_file_by_default(self):
        existing = self.root / "crate.glb"
        existing.write_bytes(b"OLD-GLB")
        obj = _Obj("Cube")
        fake = _FakeExportBpy(obj)
        with patch.object(export_module, "bpy", fake):
            with self.assertRaises(ModelingError) as ctx:
                export_module.ExportMutator.export_gltf(["Cube"], "crate.glb", str(self.root), recenter=False)
        self.assertIn("crate.glb", str(ctx.exception))
        self.assertIn("overwrite=true", str(ctx.exception))
        self.assertEqual(existing.read_bytes(), b"OLD-GLB")

    def test_export_overwrites_existing_file_when_allowed(self):
        existing = self.root / "crate.glb"
        existing.write_bytes(b"OLD-GLB")
        obj = _Obj("Cube")
        fake = _FakeExportBpy(obj)
        with patch.object(export_module, "bpy", fake):
            result = export_module.ExportMutator.export_gltf(
                ["Cube"], "crate.glb", str(self.root), recenter=False, overwrite=True)
        self.assertEqual(existing.read_bytes(), b"NEW-GLB")
        self.assertEqual(result["filename"], "crate.glb")
        self.assertEqual(result["bytes"], len(b"NEW-GLB"))

    def test_character_save_refuses_existing_file_by_default(self):
        folder = self.root / "characters"
        folder.mkdir()
        existing = folder / "Hero.blend"
        existing.write_bytes(b"OLD-BLEND")
        rig = _FakeRig("Hero_Rig")
        fake = _FakeCharacterBpy(rig)
        with patch.object(character_module, "bpy", fake):
            with self.assertRaises(ModelingError) as ctx:
                character_module.CharacterMutator.character_library(
                    str(self.root), action="save", name="Hero", rig="Hero_Rig")
        self.assertIn("Hero.blend", str(ctx.exception))
        self.assertIn("overwrite=true", str(ctx.exception))
        self.assertEqual(existing.read_bytes(), b"OLD-BLEND")
        fake.data.libraries.write.assert_not_called()

    def test_character_save_overwrites_when_allowed(self):
        folder = self.root / "characters"
        folder.mkdir()
        existing = folder / "Hero.blend"
        existing.write_bytes(b"OLD-BLEND")
        rig = _FakeRig("Hero_Rig")
        fake = _FakeCharacterBpy(rig)
        with patch.object(character_module, "bpy", fake):
            result = character_module.CharacterMutator.character_library(
                str(self.root), action="save", name="Hero", rig="Hero_Rig", overwrite=True)
        self.assertEqual(existing.read_bytes(), b"NEW-BLEND")
        self.assertEqual(result["saved"], "Hero")
        fake.data.libraries.write.assert_called_once()

    def test_tools_expose_overwrite_schema_and_raise_risk_for_overwrite(self):
        for tool in (ExportGltfTool(), CharacterLibraryTool()):
            self.assertIn("overwrite", tool.input_schema["properties"])
            self.assertEqual(tool.input_schema["properties"]["overwrite"]["type"], "boolean")
            self.assertEqual(tool.get_risk_level({}), RiskLevel.LOW)
            self.assertEqual(tool.get_risk_level({"overwrite": False}), RiskLevel.LOW)
            self.assertEqual(tool.get_risk_level({"overwrite": True}), RiskLevel.MEDIUM)
            self.assertEqual(tool.risk_level, RiskLevel.LOW)

    def test_mcp_gates_overwrite_calls_as_medium_risk(self):
        registry = ToolRegistry()
        registry.register(ExportGltfTool())
        registry.register(CharacterLibraryTool())
        host = RegistryToolHost(
            registry, adapter=MagicMock(),
            exposure=ExposurePolicy.allow_all_except(["export_gltf", "character_library"]),
            submit=lambda fn, timeout=60.0: fn(),
            allow_gated=lambda: False,
        )
        refused = host.call_tool("export_gltf", {"object_names": ["Cube"], "filename": "crate.glb", "overwrite": True})
        self.assertFalse(refused["success"])
        self.assertEqual(refused["error"]["type"], "APPROVAL_REQUIRED")
        refused = host.call_tool("character_library", {"action": "save", "name": "Hero", "rig": "Hero_Rig", "overwrite": True})
        self.assertEqual(refused["error"]["type"], "APPROVAL_REQUIRED")


if __name__ == "__main__":
    unittest.main()
