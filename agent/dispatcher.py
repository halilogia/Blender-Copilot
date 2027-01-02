"""ToolDispatcher for validating arguments and dispatching tool execution.

Zero Blender dependencies. Pure Python.
"""

from collections.abc import Mapping
from typing import Any, Dict, Optional, Tuple
from core.logging_utils import get_logger
from core.types import ToolResult
from tools.registry import ToolRegistry, ToolNotFoundError
from agent.models import ToolCall

_logger = get_logger("dispatcher")

_BOOLEAN_STRINGS = {"true": True, "false": False}
_PROPERTY_TYPE_CHECKS = {
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "string": lambda value: isinstance(value, str),
    "array": lambda value: isinstance(value, (list, tuple)),
    "object": lambda value: isinstance(value, Mapping),
}


def _invalid_argument_type(tool_name: str, field: str, expected: str, value: Any) -> ToolResult:
    actual = type(value).__name__
    return ToolResult.fail(
        tool=tool_name,
        error_type="INVALID_ARGUMENT",
        message=f"Argument '{field}' for tool '{tool_name}' must be {expected}, got {actual}.",
        details={"field": field, "expected_type": expected, "actual_type": actual},
    )


def _validate_argument_types(
    schema: Dict[str, Any], arguments: Dict[str, Any], tool_name: str
) -> Tuple[Optional[ToolResult], Dict[str, Any]]:
    """Shallow-check declared property types and normalize boolean strings."""
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not arguments:
        return None, arguments
    normalized = dict(arguments)
    for field, value in arguments.items():
        prop_schema = properties.get(field)
        if not isinstance(prop_schema, dict):
            continue
        expected = prop_schema.get("type")
        if expected == "boolean":
            if isinstance(value, bool):
                continue
            if isinstance(value, str) and value in _BOOLEAN_STRINGS:
                normalized[field] = _BOOLEAN_STRINGS[value]
                continue
            return _invalid_argument_type(tool_name, field, expected, value), normalized
        checker = _PROPERTY_TYPE_CHECKS.get(expected)
        if checker is not None and not checker(value):
            return _invalid_argument_type(tool_name, field, expected, value), normalized
    return None, normalized


class ToolDispatcher:
    """Dispatches validated tool calls against a ToolRegistry and Adapter."""

    def __init__(self, registry: ToolRegistry, adapter: Any):
        self.registry = registry
        self.adapter = adapter

    def dispatch(self, tool_call: ToolCall) -> ToolResult:
        """Validate and execute a single tool call.

        Args:
            tool_call: The ToolCall instance containing tool_name and arguments.

        Returns:
            ToolResult: The standardized tool execution outcome.
        """
        tool_name = tool_call.tool_name

        # 1. Resolve tool from registry
        if not self.registry.exists(tool_name):
            return ToolResult.fail(
                tool=tool_name,
                error_type="TOOL_NOT_FOUND",
                message=f"Tool '{tool_name}' is not registered in ToolRegistry.",
                details={"queried_tool": tool_name},
            )

        tool = self.registry.get(tool_name)
        schema = tool.input_schema
        arguments = tool_call.arguments or {}

        # 2. Validate input schema: required fields
        required_fields = schema.get("required", [])
        for field in required_fields:
            if field not in arguments:
                return ToolResult.fail(
                    tool=tool_name,
                    error_type="INVALID_ARGUMENT",
                    message=f"Missing required argument '{field}' for tool '{tool_name}'.",
                    details={"missing_field": field, "required": required_fields},
                )

        # 3. Validate declared property types (shallow)
        type_error, arguments = _validate_argument_types(schema, arguments, tool_name)
        if type_error is not None:
            return type_error

        # 4. Validate additional properties if forbidden
        if schema.get("additionalProperties") is False:
            allowed_properties = set(schema.get("properties", {}).keys())
            unexpected = [arg for arg in arguments if arg not in allowed_properties]
            if unexpected:
                return ToolResult.fail(
                    tool=tool_name,
                    error_type="INVALID_ARGUMENT",
                    message=f"Unexpected argument(s) {unexpected} for tool '{tool_name}'.",
                    details={"unexpected": unexpected, "allowed": list(allowed_properties)},
                )

        # 5. Execute tool through adapter (a task's 'before' snapshot is taken ahead of its first tool)
        try:
            baseline = getattr(self.adapter, "task_ensure_baseline", None)
            if callable(baseline) and tool_name not in ("task_report", "task_rollback"):
                baseline()
        except Exception as exc:
            _logger.debug("task_ensure_baseline failed before %s: %s", tool_name, exc)
        try:
            return tool.execute(self.adapter, **arguments)
        except Exception as exc:
            return ToolResult.fail(
                tool=tool_name,
                error_type="DISPATCHER_ERROR",
                message=f"Unhandled exception executing tool '{tool_name}': {str(exc)}",
                details={"exception": type(exc).__name__},
            )
