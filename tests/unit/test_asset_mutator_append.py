"""Unit tests for cross-platform .blend append paths in asset_mutator."""

import os
import posixpath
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

from adapter.mutators import asset_mutator


class _FakeObject:
    def __init__(self, name):
        self.name = name


class _FakeObjects(list):
    def keys(self):
        return [obj.name for obj in self]


class _FakeBpy:
    def __init__(self):
        self.data = SimpleNamespace(objects=_FakeObjects([_FakeObject("Existing")]))

        def append(**kwargs):
            candidate = kwargs.get("filename")
            if not any(obj.name == candidate for obj in self.data.objects):
                self.data.objects.append(_FakeObject(candidate))
            return {"FINISHED"}

        self.wm_append = MagicMock(side_effect=append)
        self.ops = SimpleNamespace(wm=SimpleNamespace(append=self.wm_append))


class _FakePosixPath:
    """Minimal Path replacement that keeps POSIX paths on any host OS."""

    def __init__(self, value):
        self._value = str(value)

    def __truediv__(self, other):
        return _FakePosixPath(posixpath.join(self._value, str(other)))

    def resolve(self):
        return self

    def is_file(self):
        return True

    def __str__(self):
        return self._value

    @property
    def suffix(self):
        return posixpath.splitext(self._value)[1]

    @property
    def stem(self):
        return posixpath.splitext(posixpath.basename(self._value))[0]


class TestAssetMutatorAppendPaths(unittest.TestCase):
    def test_blend_append_uses_os_path_separator(self):
        fake_bpy = _FakeBpy()
        with tempfile.TemporaryDirectory() as root:
            blend_path = Path(root) / "chair.blend"
            blend_path.write_bytes(b"fake-blend")
            with patch.dict(sys.modules, {"bpy": fake_bpy}), patch.object(
                sys.modules["adapter.mutators"], "push_undo_step", MagicMock()
            ):
                result = asset_mutator.import_asset("chair.blend", asset_library_root=root)

            abs_p = str(blend_path.resolve())
            expected_directory = os.path.join(abs_p, "Object") + os.sep
            expected_filepath = os.path.join(abs_p, "Object", "chair")

            self.assertTrue(result.success, result.error.message if result.error else "")
            fake_bpy.wm_append.assert_called_once()
            kwargs = fake_bpy.wm_append.call_args.kwargs
            self.assertEqual(kwargs["directory"], expected_directory)
            self.assertEqual(kwargs["filepath"], expected_filepath)
            self.assertEqual(kwargs["filename"], "chair")

    def test_blend_append_posix_paths_contain_no_backslash(self):
        fake_bpy = _FakeBpy()
        posix_os = SimpleNamespace(
            environ={"BLENDER_AI_ASSET_DIR": "/asset-library"},
            path=posixpath,
            sep="/",
        )
        with patch.object(asset_mutator, "os", posix_os), patch.object(
            asset_mutator, "Path", _FakePosixPath
        ), patch.object(asset_mutator, "is_safe_path", return_value=True), patch.dict(
            sys.modules, {"bpy": fake_bpy}
        ), patch.object(
            sys.modules["adapter.mutators"], "push_undo_step", MagicMock()
        ):
            result = asset_mutator.import_asset("chair.blend")

        self.assertTrue(result.success, result.error.message if result.error else "")
        fake_bpy.wm_append.assert_called_once()
        kwargs = fake_bpy.wm_append.call_args.kwargs
        self.assertEqual(kwargs["directory"], "/asset-library/chair.blend/Object/")
        self.assertEqual(kwargs["filepath"], "/asset-library/chair.blend/Object/chair")
        self.assertNotIn("\\", kwargs["directory"])
        self.assertNotIn("\\", kwargs["filepath"])


if __name__ == "__main__":
    unittest.main()
