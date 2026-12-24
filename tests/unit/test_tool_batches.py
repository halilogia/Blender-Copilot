"""A model may send several tool calls in one message. If one of them needs approval the batch stops, and the calls after
it must still get a result, or strict providers reject the next request ("tool results are missing").
Pure Python, no Blender."""

import json
import unittest
from unittest.mock import MagicMock

from core.events import ProviderResponseReadyEvent
from core.types import RiskLevel, ToolResult
from agent.dispatcher import ToolDispatcher
from agent.mock_provider import MockProvider
from agent.models import ChatMessage, ProviderResponse, Role, ToolCall
from agent.runtime import AgentRuntime
from agent.state_machine import AgentState
from tools.base import BaseTool
from tools.registry import ToolRegistry


class BatchProbeTool(BaseTool):
    name = "batch_probe"
    description = "Test tool for batched tool-call failure handling."
    input_schema = {
        "type": "object",
        "properties": {"tag": {"type": "string"}, "fail": {"type": "boolean"}},
        "additionalProperties": False,
    }
    risk_level = RiskLevel.READ_ONLY

    def execute(self, adapter, **kwargs) -> ToolResult:
        if kwargs.get("fail"):
            return ToolResult.fail(self.name, "PROBE_FAILED", "probe failed")
        return ToolResult.ok(self.name, {"tag": kwargs.get("tag")})


class ManualBatchProbeTool(BatchProbeTool):
    name = "batch_manual_probe"
    description = "MEDIUM-risk probe that requires explicit approval."
    risk_level = RiskLevel.MEDIUM


def make_runtime():
    return AgentRuntime(provider=MockProvider(), dispatcher=ToolDispatcher(registry=ToolRegistry(), adapter=None))


def batch(runtime, ids, answered):
    runtime.conversation.add_message(ChatMessage(role=Role.USER, content="do three things"))
    runtime.conversation.add_message(ChatMessage(
        role=Role.ASSISTANT, content=None,
        tool_calls=[ToolCall(call_id=i, tool_name="delete_object", arguments={"name": i}) for i in ids]))
    for i in answered:
        runtime.conversation.add_message(ChatMessage(role=Role.TOOL, content="{}", tool_call_id=i, name="delete_object"))


class TestToolBatches(unittest.TestCase):
    def test_calls_after_the_gated_one_get_a_not_executed_result(self):
        rt = make_runtime()
        batch(rt, ["a", "b", "c"], answered=["a"])
        added = rt._fill_missing_tool_results("stopped for approval")
        self.assertEqual(added, 2)
        tool_msgs = [m for m in rt.conversation.messages if m.role == Role.TOOL]
        self.assertEqual({m.tool_call_id for m in tool_msgs}, {"a", "b", "c"})
        skipped = [json.loads(m.content) for m in tool_msgs if m.tool_call_id in ("b", "c")]
        self.assertTrue(all(s["type"] == "NOT_EXECUTED" and s["error"] == "stopped for approval" for s in skipped))
        rt.conversation.validate_sequence()

    def test_nothing_is_added_when_every_call_was_answered(self):
        rt = make_runtime()
        batch(rt, ["a", "b"], answered=["a", "b"])
        self.assertEqual(rt._fill_missing_tool_results("x"), 0)
        rt.conversation.validate_sequence()

    def test_only_the_last_assistant_message_is_considered(self):
        rt = make_runtime()
        batch(rt, ["old"], answered=["old"])
        rt.conversation.add_message(ChatMessage(role=Role.ASSISTANT, content="done with that"))
        rt.conversation.add_message(ChatMessage(role=Role.USER, content="next"))
        batch_ids = ["n1", "n2"]
        rt.conversation.add_message(ChatMessage(
            role=Role.ASSISTANT, content=None,
            tool_calls=[ToolCall(call_id=i, tool_name="delete_object", arguments={}) for i in batch_ids]))
        self.assertEqual(rt._fill_missing_tool_results("x"), 2)

    def test_no_tool_calls_means_nothing_to_do(self):
        rt = make_runtime()
        rt.conversation.add_message(ChatMessage(role=Role.USER, content="hi"))
        self.assertEqual(rt._fill_missing_tool_results("x"), 0)

    def test_failed_call_in_batch_keeps_context_for_next_prompt(self):
        registry = ToolRegistry()
        registry.register(BatchProbeTool())
        runtime = AgentRuntime(
            provider=MockProvider(),
            dispatcher=ToolDispatcher(registry=registry, adapter=None),
            worker=MagicMock(),
            verifier=False,
        )
        turn_id = runtime.submit_prompt("do three things")
        calls = [
            ToolCall(call_id="c1", tool_name="batch_probe", arguments={"tag": "first"}),
            ToolCall(call_id="c2", tool_name="batch_probe", arguments={"tag": "second", "fail": True}),
            ToolCall(call_id="c3", tool_name="batch_probe", arguments={"tag": "third"}),
        ]
        result = runtime.process_event(
            ProviderResponseReadyEvent(
                response=ProviderResponse(assistant_text=None, tool_calls=calls, is_final=False),
                turn_id=turn_id,
            )
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.state, AgentState.ERROR.value)
        runtime.conversation.validate_sequence()
        skipped = [
            m for m in runtime.conversation.messages
            if m.role == Role.TOOL and m.tool_call_id == "c3"
        ]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(json.loads(skipped[0].content)["type"], "NOT_EXECUTED")

        runtime.submit_prompt("next prompt")
        messages = runtime.conversation.messages
        self.assertIn("do three things", [m.content for m in messages if m.role == Role.USER])
        self.assertIn("next prompt", [m.content for m in messages if m.role == Role.USER])
        first_tool = next(
            m for m in messages if m.role == Role.TOOL and m.tool_call_id == "c1"
        )
        self.assertEqual(json.loads(first_tool.content), {"tag": "first"})

    def test_failed_approved_call_in_batch_keeps_context_for_next_prompt(self):
        registry = ToolRegistry()
        registry.register(BatchProbeTool())
        registry.register(ManualBatchProbeTool())
        runtime = AgentRuntime(
            provider=MockProvider(),
            dispatcher=ToolDispatcher(registry=registry, adapter=None),
            worker=MagicMock(),
            verifier=False,
        )
        turn_id = runtime.submit_prompt("do three things")
        calls = [
            ToolCall(call_id="a1", tool_name="batch_probe", arguments={"tag": "first"}),
            ToolCall(
                call_id="a2",
                tool_name="batch_manual_probe",
                arguments={"tag": "second", "fail": True},
            ),
            ToolCall(call_id="a3", tool_name="batch_probe", arguments={"tag": "third"}),
        ]
        runtime.process_event(
            ProviderResponseReadyEvent(
                response=ProviderResponse(assistant_text=None, tool_calls=calls, is_final=False),
                turn_id=turn_id,
            )
        )
        self.assertEqual(runtime.current_state, AgentState.PENDING_APPROVAL)
        result = runtime.approve(runtime.pending_approval.approval_id)
        self.assertIsNotNone(result)
        self.assertEqual(result.state, AgentState.ERROR.value)
        runtime.conversation.validate_sequence()
        skipped = [
            m for m in runtime.conversation.messages
            if m.role == Role.TOOL and m.tool_call_id == "a3"
        ]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(json.loads(skipped[0].content)["type"], "NOT_EXECUTED")

        runtime.submit_prompt("next prompt")
        messages = runtime.conversation.messages
        self.assertIn("do three things", [m.content for m in messages if m.role == Role.USER])
        first_tool = next(
            m for m in messages if m.role == Role.TOOL and m.tool_call_id == "a1"
        )
        self.assertEqual(json.loads(first_tool.content), {"tag": "first"})


if __name__ == "__main__":
    unittest.main()
