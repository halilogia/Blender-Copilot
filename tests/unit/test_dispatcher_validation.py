"""Unit tests for shallow argument type validation in ToolDispatcher."""

import unittest

from agent.dispatcher import ToolDispatcher
from agent.models import ToolCall
from core.types import RiskLevel, ToolResult
from tools.base import BaseTool
from tools.mutations.export_gltf import ExportGltfTool
from tools.registry import ToolRegistry


class RecordingTool(BaseTool):
    name = "record_types"
    description = "Records arguments for dispatcher type checks."
    risk_level = RiskLevel.READ_ONLY
    input_schema = {
        "type": "object",
        "properties": {
            "flag": {"type": "boolean"},
            "count": {"type": "integer"},
            "ratio": {"type": "number"},
            "label": {"type": "string"},
            "items": {"type": "array", "items": {"type": "number"}},
            "payload": {"type": "object"},
            "mode": {"type": "string", "enum": ["alpha", "beta"]},
            "untyped": {"description": "No declared type."},
        },
        "additionalProperties": False,
    }

    def __init__(self):
        self.received = None
        self.calls = 0

    def execute(self, adapter, **kwargs) -> ToolResult:
        self.calls += 1
        self.received = kwargs
        return ToolResult.ok(self.name, {"received": kwargs})


class RecordingAdapter:
    def __init__(self):
        self.kwargs = None

    def export_gltf(self, **kwargs):
        self.kwargs = kwargs
        return ToolResult.ok("export_gltf", {"kwargs": kwargs})


class TestDispatcherTypeValidation(unittest.TestCase):
    def setUp(self):
        self.tool = RecordingTool()
        self.registry = ToolRegistry()
        self.registry.register(self.tool)
        self.dispatcher = ToolDispatcher(registry=self.registry, adapter=None)

    def _dispatch(self, arguments):
        return self.dispatcher.dispatch(
            ToolCall(call_id="call_types", tool_name=self.tool.name, arguments=arguments)
        )

    def test_boolean_string_false_is_converted_to_false(self):
        result = self._dispatch({"flag": "false"})
        self.assertTrue(result.success)
        self.assertIs(self.tool.received["flag"], False)
        self.assertEqual(self.tool.calls, 1)

    def test_boolean_string_true_is_converted_to_true(self):
        result = self._dispatch({"flag": "true"})
        self.assertTrue(result.success)
        self.assertIs(self.tool.received["flag"], True)

    def test_invalid_boolean_strings_and_types_are_rejected(self):
        for bad_value in ("yes", "FALSE", "0", 1, 0, None, []):
            with self.subTest(value=bad_value):
                result = self._dispatch({"flag": bad_value})
                self.assertFalse(result.success)
                self.assertEqual(result.error.type, "INVALID_ARGUMENT")
        self.assertEqual(self.tool.calls, 0)

    def test_wrong_types_are_rejected(self):
        cases = [
            ("count", "3"),
            ("count", 1.5),
            ("count", True),
            ("ratio", "1.5"),
            ("ratio", False),
            ("label", 5),
            ("items", {}),
            ("items", "1,2,3"),
            ("payload", []),
            ("payload", "text"),
        ]
        for field, bad_value in cases:
            with self.subTest(field=field, value=bad_value):
                result = self._dispatch({field: bad_value})
                self.assertFalse(result.success)
                self.assertEqual(result.error.type, "INVALID_ARGUMENT")
                self.assertEqual(result.error.details.get("field"), field)
        self.assertEqual(self.tool.calls, 0)

    def test_correct_types_pass_through_unchanged(self):
        arguments = {
            "flag": False,
            "count": 3,
            "ratio": 1.5,
            "label": "hello",
            "items": [1, 2],
            "payload": {"nested": True},
        }
        result = self._dispatch(arguments)
        self.assertTrue(result.success)
        self.assertEqual(self.tool.received, arguments)
        self.assertIs(self.tool.received["flag"], False)
        self.assertIs(self.tool.received["ratio"], 1.5)

    def test_integer_is_accepted_as_number(self):
        result = self._dispatch({"ratio": 2})
        self.assertTrue(result.success)
        self.assertEqual(self.tool.received["ratio"], 2)

    def test_enum_and_nested_shapes_are_not_validated(self):
        result = self._dispatch({"mode": "outside-enum", "items": ["not-a-number"]})
        self.assertTrue(result.success)
        self.assertEqual(self.tool.received["mode"], "outside-enum")
        self.assertEqual(self.tool.received["items"], ["not-a-number"])

    def test_export_gltf_overwrite_string_false_reaches_adapter_as_false(self):
        registry = ToolRegistry()
        registry.register(ExportGltfTool())
        adapter = RecordingAdapter()
        dispatcher = ToolDispatcher(registry=registry, adapter=adapter)
        result = dispatcher.dispatch(
            ToolCall(
                call_id="call_export",
                tool_name="export_gltf",
                arguments={
                    "object_names": ["Cube"],
                    "filename": "crate.glb",
                    "overwrite": "false",
                },
            )
        )
        self.assertTrue(result.success)
        self.assertIs(adapter.kwargs["overwrite"], False)

    def test_export_gltf_overwrite_string_true_reaches_adapter_as_true(self):
        registry = ToolRegistry()
        registry.register(ExportGltfTool())
        adapter = RecordingAdapter()
        dispatcher = ToolDispatcher(registry=registry, adapter=adapter)
        result = dispatcher.dispatch(
            ToolCall(
                call_id="call_export_true",
                tool_name="export_gltf",
                arguments={
                    "object_names": ["Cube"],
                    "filename": "crate.glb",
                    "overwrite": "true",
                },
            )
        )
        self.assertTrue(result.success)
        self.assertIs(adapter.kwargs["overwrite"], True)


if __name__ == "__main__":
    unittest.main()
