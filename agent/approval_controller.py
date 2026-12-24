"""Approval and rejection lifecycle controller for tool calls and plans.

Extracted from AgentRuntime to keep approval validation, execution, rejection
feedback, and worker resumption isolated. Zero Blender (bpy) dependencies.
"""

import json
import time
from typing import TYPE_CHECKING, Any, Optional

from core.events import AgentErrorEvent, ApprovalResolvedEvent, ToolResultReadyEvent
from core.types import ToolResult
from agent.context_builder import ContextBuilder, ImageResolutionError
from agent.history import HistoryKind
from agent.models import AgentResult, ChatMessage, Role
from agent.plan_models import PlanStatus
from agent.policy import InvalidApprovalError, NoPendingApprovalError
from agent.state_machine import AgentState

if TYPE_CHECKING:
    from agent.runtime import AgentRuntime


def _validate_pending_plan(runtime: "AgentRuntime", approval_id: str) -> Any:
    """Validate active pending plan review against approval_id and active turn."""
    review = runtime._pending_plan_review
    if review is None or runtime.state_machine.current_state != AgentState.PENDING_APPROVAL:
        raise NoPendingApprovalError("No plan is currently pending approval.")
    if review.approval_id != approval_id:
        raise InvalidApprovalError(
            f"Approval ID mismatch: expected '{review.approval_id}', got '{approval_id}'."
        )
    if review.turn_id != runtime._current_turn_id:
        raise InvalidApprovalError(
            f"Stale approval request: pending turn '{review.turn_id}' does not match active turn '{runtime._current_turn_id}'."
        )
    if approval_id in runtime._consumed_plan_tokens:
        raise InvalidApprovalError(f"Plan approval '{approval_id}' already consumed.")
    if runtime._current_cancel_event and runtime._current_cancel_event.is_set():
        runtime._pending_plan_review = None
        return None
    runtime._pending_plan_review = None
    return review


def _validate_pending_tool(runtime: "AgentRuntime", approval_id: str) -> Any:
    """Validate active pending tool approval against approval_id and active turn."""
    pending = runtime._pending_approval
    if pending is None or runtime.state_machine.current_state != AgentState.PENDING_APPROVAL:
        raise NoPendingApprovalError("No tool call is currently pending approval.")
    if pending.approval_id != approval_id:
        raise InvalidApprovalError(
            f"Approval ID mismatch: expected '{pending.approval_id}', got '{approval_id}'."
        )
    if pending.turn_id != runtime._current_turn_id:
        raise InvalidApprovalError(
            f"Stale approval request: pending turn '{pending.turn_id}' does not match active turn '{runtime._current_turn_id}'."
        )
    if runtime._current_cancel_event and runtime._current_cancel_event.is_set():
        runtime._pending_approval = None
        return None
    runtime._pending_approval = None
    return pending


def _build_context_and_submit(runtime: "AgentRuntime", turn_id: str) -> Optional[AgentResult]:
    """Build updated provider context and submit the next worker step."""
    context = None
    if hasattr(runtime.provider, "stream_chat"):
        tools = runtime._request_tools()
        try:
            context = ContextBuilder.build(
                conversation=runtime.conversation,
                tools=tools,
                image_resolver=runtime._resolve_image_bytes,
            )
        except ImageResolutionError as exc:
            runtime.state_machine.transition_to(AgentState.ERROR)
            if runtime._current_metrics:
                runtime._current_metrics.t_completed = time.time()
            runtime.history.add(
                item_id=f"{turn_id}_error",
                turn_id=turn_id,
                kind=HistoryKind.ERROR,
                title="Error: IMAGE_NOT_FOUND",
                status="ERROR",
                summary=str(exc),
                detail=f"ImageResolutionError: {exc}\nImage ID: {exc.image_id}",
            )
            err_res = AgentResult(
                final_text=f"Error (IMAGE_NOT_FOUND): {exc}",
                tool_results=list(runtime._current_tool_results),
                state=AgentState.ERROR.value,
            )
            runtime._last_result = err_res
            runtime.event_queue.put(
                AgentErrorEvent(
                    error_type="IMAGE_NOT_FOUND",
                    message=str(exc),
                    turn_id=turn_id,
                    details={"image_id": exc.image_id},
                )
            )
            runtime._current_turn_id = None
            return err_res

    runtime.worker.submit_task(
        turn_id=turn_id,
        prompt=runtime._current_prompt,
        tool_results=list(runtime._current_tool_results),
        cancel_event=runtime._current_cancel_event,
        context=context,
    )
    return None


def approve_plan(runtime: "AgentRuntime", approval_id: str) -> Any:
    """Approve pending plan review; executes immutable plan once and resumes agent loop."""
    review = _validate_pending_plan(runtime, approval_id)
    if review is None:
        return None

    runtime.event_queue.put(
        ApprovalResolvedEvent(
            approval_id=approval_id,
            decision="APPROVED",
            tool_name="plan",
            turn_id=review.turn_id,
        )
    )
    runtime.state_machine.transition_to(AgentState.EXECUTING_TOOL)
    summary = runtime._execute_approved_plan(review)
    runtime._last_plan_summary = runtime._plan_task_state(review, summary=summary)

    summary_dict = summary.to_dict() if hasattr(summary, "to_dict") else {"status": "SUCCESS"}
    summary_content = json.dumps(summary_dict, ensure_ascii=False)
    tool_call_id = review.call_id or f"call_{review.approval_id}"

    runtime.conversation.add_message(
        ChatMessage(
            role=Role.TOOL,
            content=summary_content,
            tool_call_id=tool_call_id,
            name="propose_plan",
        )
    )

    is_success = getattr(summary, "status", None) == PlanStatus.COMPLETED
    if is_success:
        tool_res = ToolResult.ok(tool="propose_plan", data=summary_dict)
        status_badge = "OK"
        summary_str = (
            f"Plan '{review.title}' completed "
            f"({getattr(summary, 'steps_completed', 0)}/{getattr(summary, 'steps_total', 0)} steps)."
        )
    else:
        err_msg = getattr(summary, "failure_reason", None) or "Plan execution failed"
        tool_res = ToolResult.fail(
            tool="propose_plan",
            error_type="PLAN_EXECUTION_FAILED",
            message=err_msg,
            details=summary_dict,
        )
        status_badge = "FAIL"
        summary_str = f"Plan '{review.title}' failed: {err_msg}"

    runtime._current_tool_results.append(tool_res)

    runtime.history.add(
        item_id=f"{review.turn_id}_plan_exec_{len(runtime._current_tool_results)}",
        turn_id=review.turn_id,
        kind=HistoryKind.TOOL,
        title=f"Plan: {review.title} [Approved]",
        status=status_badge,
        summary=summary_str,
        detail=json.dumps(summary_dict, indent=2, sort_keys=True),
    )
    runtime.event_queue.put(ToolResultReadyEvent(tool_result=tool_res, turn_id=review.turn_id))

    runtime._fill_missing_tool_results(
        "An earlier tool call in the same message needed the user's decision, "
        "so this one was not run. Call it again if it is still needed."
    )
    runtime.state_machine.transition_to(AgentState.PROCESSING)

    err_res = _build_context_and_submit(runtime, review.turn_id)
    if err_res is not None:
        return err_res
    return summary


def reject_plan(runtime: "AgentRuntime", approval_id: str) -> Any:
    """Reject pending plan review; zero steps execute and informs LLM via ToolResult."""
    review = _validate_pending_plan(runtime, approval_id)
    if review is None:
        return None

    runtime._consumed_plan_tokens.add(approval_id)
    runtime._last_plan_summary = runtime._plan_task_state(review, status="REJECTED")

    runtime.event_queue.put(
        ApprovalResolvedEvent(
            approval_id=approval_id,
            decision="REJECTED",
            tool_name="plan",
            turn_id=review.turn_id,
        )
    )

    tool_call_id = review.call_id or f"call_{review.approval_id}"
    rejection_data = {
        "status": "USER_REJECTED",
        "plan_id": review.plan.plan_id,
        "title": review.title,
        "error": f"User rejected execution of plan '{review.title}'.",
        "type": "USER_REJECTED",
    }
    rejection_content = json.dumps(rejection_data, ensure_ascii=False)

    runtime.conversation.add_message(
        ChatMessage(
            role=Role.TOOL,
            content=rejection_content,
            tool_call_id=tool_call_id,
            name="propose_plan",
        )
    )

    tool_res = ToolResult.fail(
        tool="propose_plan",
        error_type="USER_REJECTED",
        message=f"User rejected execution of plan '{review.title}'.",
        details={"plan_id": review.plan.plan_id, "approval_id": approval_id},
    )
    runtime._current_tool_results.append(tool_res)

    runtime.history.add(
        item_id=f"{review.turn_id}_plan_exec_{len(runtime._current_tool_results)}",
        turn_id=review.turn_id,
        kind=HistoryKind.TOOL,
        title=f"Plan: {review.title} [Rejected]",
        status="REJECTED",
        summary=f"User rejected plan '{review.title}'.",
        detail=f"Plan '{review.title}' was rejected by user.\nApproval ID: {approval_id}",
    )
    runtime.event_queue.put(ToolResultReadyEvent(tool_result=tool_res, turn_id=review.turn_id))

    runtime._fill_missing_tool_results(
        "An earlier tool call in the same message needed the user's decision, "
        "so this one was not run. Call it again if it is still needed."
    )
    runtime.state_machine.transition_to(AgentState.PROCESSING)

    return _build_context_and_submit(runtime, review.turn_id)


def approve_tool(runtime: "AgentRuntime", approval_id: str) -> Optional[AgentResult]:
    """Approve execution of the currently pending tool call."""
    pending = _validate_pending_tool(runtime, approval_id)
    if pending is None:
        return None

    runtime.event_queue.put(
        ApprovalResolvedEvent(
            approval_id=approval_id,
            decision="APPROVED",
            tool_name=pending.tool_name,
            turn_id=pending.turn_id,
        )
    )

    runtime.state_machine.transition_to(AgentState.EXECUTING_TOOL)
    t_start = time.perf_counter()
    tool_res = runtime._execute_and_verify(pending.tool_call)
    if runtime._current_metrics:
        runtime._current_metrics.t_tools_duration += time.perf_counter() - t_start
    runtime._current_tool_results.append(tool_res)

    args_str = (
        json.dumps(pending.tool_call.arguments, indent=2, sort_keys=True)
        if pending.tool_call.arguments
        else "{}"
    )
    if tool_res.success:
        res_str = json.dumps(tool_res.data, indent=2, sort_keys=True)
        status_badge = "OK"
        summary_str = f"{pending.tool_name} completed."
        tool_content = json.dumps(tool_res.data, ensure_ascii=False)
    else:
        res_str = f"Error: {tool_res.error.message}\nType: {tool_res.error.type}"
        status_badge = "FAIL"
        summary_str = f"Error: {tool_res.error.message}"
        tool_content = json.dumps(
            {"error": tool_res.error.message, "type": tool_res.error.type},
            ensure_ascii=False,
        )
    detail_str = f"Tool: {pending.tool_name} (Approved)\nArguments:\n{args_str}\n\nResult:\n{res_str}"

    image_id = None
    if tool_res.success and isinstance(tool_res.data, dict):
        image_id = tool_res.data.get("image_id")
        if not image_id and isinstance(tool_res.data.get("visual_verification"), dict):
            image_id = tool_res.data["visual_verification"].get("image_id")

    runtime.conversation.add_message(
        ChatMessage(
            role=Role.TOOL,
            content=tool_content,
            tool_call_id=pending.tool_call.call_id,
            name=pending.tool_name,
            image_id=image_id,
        )
    )

    runtime.history.add(
        item_id=f"{pending.turn_id}_tool_{len(runtime._current_tool_results)}",
        turn_id=pending.turn_id,
        kind=HistoryKind.TOOL,
        title=f"Tool: {pending.tool_name} [Approved]",
        status=status_badge,
        summary=summary_str,
        detail=detail_str,
    )
    runtime.event_queue.put(ToolResultReadyEvent(tool_result=tool_res, turn_id=pending.turn_id))

    if not tool_res.success and not runtime.continue_on_tool_failure:
        runtime.state_machine.transition_to(AgentState.ERROR)
        if runtime._current_metrics:
            runtime._current_metrics.t_completed = time.time()
        err_res = AgentResult(
            final_text=f"Tool failure: {tool_res.error.message}",
            tool_results=list(runtime._current_tool_results),
            state=AgentState.ERROR.value,
        )
        runtime._last_result = err_res
        runtime.event_queue.put(
            AgentErrorEvent(
                error_type=tool_res.error.type if tool_res.error else "TOOL_FAILURE",
                message=tool_res.error.message,
                turn_id=pending.turn_id,
                details=tool_res.error.details,
            )
        )
        runtime._fill_missing_tool_results(
            "An earlier tool call in the same message failed, "
            "so this one was not run."
        )
        runtime._current_turn_id = None
        return err_res

    runtime._fill_missing_tool_results(
        "An earlier tool call in the same message needed the user's decision, "
        "so this one was not run. Call it again if it is still needed."
    )
    runtime.state_machine.transition_to(AgentState.PROCESSING)

    return _build_context_and_submit(runtime, pending.turn_id)


def reject_tool(runtime: "AgentRuntime", approval_id: str) -> Optional[AgentResult]:
    """Reject execution of the currently pending tool call without dispatching."""
    pending = _validate_pending_tool(runtime, approval_id)
    if pending is None:
        return None

    runtime.event_queue.put(
        ApprovalResolvedEvent(
            approval_id=approval_id,
            decision="REJECTED",
            tool_name=pending.tool_name,
            turn_id=pending.turn_id,
        )
    )

    tool_res = ToolResult.fail(
        tool=pending.tool_name,
        error_type="USER_REJECTED",
        message=f"User rejected execution of tool '{pending.tool_name}'.",
        details={"tool_name": pending.tool_name, "approval_id": approval_id},
    )
    runtime._current_tool_results.append(tool_res)

    tool_content = json.dumps(
        {"error": tool_res.error.message, "type": tool_res.error.type},
        ensure_ascii=False,
    )
    detail_str = f"Tool: {pending.tool_name} (Rejected by user)\nID: {approval_id}"

    runtime.conversation.add_message(
        ChatMessage(
            role=Role.TOOL,
            content=tool_content,
            tool_call_id=pending.tool_call.call_id,
            name=pending.tool_name,
        )
    )

    runtime.history.add(
        item_id=f"{pending.turn_id}_tool_{len(runtime._current_tool_results)}",
        turn_id=pending.turn_id,
        kind=HistoryKind.TOOL,
        title=f"Tool: {pending.tool_name} [Rejected]",
        status="REJECTED",
        summary=f"User rejected {pending.tool_name}",
        detail=detail_str,
    )
    runtime.event_queue.put(ToolResultReadyEvent(tool_result=tool_res, turn_id=pending.turn_id))

    runtime._fill_missing_tool_results(
        "An earlier tool call in the same message needed the user's decision, "
        "so this one was not run. Call it again if it is still needed."
    )
    runtime.state_machine.transition_to(AgentState.PROCESSING)

    return _build_context_and_submit(runtime, pending.turn_id)
