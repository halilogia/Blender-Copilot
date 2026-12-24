"""Turn lifecycle and event processing helpers for AgentRuntime.

Extracted from AgentRuntime to isolate prompt startup, event routing,
provider response handling, and tool execution loops. Zero Blender (bpy) dependencies.
"""

import json
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, Optional

from core.events import (
    AgentErrorEvent,
    ApprovalRequiredEvent,
    FinalResponseReadyEvent,
    PromptSubmittedEvent,
    ProviderResponseReadyEvent,
    ShutdownEvent,
    ToolResultReadyEvent,
    TurnMetrics,
)
from core.logging_utils import get_logger
from core.types import ToolResult
from agent.context_builder import ContextBuilder, ImageResolutionError
from agent.event_router import EventRoute
from agent.history import HistoryKind
from agent.models import (
    AgentResult,
    ChatMessage,
    ProviderErrorType,
    ProviderResponse,
    Role,
)
from agent.policy import ApprovalDecision
from agent.state_machine import AgentState

if TYPE_CHECKING:
    from agent.runtime import AgentRuntime

_logger = get_logger("runtime")


def _record_turn_error(
    runtime: "AgentRuntime",
    turn_id: str,
    error_type: str,
    message: str,
    title: str,
    summary: str,
    detail: str,
    final_text: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    emit_event: bool = True,
) -> AgentResult:
    """Transition runtime to ERROR, record history/event, and clear active turn."""
    runtime.state_machine.transition_to(AgentState.ERROR)
    if runtime._current_metrics:
        runtime._current_metrics.t_completed = time.time()

    err_result = AgentResult(
        final_text=final_text if final_text is not None else f"Error: {message}",
        tool_results=list(runtime._current_tool_results),
        state=AgentState.ERROR.value,
    )
    runtime._last_result = err_result
    runtime.history.add(
        item_id=f"{turn_id}_error",
        turn_id=turn_id,
        kind=HistoryKind.ERROR,
        title=title,
        status="ERROR",
        summary=summary,
        detail=detail,
    )
    if emit_event:
        runtime.event_queue.put(
            AgentErrorEvent(
                error_type=error_type,
                message=message,
                turn_id=turn_id,
                details=details if details is not None else {},
            )
        )
    runtime._current_turn_id = None
    return err_result


def start_prompt(
    runtime: "AgentRuntime",
    prompt: str,
    image_id: Optional[str] = None,
    expected_visual_description: Optional[str] = None,
    history_item_id: Optional[str] = None,
) -> str:
    """Start one prompt immediately; the public method handles queuing."""
    if runtime.state_machine.current_state in (AgentState.PROCESSING, AgentState.EXECUTING_TOOL):
        _logger.warning(
            "Rejected prompt submission while state=%s turn_id=%s",
            runtime.state_machine.current_state.value,
            runtime._current_turn_id,
        )
        raise RuntimeError("Active turn in progress. Prompt must be queued by submit_prompt.")

    try:
        begin = getattr(getattr(runtime.dispatcher, "adapter", None), "task_begin", None)
        if callable(begin):
            begin(str(prompt or "")[:60])
    except Exception:
        _logger.debug("task_begin failed", exc_info=True)

    if runtime.state_machine.current_state == AgentState.ERROR:
        runtime.state_machine.reset()

    try:
        runtime.conversation.validate_sequence()
    except ValueError:
        if runtime._active_conversation_start is None:
            raise
        _logger.warning("Discarding incomplete conversation tail before new prompt")
        runtime._discard_active_turn_context()

    runtime._turn_counter += 1
    turn_id = f"turn_{runtime._turn_counter}"
    runtime._current_turn_id = turn_id
    runtime._current_prompt = prompt
    runtime._expected_visual_description = expected_visual_description
    runtime._current_tool_results = []
    runtime._current_tool_round = 0
    runtime._current_plan_repairs = 0
    runtime._streaming_text = ""
    runtime._current_cancel_event = threading.Event()
    runtime._current_metrics = TurnMetrics(turn_id=turn_id, t_submitted=time.time())
    _logger.info("Submitted turn %s (prompt_length=%d)", turn_id, len(prompt))

    runtime._active_conversation_start = len(runtime.conversation)
    runtime.conversation.add_message(ChatMessage(role=Role.USER, content=prompt, image_id=image_id))

    runtime._maybe_compact_context()

    runtime.state_machine.transition_to(AgentState.PROCESSING)
    runtime.event_queue.put(PromptSubmittedEvent(prompt=prompt, turn_id=turn_id))

    hist_detail = f"{prompt}\n[Attached image: {image_id}]" if image_id else prompt
    if history_item_id:
        runtime.history.update(
            history_item_id,
            turn_id=turn_id,
            title=f"User: {prompt[:36]}",
            status="RUNNING",
            summary=prompt,
            detail=hist_detail,
        )
    else:
        runtime.history.add(
            item_id=f"{turn_id}_user",
            turn_id=turn_id,
            kind=HistoryKind.USER,
            title=f"User: {prompt[:36]}",
            status="SENT",
            summary=prompt,
            detail=hist_detail,
        )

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
            runtime.event_queue.put(
                AgentErrorEvent(
                    error_type="IMAGE_NOT_FOUND",
                    message=str(exc),
                    turn_id=turn_id,
                    details={"image_id": exc.image_id},
                )
            )
            return turn_id

    runtime.worker.submit_task(
        turn_id=turn_id,
        prompt=prompt,
        tool_results=None,
        cancel_event=runtime._current_cancel_event,
        context=context,
    )
    return turn_id


def _handle_provider_error(runtime: "AgentRuntime", event: Any) -> Optional[AgentResult]:
    _logger.error(
        "Provider error turn=%s type=%s message=%s",
        event.turn_id,
        event.type.value if hasattr(event.type, "value") else event.type,
        event.message,
    )
    if event.type == ProviderErrorType.CANCELLED or (
        runtime._current_cancel_event and runtime._current_cancel_event.is_set()
    ):
        return None

    type_str = event.type.value if hasattr(event.type, "value") else str(event.type)
    return _record_turn_error(
        runtime,
        turn_id=event.turn_id,
        error_type=f"PROVIDER_{type_str}",
        message=event.message,
        title=f"Error: PROVIDER_{type_str}",
        summary=event.message,
        detail=f"Provider Error: {event.message}\nDetails: {event.details}",
        details=event.details or {},
    )


def _handle_final_response(runtime: "AgentRuntime", event: Any, resp: Any) -> AgentResult:
    runtime.state_machine.transition_to(AgentState.IDLE)
    if runtime._current_metrics:
        runtime._current_metrics.t_completed = time.time()

    final_text = (
        runtime._streaming_text
        if runtime._streaming_text
        else ((resp.assistant_text if resp else None) or "İşlem tamamlandı.")
    )
    runtime._streaming_text = ""

    runtime.conversation.add_message(
        ChatMessage(
            role=Role.ASSISTANT,
            content=final_text,
        )
    )

    result = AgentResult(
        final_text=final_text,
        tool_results=list(runtime._current_tool_results),
        state=AgentState.IDLE.value,
    )
    runtime._last_result = result
    runtime.history.add(
        item_id=f"{event.turn_id}_assistant",
        turn_id=event.turn_id,
        kind=HistoryKind.ASSISTANT,
        title=f"Assistant: {final_text[:36]}",
        status="DONE",
        summary=final_text[:120],
        detail=final_text,
    )
    runtime.event_queue.put(
        FinalResponseReadyEvent(
            final_text=final_text,
            turn_id=event.turn_id,
            tool_results=runtime._current_tool_results,
            metrics=runtime._current_metrics,
        )
    )
    runtime._current_turn_id = None
    return result


def _handle_propose_plan_call(
    runtime: "AgentRuntime",
    event: Any,
    tool_call: Any,
) -> Optional[AgentResult]:
    if runtime._is_repair_proposal():
        if runtime._current_plan_repairs >= runtime.max_plan_repairs:
            err_msg = f"Maximum plan repairs limit reached ({runtime.max_plan_repairs})."
            err_content = json.dumps(
                {"error": err_msg, "type": "MAX_PLAN_REPAIRS_EXCEEDED"},
                ensure_ascii=False,
            )
            runtime.conversation.add_message(
                ChatMessage(
                    role=Role.TOOL,
                    content=err_content,
                    tool_call_id=tool_call.call_id,
                    name="propose_plan",
                )
            )
            tool_res = ToolResult.fail(
                tool="propose_plan",
                error_type="MAX_PLAN_REPAIRS_EXCEEDED",
                message=err_msg,
                details={
                    "max_plan_repairs": runtime.max_plan_repairs,
                    "current_plan_repairs": runtime._current_plan_repairs,
                },
            )
            runtime._current_tool_results.append(tool_res)
            runtime._fill_missing_tool_results(
                "An earlier tool call in the same message ended the turn, "
                "so this one was not run. Call it again if it is still needed."
            )
            return _record_turn_error(
                runtime,
                turn_id=event.turn_id,
                error_type="MAX_PLAN_REPAIRS_EXCEEDED",
                message=err_msg,
                title="Error: MAX_PLAN_REPAIRS_EXCEEDED",
                summary=err_msg,
                detail=f"Plan repair limit reached: {err_msg}",
                details={
                    "max_plan_repairs": runtime.max_plan_repairs,
                    "current_plan_repairs": runtime._current_plan_repairs,
                },
            )

        runtime._current_plan_repairs += 1

    args = dict(tool_call.arguments or {})
    args.pop("overall_risk", None)
    try:
        review = runtime.request_plan_review(args, call_id=tool_call.call_id)
    except Exception as exc:
        _logger.exception("Plan review construction failed")
        runtime._last_plan_validation_error = f"Plan validation failed: {exc}"
        review = None

    if review is None:
        err_msg = (
            getattr(runtime, "_last_plan_validation_error", None)
            or "Plan validation failed: Invalid plan structure."
        )
        err_content = json.dumps(
            {"error": err_msg, "type": "PLAN_VALIDATION_FAILED"},
            ensure_ascii=False,
        )
        runtime.conversation.add_message(
            ChatMessage(
                role=Role.TOOL,
                content=err_content,
                tool_call_id=tool_call.call_id,
                name="propose_plan",
            )
        )
        tool_res = ToolResult.fail(
            tool="propose_plan",
            error_type="PLAN_VALIDATION_FAILED",
            message=err_msg,
        )
        runtime._current_tool_results.append(tool_res)
        runtime._fill_missing_tool_results(
            "An earlier tool call in the same message ended the turn, "
            "so this one was not run. Call it again if it is still needed."
        )
        return _record_turn_error(
            runtime,
            turn_id=event.turn_id,
            error_type="PLAN_VALIDATION_FAILED",
            message=err_msg,
            title="Error: PLAN_VALIDATION_FAILED",
            summary=err_msg,
            detail=f"Plan validation failed: {err_msg}",
        )
    return None


def _handle_tool_calls(runtime: "AgentRuntime", event: Any, resp: Any) -> Optional[AgentResult]:
    runtime._current_tool_round += 1
    if runtime._current_tool_round > runtime.max_tool_rounds:
        err_msg = f"Maximum tool rounds limit reached ({runtime.max_tool_rounds})."
        return _record_turn_error(
            runtime,
            turn_id=event.turn_id,
            error_type="MAX_TOOL_ROUNDS_EXCEEDED",
            message=err_msg,
            title="Error: MAX_TOOL_ROUNDS_EXCEEDED",
            summary=err_msg,
            detail=f"Loop guard triggered: {err_msg}",
            details={
                "max_rounds": runtime.max_tool_rounds,
                "current_round": runtime._current_tool_round,
            },
        )

    asst_text = runtime._streaming_text if runtime._streaming_text else (resp.assistant_text or None)
    runtime.conversation.add_message(
        ChatMessage(
            role=Role.ASSISTANT,
            content=asst_text,
            tool_calls=resp.tool_calls,
        )
    )
    runtime._streaming_text = ""

    t_tools_start = time.perf_counter()
    for tool_call in resp.tool_calls:
        if runtime._current_cancel_event and runtime._current_cancel_event.is_set():
            return None

        if tool_call.tool_name == "propose_plan":
            return _handle_propose_plan_call(runtime, event, tool_call)

        tool = (
            runtime.dispatcher.registry.get(tool_call.tool_name)
            if runtime.dispatcher.registry.exists(tool_call.tool_name)
            else None
        )
        decision = runtime.policy.evaluate(tool, tool_call)

        if decision == ApprovalDecision.REQUIRE_APPROVAL:
            pending = runtime.policy.create_pending_approval(
                turn_id=event.turn_id,
                tool=tool,
                tool_call=tool_call,
            )
            runtime._pending_approval = pending
            runtime.state_machine.transition_to(AgentState.PENDING_APPROVAL)

            runtime.history.add(
                item_id=f"{event.turn_id}_approval_{pending.approval_id}",
                turn_id=event.turn_id,
                kind=HistoryKind.TOOL,
                title=f"Approval Required: {pending.tool_name}",
                status="PENDING",
                summary=pending.human_readable_description,
                detail=(
                    f"Action '{pending.tool_name}' (risk: {pending.risk_level.value}) "
                    f"requires user confirmation.\nID: {pending.approval_id}"
                ),
            )

            runtime.event_queue.put(
                ApprovalRequiredEvent(
                    approval_id=pending.approval_id,
                    tool_name=pending.tool_name,
                    risk_level=pending.risk_level.value,
                    description=pending.human_readable_description,
                    turn_id=event.turn_id,
                )
            )
            return None

        runtime.state_machine.transition_to(AgentState.EXECUTING_TOOL)
        tool_res = runtime._execute_and_verify(tool_call)
        runtime._current_tool_results.append(tool_res)

        args_str = (
            json.dumps(tool_call.arguments, indent=2, sort_keys=True)
            if tool_call.arguments
            else "{}"
        )
        if tool_res.success:
            res_str = json.dumps(tool_res.data, indent=2, sort_keys=True)
            status_badge = "OK"
            summary_str = f"{tool_call.tool_name} completed."
            tool_content = json.dumps(tool_res.data, ensure_ascii=False)
        else:
            res_str = f"Error: {tool_res.error.message}\nType: {tool_res.error.type}"
            status_badge = "FAIL"
            summary_str = f"Error: {tool_res.error.message}"
            tool_content = json.dumps(
                {"error": tool_res.error.message, "type": tool_res.error.type},
                ensure_ascii=False,
            )
        detail_str = f"Tool: {tool_call.tool_name}\nArguments:\n{args_str}\n\nResult:\n{res_str}"

        image_id = None
        if tool_res.success and isinstance(tool_res.data, dict):
            image_id = tool_res.data.get("image_id")
            if not image_id and isinstance(tool_res.data.get("visual_verification"), dict):
                image_id = tool_res.data["visual_verification"].get("image_id")

        runtime.conversation.add_message(
            ChatMessage(
                role=Role.TOOL,
                content=tool_content,
                tool_call_id=tool_call.call_id,
                name=tool_call.tool_name,
                image_id=image_id,
            )
        )

        runtime.history.add(
            item_id=f"{event.turn_id}_tool_{len(runtime._current_tool_results)}",
            turn_id=event.turn_id,
            kind=HistoryKind.TOOL,
            title=f"Tool: {tool_call.tool_name}",
            status=status_badge,
            summary=summary_str,
            detail=detail_str,
        )
        runtime.event_queue.put(ToolResultReadyEvent(tool_result=tool_res, turn_id=event.turn_id))

        if not tool_res.success and not runtime.continue_on_tool_failure:
            runtime.state_machine.transition_to(AgentState.ERROR)
            if runtime._current_metrics:
                runtime._current_metrics.t_completed = time.time()

            terminal_text = f"Tool failure: {tool_res.error.message}"
            error_result = AgentResult(
                final_text=terminal_text,
                tool_results=list(runtime._current_tool_results),
                state=AgentState.ERROR.value,
            )
            runtime._last_result = error_result
            runtime.event_queue.put(
                AgentErrorEvent(
                    error_type=tool_res.error.type if tool_res.error else "TOOL_FAILURE",
                    message=tool_res.error.message,
                    turn_id=event.turn_id,
                    details=tool_res.error.details,
                )
            )
            runtime._fill_missing_tool_results(
                "An earlier tool call in the same message failed, "
                "so this one was not run."
            )
            runtime._current_turn_id = None
            return error_result

        runtime.state_machine.transition_to(AgentState.PROCESSING)

    if runtime._current_metrics:
        runtime._current_metrics.t_tools_duration += time.perf_counter() - t_tools_start

    if runtime._current_cancel_event and runtime._current_cancel_event.is_set():
        return None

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
            return _record_turn_error(
                runtime,
                turn_id=event.turn_id,
                error_type="IMAGE_NOT_FOUND",
                message=str(exc),
                title="Error: IMAGE_NOT_FOUND",
                summary=str(exc),
                detail=f"ImageResolutionError: {exc}\nImage ID: {exc.image_id}",
                final_text=f"Error (IMAGE_NOT_FOUND): {exc}",
                details={"image_id": exc.image_id},
            )

    runtime.worker.submit_task(
        turn_id=event.turn_id,
        prompt=runtime._current_prompt,
        tool_results=runtime._current_tool_results,
        cancel_event=runtime._current_cancel_event,
        context=context,
    )
    return None


def process_event(runtime: "AgentRuntime", event: Any) -> Optional[AgentResult]:
    """Process an event on the main thread (called by timer pump)."""
    event_turn_id = getattr(event, "turn_id", None)
    if event_turn_id is not None and event_turn_id != runtime._current_turn_id:
        if not isinstance(event, (ShutdownEvent,)):
            runtime._stale_events_count += 1
            return None

    if runtime._current_metrics and runtime._current_metrics.t_first_event is None:
        runtime._current_metrics.t_first_event = getattr(event, "timestamp", None) or time.time()

    route = runtime._event_router.route(event)

    if route == EventRoute.STREAMING_TEXT_DELTA:
        runtime._streaming_text += event.delta
        return None
    elif route == EventRoute.TEXT_DELTA:
        runtime._streaming_text += event.text
        return None
    elif route == EventRoute.TOOL_CALL_DELTA:
        return None

    if route == EventRoute.PROVIDER_ERROR:
        return _handle_provider_error(runtime, event)

    if route == EventRoute.PROVIDER_COMPLETED:
        tool_calls = list(getattr(runtime.provider, "last_tool_calls", []))
        is_final = not bool(tool_calls)
        resp = ProviderResponse(
            assistant_text=runtime._streaming_text if runtime._streaming_text else None,
            tool_calls=tool_calls,
            is_final=is_final,
        )
        event = ProviderResponseReadyEvent(response=resp, turn_id=event.turn_id)
        route = EventRoute.PROVIDER_RESPONSE_READY

    if route == EventRoute.PROVIDER_RESPONSE_READY:
        if runtime._current_cancel_event and runtime._current_cancel_event.is_set():
            return None

        resp = event.response
        if resp is None or not resp.tool_calls:
            return _handle_final_response(runtime, event, resp)

        return _handle_tool_calls(runtime, event, resp)

    if route == EventRoute.AGENT_ERROR:
        _logger.error(
            "Agent error turn=%s type=%s message=%s details=%s",
            event.turn_id,
            event.error_type,
            event.message,
            event.details,
        )
        return _record_turn_error(
            runtime,
            turn_id=event.turn_id,
            error_type=event.error_type,
            message=event.message,
            title=f"Error: {event.error_type}",
            summary=event.message,
            detail=f"Error Type: {event.error_type}\nMessage: {event.message}\nDetails: {event.details}",
            emit_event=False,
        )

    return None
