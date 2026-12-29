"""AgentRuntime coordinating the execution loop across Provider, Dispatcher, and State Machine.

Main-thread-owned state coordinator supporting both synchronous turns and
asynchronous event-driven execution across background worker threads.
Zero Blender (bpy) dependencies. Pure Python.
"""

import json
import time
import threading
from typing import Any, Dict, List, Optional, Tuple, Union

from core.events import (
    AgentErrorEvent,
    ApprovalRequiredEvent,
    ApprovalResolvedEvent,
    CancelRequestedEvent,
    Event,
    FinalResponseReadyEvent,
    PromptSubmittedEvent,
    ProviderResponseReadyEvent,
    ShutdownEvent,
    StreamingTextDeltaEvent,
    ToolResultReadyEvent,
    TurnMetrics,
)
from core.event_queue import ThreadSafeEventQueue
from core.types import ToolResult
from core.logging_utils import get_logger
from agent.context_builder import ContextBuilder, ImageResolutionError
from agent.dispatcher import ToolDispatcher
from agent.event_router import EventRoute, EventRouter
from agent.history import HistoryKind, RuntimeHistory
from agent.prompt_queue import PromptQueue, QueuedPrompt
from agent.runtime_snapshot import RuntimeSnapshot
from agent.timeline_models import build_timeline_projection
from agent.verifier import ChangeVerifier, build_change_set_from_result
from agent.visual_verifier import (
    VisualResultParser,
    VisualVerificationResult,
    VisualVerificationStatus,
    VisualVerifier,
)
from agent.policy import (
    ApprovalDecision,
    ApprovalPolicy,
    InvalidApprovalError,
    NoPendingApprovalError,
    PendingApproval,
)
from core.tool_packs import filter_tools, packs_for_text, valid_packs
from agent.models import (
    AgentResult,
    ChatMessage,
    Conversation,
    ProviderError,
    ProviderErrorType,
    ProviderResponse,
    ProviderStreamEvent,
    Role,
    TextDelta,
    ToolCall,
)
from agent.provider import BaseProvider
from agent.state_machine import AgentState, AgentStateMachine
from agent.visual_verifier import VISUAL_VERIFY_KEYWORDS, should_verify_visually
from agent.worker import AgentWorker
from agent import approval_controller, turn_processor


_logger = get_logger("runtime")


class AgentRuntime:
    """Agent execution coordinator owning lifecycle state on the main thread."""

    def __init__(
        self,
        provider: Any,
        dispatcher: ToolDispatcher,
        event_queue: Optional[ThreadSafeEventQueue] = None,
        worker: Optional[AgentWorker] = None,
        max_tool_rounds: int = 5,
        policy: Optional[ApprovalPolicy] = None,
        verifier: Optional[Union[ChangeVerifier, bool]] = None,
        visual_verifier: Optional[VisualVerifier] = None,
        max_plan_repairs: int = 1,
        auto_approve_low_risk_plans: bool = False,
        continue_on_tool_failure: bool = False,
    ):
        self.provider = provider
        self.dispatcher = dispatcher
        self.policy = policy or ApprovalPolicy()
        self.state_machine = AgentStateMachine()

        if verifier is False:
            self.verifier = None
        elif isinstance(verifier, ChangeVerifier) or hasattr(verifier, "verify"):
            self.verifier = verifier
        else:
            self.verifier = ChangeVerifier()

        if visual_verifier is not None:
            self.visual_verifier = visual_verifier
        else:
            adapter = getattr(self.dispatcher, "adapter", None)
            self.visual_verifier = VisualVerifier(
                provider=self.provider,
                adapter=adapter,
                image_resolver=self._resolve_image_bytes,
            )

        self.event_queue = event_queue or ThreadSafeEventQueue()
        self.worker = worker or AgentWorker(provider=self.provider, event_queue=self.event_queue)
        self.history = RuntimeHistory()
        self.prompt_queue = PromptQueue(maxsize=20)
        self._event_router = EventRouter()

        # Session Conversation & multi-round loop guard
        self.conversation = Conversation()
        self.max_tool_rounds: int = max_tool_rounds
        self.max_plan_repairs: int = max_plan_repairs
        self.auto_approve_low_risk_plans: bool = bool(auto_approve_low_risk_plans)
        # Iterative work (modeling) needs the model to see a failed call and correct it instead of ending the turn.
        self.continue_on_tool_failure: bool = bool(continue_on_tool_failure)
        # film and character tools are sent only once the request needs them (core/tool_packs.py)
        self.active_packs: set = set()
        self._current_tool_round: int = 0
        self._current_plan_repairs: int = 0
        self._streaming_text: str = ""

        # Main-thread owned session state
        self._turn_counter: int = 0
        self._current_turn_id: Optional[str] = None
        self._current_cancel_event: Optional[threading.Event] = None
        # Index of the first message belonging to the active turn.  If a turn
        # is cancelled or fails between an assistant tool-call and its TOOL
        # result, the incomplete tail must be removed before the next prompt.
        self._active_conversation_start: Optional[int] = None
        self._current_prompt: str = ""
        self._expected_visual_description: Optional[str] = None
        self._current_tool_results: List[ToolResult] = []
        self._pending_approval: Optional[PendingApproval] = None
        self._pending_plan_review = None
        self._last_plan_summary: Optional[Dict[str, Any]] = None
        self._consumed_plan_tokens = set()
        self._current_metrics: Optional[TurnMetrics] = None
        self._last_result: Optional[AgentResult] = None
        self._stale_events_count: int = 0

    @property
    def pending_approval(self) -> Optional[PendingApproval]:
        """Get the active PendingApproval awaiting confirmation, if any."""
        return self._pending_approval

    @property
    def pending_plan_review(self):
        """Get the active PlanReview awaiting batch approval, if any."""
        return self._pending_plan_review

    @property
    def current_plan_repairs(self) -> int:
        """Get the count of plan repair attempts in the active turn."""
        return self._current_plan_repairs

    @property
    def last_plan_summary(self) -> Optional[Dict[str, Any]]:
        """Return the latest plan/task state for UI rendering."""
        return dict(self._last_plan_summary) if self._last_plan_summary else None

    @property
    def current_state(self) -> AgentState:
        """Get the current agent state."""
        return self.state_machine.current_state

    @property
    def streaming_text(self) -> str:
        """Get the accumulated assistant text for the active turn."""
        return self._streaming_text

    @property
    def current_turn_id(self) -> Optional[str]:
        """Get the active turn identifier, if any."""
        return self._current_turn_id

    @property
    def queued_prompts(self) -> List[QueuedPrompt]:
        """Return queued user prompts in FIFO order for UI rendering."""
        return self.prompt_queue.items

    def snapshot(self) -> RuntimeSnapshot:
        """Return one consistent, UI-neutral view of the current runtime state."""
        pending = None
        if self._pending_plan_review is not None:
            pending = dict(self._pending_plan_review.hud_summary())
        elif self._pending_approval is not None:
            pending = {
                "approval_id": self._pending_approval.approval_id,
                "description": self._pending_approval.human_readable_description,
                "risk_level": (
                    self._pending_approval.risk_level.value
                    if hasattr(self._pending_approval.risk_level, "value")
                    else str(self._pending_approval.risk_level)
                ),
                "tool_name": self._pending_approval.tool_name,
            }
        last_response = self._last_result.final_text if self._last_result else ""
        timeline, active_turn = build_timeline_projection(
            history_items=self.history.items,
            current_turn_id=self._current_turn_id,
            current_prompt=self._current_prompt,
            streaming_text=self._streaming_text,
        )
        return RuntimeSnapshot(
            state=self.current_state.value,
            current_turn_id=self._current_turn_id,
            queued_count=len(self.prompt_queue),
            streaming_text=self._streaming_text,
            last_response_text=last_response or "",
            last_plan_summary=self.last_plan_summary,
            pending_approval=pending,
            history=tuple(item.to_dict() for item in self.history.items),
            timeline=timeline,
            active_turn=active_turn,
        )

    @property
    def last_result(self) -> Optional[AgentResult]:
        """Get the most recent AgentResult."""
        return self._last_result

    @property
    def current_metrics(self) -> Optional[TurnMetrics]:
        """Get metrics for the current or last completed turn."""
        return self._current_metrics

    @property
    def stale_events_count(self) -> int:
        """Count of stale events rejected due to turn_id mismatch."""
        return self._stale_events_count

    def set_visual_verification_expectation(self, description: Optional[str]) -> None:
        """Set or clear explicit expected visual description for subsequent mutations."""
        self._expected_visual_description = description

    def _should_verify_visually(self, prompt: Optional[str]) -> bool:
        """Check if user prompt explicitly requests visual scene verification."""
        return should_verify_visually(prompt)

    # -------------------------------------------------------------------------
    # Execution & Verification Helper (M5 & M7)
    # -------------------------------------------------------------------------

    def _execute_and_verify(
        self,
        tool_call: ToolCall,
        expected_visual_description: Optional[str] = None,
    ) -> ToolResult:
        """Dispatch tool call on the main thread and verify mutation outcomes."""
        tool_res = self.dispatcher.dispatch(tool_call)
        if tool_call.tool_name == "enable_tools" and tool_res.success:
            self.active_packs |= set(valid_packs((tool_res.data or {}).get("enabled", [])))

        # Handle visual_verify tool post-execution
        if tool_call.tool_name == "visual_verify" and tool_res.success and self.visual_verifier:
            data = dict(tool_res.data or {})
            exp_desc = data.get("expected_description", "")
            img_id = data.get("image_id")
            vis_res = self.visual_verifier.verify(
                expected_description=exp_desc,
                image_id=img_id,
                cancel_event=self._current_cancel_event,
                turn_id=self._current_turn_id or "visual_verify",
            )
            data["visual_verification"] = vis_res.to_dict()
            return ToolResult.ok(tool=tool_res.tool, data=data)

        if not tool_res.success or self.verifier is None:
            return tool_res

        change_set = build_change_set_from_result(
            tool_name=tool_call.tool_name,
            arguments=tool_call.arguments or {},
            result_data=tool_res.data or {},
        )
        if change_set is None:
            return tool_res

        verif_result = self.verifier.verify(change_set)

        if not verif_result.passed:
            verif_dict = verif_result.to_dict()
            return ToolResult.fail(
                tool=tool_res.tool,
                error_type="VERIFICATION_FAILED",
                message=verif_result.summary,
                details={
                    "verification": verif_dict,
                    "mismatches": verif_result.mismatches,
                },
                data={
                    "verification": verif_dict,
                },
            )

        # Semantic verification PASS: build successful data
        data = dict(tool_res.data or {})
        data["verification"] = verif_result.to_dict()

        # Check if visual scene verification should run after mutation
        target_visual_desc = (
            expected_visual_description
            or self._expected_visual_description
            or (self._current_prompt if self._should_verify_visually(self._current_prompt) else None)
        )

        if target_visual_desc and self.visual_verifier:
            if self.visual_verifier.provider is None and self.provider is not None:
                self.visual_verifier.provider = self.provider
            try:
                vis_result = self.visual_verifier.verify_after_mutation(
                    semantic_result=verif_result,
                    expected_description=target_visual_desc,
                    image_id=None,
                    cancel_event=self._current_cancel_event,
                    turn_id=self._current_turn_id or "mutation_visual_verify",
                )
                data["visual_verification"] = vis_result.to_dict()
            except ImageResolutionError as exc:
                data["visual_verification"] = VisualVerificationResult(
                    status=VisualVerificationStatus.UNCERTAIN,
                    reason=f"Visual verification failed: Image resolution failed for '{exc.image_id}'.",
                    expected_description=target_visual_desc,
                    image_id=exc.image_id,
                    details={"error_type": "IMAGE_NOT_FOUND", "message": str(exc)},
                ).to_dict()

        return ToolResult.ok(tool=tool_res.tool, data=data)

    def execute_tool_call(
        self,
        tool_call: ToolCall,
        expected_visual_description: Optional[str] = None,
    ) -> ToolResult:
        """Execute and verify a tool call directly on the main thread."""
        return self._execute_and_verify(
            tool_call=tool_call,
            expected_visual_description=expected_visual_description,
        )

    def execute_plan(
        self,
        raw_plan: Any,
        approval_hook: Optional[Any] = None,
        visual_expectations: Optional[Dict[str, str]] = None,
    ) -> Any:
        """Validate and execute a multi-step plan deterministically on the main thread."""
        from agent.plan_executor import PlanExecutor

        executor = PlanExecutor(
            registry=self.dispatcher.registry,
            dispatcher=self.dispatcher,
            runtime=self,
            verifier=self.verifier,
            visual_verifier=self.visual_verifier,
            policy=self.policy,
            approval_hook=approval_hook,
            visual_expectations=visual_expectations,
        )
        return executor.execute_plan(raw_plan)

    def _is_repair_proposal(self) -> bool:
        """Determine whether the next propose_plan is a repair attempt for a failed plan.

        Deterministic and grounded in execution truth: Returns True if any prior
        propose_plan in the current turn failed during execution (PLAN_EXECUTION_FAILED).
        """
        return any(
            tr.tool == "propose_plan"
            and not tr.success
            and tr.error is not None
            and tr.error.type == "PLAN_EXECUTION_FAILED"
            for tr in self._current_tool_results
        )

    def request_plan_review(self, raw_plan: Any, call_id: str = "") -> Any:
        """Validate plan and create single batch-approval review point. No step executes."""
        from agent.plan_review import build_plan_review

        if self._current_turn_id is None:
            self._turn_counter += 1
            self._current_turn_id = f"turn_{self._turn_counter}"
        review, err = build_plan_review(
            raw_plan, self.dispatcher.registry,
            self._current_turn_id, self.policy,
            call_id=call_id)
        if review is None:
            self._last_plan_validation_error = err
            return None
        self._last_plan_validation_error = None
        self._pending_plan_review = review
        self.state_machine.transition_to(AgentState.PENDING_APPROVAL)
        self._last_plan_summary = self._plan_task_state(review)

        # Low-risk plans are safe to execute without interrupting the user.
        # Keep the explicit approval path for medium/high/critical plans.
        auto_approve = (
            self.auto_approve_low_risk_plans
            and review.overall_risk.value in ("READ_ONLY", "LOW")
        )
        if auto_approve:
            _logger.info(
                "Auto-approving low-risk plan %s (%d steps)",
                review.approval_id,
                review.steps_total,
            )
        else:
            self.event_queue.put(ApprovalRequiredEvent(
                approval_id=review.approval_id, tool_name="plan",
                risk_level=review.overall_risk.value,
                description=f"Review plan '{review.title}' ({review.steps_total} steps)",
                turn_id=review.turn_id))
        try:
            self.history.add(
                item_id=f"{review.turn_id}_plan_{review.approval_id}",
                turn_id=review.turn_id, kind=HistoryKind.TOOL,
                title=f"Plan Review: {review.title}",
                status="PENDING",
                summary=f"{review.steps_total} steps, overall risk {review.overall_risk.value}",
                detail="\n".join(
                    f"{i+1}. {s.tool_name} [{s.risk_level.value}] - {s.description}"
                    for i, s in enumerate(review.steps)),
            )
        except Exception as exc:
            _logger.debug("Failed to record plan review in history: %s", exc)

        if auto_approve:
            self.approve_plan(review.approval_id)
        return review

    @staticmethod
    def _plan_task_state(review: Any, summary: Any = None, status: Optional[str] = None) -> Dict[str, Any]:
        """Convert a plan/review into a compact task-list UI payload."""
        result_by_step = {}
        if summary is not None:
            for result in getattr(summary, "step_results", ()):
                result_by_step[result.step_id] = result

        steps = []
        for step in review.plan.steps:
            result = result_by_step.get(step.step_id)
            steps.append({
                "step_id": step.step_id,
                "tool_name": step.tool_name,
                "description": step.description or step.tool_name,
                "status": (
                    result.status.value
                    if result is not None and hasattr(result.status, "value")
                    else (result.status if result is not None else "PENDING")
                ),
                "error_message": getattr(result, "error_message", None) if result else None,
            })

        resolved_status = status
        if resolved_status is None:
            resolved_status = getattr(getattr(summary, "status", None), "value", None) or "PENDING_APPROVAL"
        return {
            "kind": "plan_tasks",
            "plan_id": review.plan.plan_id,
            "title": review.title,
            "status": resolved_status,
            "steps_total": len(steps),
            "steps_completed": sum(1 for item in steps if item["status"] == "COMPLETED"),
            "steps": steps,
        }

    def _discard_active_turn_context(self) -> None:
        """Remove an incomplete active turn from conversation history.

        A cancelled turn may already contain an ASSISTANT message with
        tool_calls but no matching TOOL messages.  Keeping that tail makes
        the next USER message invalid according to the conversation protocol.
        Preserve all completed history before the active turn.
        """
        start = self._active_conversation_start
        if start is None:
            return
        messages = self.conversation.messages
        if 0 <= start <= len(messages):
            self.conversation = Conversation(messages[:start])
        self._active_conversation_start = None

    def _request_tools(self):
        """The tools to send with the next request: the core plus the packs this conversation has loaded."""
        return filter_tools(self.dispatcher.registry.list(), self.active_packs)

    def _fill_missing_tool_results(self, reason: str) -> int:
        """Answer tool calls of the last assistant message that never ran.

        A model may send several tool calls in one message. When one of them needs approval the batch stops there, so
        the calls after it never get a result, and providers reject the next request ("tool results are missing").
        Each skipped call gets a short NOT_EXECUTED result so the model can repeat it if it is still needed.
        """
        messages = list(self.conversation.messages)
        last_index = None
        for i in range(len(messages) - 1, -1, -1):
            if messages[i].role == Role.ASSISTANT and messages[i].tool_calls:
                last_index = i
                break
        if last_index is None:
            return 0
        answered = {m.tool_call_id for m in messages[last_index + 1:] if m.role == Role.TOOL}
        added = 0
        for call in messages[last_index].tool_calls:
            if call.call_id in answered:
                continue
            self.conversation.add_message(
                ChatMessage(
                    role=Role.TOOL,
                    content=json.dumps({"error": reason, "type": "NOT_EXECUTED"}, ensure_ascii=False),
                    tool_call_id=call.call_id,
                    name=call.tool_name,
                )
            )
            added += 1
        return added

    def _execute_approved_plan(self, review: Any) -> Any:
        token = review.approval_id
        try:
            from agent.plan_executor import PlanExecutor

            executor = PlanExecutor(
                registry=self.dispatcher.registry,
                dispatcher=self.dispatcher,
                runtime=self,
                verifier=self.verifier,
                visual_verifier=self.visual_verifier,
                policy=None,
                approval_hook=None,
            )
            summary = executor.execute_plan(review.plan)
            return summary
        finally:
            self._consumed_plan_tokens.add(token)

    def approve_plan(self, approval_id: str) -> Any:
        """Approve pending plan review; executes immutable plan exactly once and resumes agent loop."""
        return approval_controller.approve_plan(self, approval_id)

    def reject_plan(self, approval_id: str) -> Any:
        """Reject pending plan review; zero steps execute and informs LLM via ToolResult."""
        return approval_controller.reject_plan(self, approval_id)

    def verify_visual(
        self,
        expected_description: str,
        image_id: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> VisualVerificationResult:
        """Evaluate scene appearance against expected description via VisualVerifier."""
        if not self.visual_verifier:
            return VisualVerificationResult(
                status=VisualVerificationStatus.UNCERTAIN,
                reason="Visual verification unavailable: No VisualVerifier configured.",
                expected_description=expected_description,
                details={"error_type": "NO_VISUAL_VERIFIER"},
            )
        return self.visual_verifier.verify(
            expected_description=expected_description,
            image_id=image_id,
            cancel_event=cancel_event or self._current_cancel_event,
        )

    # -------------------------------------------------------------------------
    # Asynchronous Event-Driven API (Phase 6 / M2.7)
    # -------------------------------------------------------------------------

    def _resolve_image_bytes(self, image_id: str) -> Optional[bytes]:
        """Resolve raw PNG bytes for an image_id on the main thread."""
        if hasattr(self, "dispatcher") and self.dispatcher and hasattr(self.dispatcher, "adapter"):
            adapter = self.dispatcher.adapter
            if hasattr(adapter, "get_viewport_screenshot"):
                try:
                    return adapter.get_viewport_screenshot(image_id)
                except Exception:
                    return None
        return None

    def _maybe_compact_context(self) -> bool:
        """Apply deterministic rolling memory compaction if context exceeds trigger threshold.

        Guarantees:
        - Only executed when not awaiting approval and not executing tools.
        - Preserves SYSTEM message and the last 2 complete turns.
        - Never mutates RuntimeHistory.
        - Strips expired image_ids from older compacted turns.
        - Retains active turn image_ids.
        """
        if self._pending_approval is not None:
            return False
        if self.state_machine.current_state in (AgentState.PENDING_APPROVAL, AgentState.EXECUTING_TOOL):
            return False

        from agent.memory import (
            compact_conversation,
            prune_conversation_tool_results,
            COMPACTION_TRIGGER_CHARS,
            RETAINED_TURNS_COUNT,
        )

        pruned_conv, was_pruned = prune_conversation_tool_results(
            self.conversation,
            retained_turns=RETAINED_TURNS_COUNT,
        )
        if was_pruned:
            self.conversation = pruned_conv

        compacted_conv, was_compacted = compact_conversation(
            self.conversation,
            trigger_chars=COMPACTION_TRIGGER_CHARS,
            retained_turns=RETAINED_TURNS_COUNT,
        )
        if was_compacted:
            self.conversation = compacted_conv
        return was_pruned or was_compacted

    def export_session_memory(self):
        """Export current session's rolling memory for .blend persistence.

        Extracts tasks, verified mutations, deleted entities, inspections,
        and visual verifications from active conversation.
        Returns None if session has no recorded activity.
        """
        if not self.conversation or not self.conversation.messages:
            return None

        from agent.memory import RollingMemory, partition_conversation_into_turns

        system_msg, prior_summary, turn_clusters = partition_conversation_into_turns(
            self.conversation.messages
        )

        memory = RollingMemory()
        if prior_summary:
            memory.add_turn_cluster(prior_summary)
        for cluster in turn_clusters:
            memory.add_turn_cluster(cluster)

        if (
            not memory.tasks
            and not memory.verified_mutations
            and not memory.deleted_entities
            and not memory.inspections
            and not memory.errors
            and not memory.last_visual_verification
        ):
            return None

        return memory

    def restore_session_memory(self, memory) -> bool:
        """Restore session memory from persisted .blend state.

        Populates conversation with SYSTEM message and deterministic rolling memory summary.
        Always clears the previous session first so no active turn, queued prompt,
        pending approval, or late worker event can leak into the loaded file.
        Returns True if memory was restored, False if empty/skipped.
        """
        self.reset_session()

        if memory is None:
            return False

        if isinstance(memory, dict):
            from agent.memory import RollingMemory
            memory = RollingMemory.from_dict(memory)
            if memory is None:
                return False

        from agent.models import ChatMessage, Conversation, Role
        from agent.context_builder import DEFAULT_SYSTEM_PROMPT

        if (
            not memory.tasks
            and not memory.verified_mutations
            and not memory.deleted_entities
            and not memory.inspections
            and not memory.errors
            and not memory.last_visual_verification
        ):
            return False

        new_conv = Conversation()
        new_conv.add_message(ChatMessage(role=Role.SYSTEM, content=DEFAULT_SYSTEM_PROMPT))

        for msg in memory.build_summary_messages():
            new_conv.add_message(msg)

        new_conv.validate_sequence()
        self.conversation = new_conv
        return True

    def reset_session(self) -> None:
        """Reset conversation and session state to clean initial state.

        Invalidates any active turn and drains queued events. The turn counter is
        intentionally not rewound so a late event from the previous session can
        never match a turn started later in the new session.
        """
        from agent.models import Conversation
        if self._current_cancel_event is not None:
            self._current_cancel_event.set()
        self._current_cancel_event = None
        self._current_turn_id = None
        self.event_queue.clear()
        self.state_machine.reset()
        self.conversation = Conversation()
        self.history.clear()
        self.active_packs.clear()
        self._current_tool_round = 0
        self._current_plan_repairs = 0
        self._streaming_text = ""
        self._current_tool_results = []
        self._pending_approval = None
        self._pending_plan_review = None
        self._active_conversation_start = None
        self._last_plan_summary = None
        self._last_result = None
        self._current_prompt = ""
        self._expected_visual_description = None
        self._current_metrics = None
        self._consumed_plan_tokens.clear()
        self._last_plan_validation_error = None
        self.prompt_queue.clear()

    def submit_prompt(
        self,
        prompt: str,
        image_id: Optional[str] = None,
        expected_visual_description: Optional[str] = None,
    ) -> str:
        """Submit a prompt or queue it behind the active turn."""
        self.active_packs |= packs_for_text(prompt)
        if (
            self._current_turn_id is not None
            or self.state_machine.current_state
            in (AgentState.PROCESSING, AgentState.EXECUTING_TOOL, AgentState.PENDING_APPROVAL)
        ):
            queued = self.prompt_queue.enqueue(
                prompt=prompt,
                image_id=image_id,
                expected_visual_description=expected_visual_description,
            )
            self.history.add(
                item_id=queued.history_item_id,
                turn_id=queued.queue_id,
                kind=HistoryKind.USER,
                title=f"Queued: {prompt[:36]}",
                status="QUEUED",
                summary=prompt,
                detail=f"Waiting behind active turn.\n{prompt}",
            )
            _logger.info("Queued prompt %s behind active turn %s", queued.queue_id, self._current_turn_id)
            return queued.queue_id
        return self._start_prompt(
            prompt,
            image_id=image_id,
            expected_visual_description=expected_visual_description,
        )

    def pump_prompt_queue(self) -> Optional[str]:
        """Start the oldest queued prompt when the runtime is idle."""
        if self._current_turn_id is not None:
            return None
        if self.state_machine.current_state in (
            AgentState.PROCESSING,
            AgentState.EXECUTING_TOOL,
            AgentState.PENDING_APPROVAL,
        ):
            return None
        queued = self.prompt_queue.pop()
        if queued is None:
            return None
        try:
            return self._start_prompt(
                queued.prompt,
                image_id=queued.image_id,
                expected_visual_description=queued.expected_visual_description,
                history_item_id=queued.history_item_id,
            )
        except Exception as exc:
            self.history.update(
                queued.history_item_id,
                status="ERROR",
                title=f"Queue error: {queued.prompt[:30]}",
                summary=str(exc),
                detail=f"Queued prompt could not start: {exc}",
            )
            _logger.exception("Failed to start queued prompt %s", queued.queue_id)
            return None

    def _start_prompt(
        self,
        prompt: str,
        image_id: Optional[str] = None,
        expected_visual_description: Optional[str] = None,
        history_item_id: Optional[str] = None,
    ) -> str:
        """Start one prompt immediately; the public method handles queuing."""
        return turn_processor.start_prompt(
            self,
            prompt,
            image_id=image_id,
            expected_visual_description=expected_visual_description,
            history_item_id=history_item_id,
        )

    def process_event(self, event: Any) -> Optional[AgentResult]:
        """Process an event on the main thread (called by timer pump)."""
        return turn_processor.process_event(self, event)

    def task_open_steps(self) -> int:
        """Undo steps of the open AI task (0 when nothing changed); used by the panel."""
        fn = getattr(getattr(self.dispatcher, "adapter", None), "task_open_steps", None)
        try:
            return int(fn()) if callable(fn) else 0
        except Exception:
            return 0

    def task_changes(self) -> Dict[str, Any]:
        fn = getattr(getattr(self.dispatcher, "adapter", None), "task_peek", None)
        return fn() if callable(fn) else {"changes": [], "empty": True}

    def task_undo(self) -> Dict[str, Any]:
        fn = getattr(getattr(self.dispatcher, "adapter", None), "task_undo", None)
        return fn() if callable(fn) else {"rolled_back": False, "reason": "No task ledger."}

    def cancel_current_turn(self) -> None:
        """Cancel the currently active turn, discarding pending events and approvals."""
        _logger.info(
            "Cancelling turn=%s state=%s",
            self._current_turn_id,
            self.state_machine.current_state.value,
        )
        self._pending_approval = None
        self._pending_plan_review = None
        self._current_plan_repairs = 0
        self._discard_active_turn_context()
        if self._current_turn_id is not None:
            if self._current_cancel_event:
                self._current_cancel_event.set()
            cancelled_turn = self._current_turn_id
            self._current_turn_id = None
            self.history.add(
                item_id=f"{cancelled_turn}_cancel",
                turn_id=cancelled_turn,
                kind=HistoryKind.SYSTEM,
                title="Cancelled",
                status="CANCEL",
                summary=f"Turn '{cancelled_turn}' was cancelled.",
                detail=f"Turn '{cancelled_turn}' was cancelled by user.",
            )
            self.event_queue.put(CancelRequestedEvent(turn_id=cancelled_turn))
            if self.state_machine.current_state != AgentState.IDLE:
                self.state_machine.reset()

    def approve(self, approval_id: str) -> Optional[AgentResult]:
        """Approve execution of the currently pending tool call."""
        return approval_controller.approve_tool(self, approval_id)

    def reject(self, approval_id: str) -> Optional[AgentResult]:
        """Reject execution of the currently pending tool call."""
        return approval_controller.reject_tool(self, approval_id)

    def clear_history(self) -> None:
        """Clear session conversation and tool execution history."""
        self.history.clear()
        self.conversation.clear()
        self._current_prompt = ""
        self._expected_visual_description = None
        self._current_plan_repairs = 0
        self.prompt_queue.clear()
        self._last_plan_summary = None

    def shutdown(self) -> None:
        """Gracefully terminate background workers and queue."""
        self.cancel_current_turn()
        if self.worker:
            self.worker.stop(timeout=0.5)
        self.event_queue.put(ShutdownEvent())

    # -------------------------------------------------------------------------
    # Synchronous Execution API (Phase 5 / M2 Compatibility)
    # -------------------------------------------------------------------------

    def run(
        self,
        prompt: str,
        expected_visual_description: Optional[str] = None,
    ) -> AgentResult:
        """Execute a full turn synchronously.

        Supports both MockProvider (generate) and real providers (stream_chat).
        """
        self._current_prompt = prompt
        self._expected_visual_description = expected_visual_description
        if hasattr(self.provider, "stream_chat"):
            self.state_machine.transition_to(AgentState.PROCESSING)
            self.conversation.add_message(ChatMessage(role=Role.USER, content=prompt))
            tool_results: List[ToolResult] = []
            current_round = 0
            tools = self._request_tools()

            self._maybe_compact_context()

            while True:
                context = ContextBuilder.build(conversation=self.conversation, tools=tools)
                streamed_text = ""
                provider_error = None

                for stream_ev in self.provider.stream_chat(context=context, turn_id="sync_turn"):
                    if isinstance(stream_ev, TextDelta):
                        streamed_text += stream_ev.text
                    elif isinstance(stream_ev, ProviderError):
                        provider_error = stream_ev
                        break

                if provider_error:
                    self.state_machine.transition_to(AgentState.ERROR)
                    return AgentResult(
                        final_text=f"Error: {provider_error.message}",
                        tool_results=tool_results,
                        state=AgentState.ERROR.value,
                    )

                tool_calls = list(getattr(self.provider, "last_tool_calls", []))
                if not tool_calls:
                    final_text = streamed_text or "İşlem tamamlandı."
                    self.conversation.add_message(ChatMessage(role=Role.ASSISTANT, content=final_text))
                    self.state_machine.transition_to(AgentState.IDLE)
                    return AgentResult(
                        final_text=final_text,
                        tool_results=tool_results,
                        state=AgentState.IDLE.value,
                    )

                current_round += 1
                if current_round > self.max_tool_rounds:
                    self.state_machine.transition_to(AgentState.ERROR)
                    return AgentResult(
                        final_text=f"Error: Maximum tool rounds limit reached ({self.max_tool_rounds}).",
                        tool_results=tool_results,
                        state=AgentState.ERROR.value,
                    )

                self.conversation.add_message(
                    ChatMessage(
                        role=Role.ASSISTANT,
                        content=streamed_text or None,
                        tool_calls=tool_calls,
                    )
                )

                for tc in tool_calls:
                    self.state_machine.transition_to(AgentState.EXECUTING_TOOL)
                    res = self._execute_and_verify(tc)
                    tool_results.append(res)
                    tc_content = (
                        json.dumps(res.data, ensure_ascii=False)
                        if res.success
                        else json.dumps({"error": res.error.message, "type": res.error.type}, ensure_ascii=False)
                    )
                    tc_image_id = None
                    if res.success and isinstance(res.data, dict):
                        tc_image_id = res.data.get("image_id")
                        if not tc_image_id and isinstance(res.data.get("visual_verification"), dict):
                            tc_image_id = res.data["visual_verification"].get("image_id")

                    self.conversation.add_message(
                        ChatMessage(
                            role=Role.TOOL,
                            content=tc_content,
                            tool_call_id=tc.call_id,
                            name=tc.tool_name,
                            image_id=tc_image_id,
                        )
                    )

                    if not res.success:
                        self.state_machine.transition_to(AgentState.ERROR)
                        return AgentResult(
                            final_text=f"Tool failure: {res.error.message}",
                            tool_results=tool_results,
                            state=AgentState.ERROR.value,
                        )
                    self.state_machine.transition_to(AgentState.PROCESSING)

        else:
            # Fallback for MockProvider (Phase 5)
            self.state_machine.transition_to(AgentState.PROCESSING)
            initial_response = self.provider.generate(prompt=prompt)

            if initial_response.is_final or not initial_response.tool_calls:
                self.state_machine.transition_to(AgentState.IDLE)
                return AgentResult(
                    final_text=initial_response.assistant_text or "",
                    tool_results=[],
                    state=AgentState.IDLE.value,
                )

            tool_results: List[ToolResult] = []
            for tool_call in initial_response.tool_calls:
                self.state_machine.transition_to(AgentState.EXECUTING_TOOL)
                result = self._execute_and_verify(tool_call)
                tool_results.append(result)

                if not result.success:
                    self.state_machine.transition_to(AgentState.ERROR)
                    error_response = self.provider.generate(prompt=prompt, tool_results=tool_results)
                    terminal_text = error_response.assistant_text or f"Tool failure: {result.error.message}"
                    return AgentResult(
                        final_text=terminal_text,
                        tool_results=tool_results,
                        state=AgentState.ERROR.value,
                    )

                self.state_machine.transition_to(AgentState.PROCESSING)

            final_response = self.provider.generate(prompt=prompt, tool_results=tool_results)
            self.state_machine.transition_to(AgentState.IDLE)

            return AgentResult(
                final_text=final_response.assistant_text or "İşlem tamamlandı.",
                tool_results=tool_results,
                state=AgentState.IDLE.value,
            )

    def reset(self) -> None:
        """Reset the runtime and state machine."""
        self.cancel_current_turn()
        self.conversation.clear()
        self._current_prompt = ""
        self._expected_visual_description = None
        self.state_machine.reset()
