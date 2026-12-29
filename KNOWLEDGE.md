# KNOWLEDGE.md — Engineering Invariants & Gotchas

Persistent engineering memory for **Blender - Copilot** (v1.18.1, Blender 5.2 LTS).
Read this before changing anything under `agent/`, `adapter/`, `bridge/`, `core/`, `tools/`, or `ui/`.
Deep protocol details live in [ARCHITECTURE.md](ARCHITECTURE.md) and [docs/KNOWLEDGE.md](docs/KNOWLEDGE.md).

---

## 1. Non-Negotiable Invariants

### 1.1 Thread boundary
- `bpy` is single-threaded. All datablock access, tool dispatch, mutation, undo push, viewport capture and UI writes run on the **Blender main thread** via `TimerBridge.tick()`.
- Network I/O (HTTP, SSE, sockets) runs **only** in `AgentWorker` on the background thread.
- `BlenderAdapter` asserts `threading.current_thread() == self._main_thread` and raises `ThreadSafetyViolationError` off-thread. Never bypass this check in tests or new code.

### 1.2 Zero runtime dependencies
- `agent/`, `adapter/`, `core/`, `tools/` use the Python standard library only. No numpy, torch, requests, pip installs, or binary sidecars.
- Network imports (`urllib`, `socket`) are allowed **only** in `agent/http_client.py`.
- `subprocess` is allowed **only** in `agent/agy_cli_provider.py`. Hardening tests enforce both rules.

### 1.3 Tool contract and risk
- Every tool subclasses `BaseTool` and declares non-empty `name`, `description`, `input_schema`, and a `RiskLevel`.
- `READ_ONLY` / `LOW` execute automatically; `MEDIUM` / `HIGH` stop in `AgentState.PENDING_APPROVAL` for explicit user approval. The LLM never decides approval.
- Grounding tools in `tools/read_only/` never mutate datablocks; failures return `ToolResult.fail(...)`, not raised exceptions.

### 1.4 Atomic undo and verification
- Each successful mutation calls `push_undo_step()` (`bpy.ops.ed.undo_push()`), so one `Ctrl+Z` reverts the AI action.
- Every mutation is checked by `ChangeVerifier` against live RNA state before results reach the LLM. Divergence returns `VERIFICATION_FAILED` (epsilon `1e-3`, shortest-angle Euler comparison) and aborts the turn.
- Semantic verification is authoritative; `VisualVerifier` is advisory only (`PASS` / `FAIL` / `UNCERTAIN`) and never rolls back verified state.

### 1.5 Provider determinism
- Transport is chosen by config (`Config.provider`, `BLENDER_AI_PROVIDER`), never guessed by the model.
- Blessed dialects: OpenAI Chat Completions, Anthropic Messages, and the local `agy` CLI. All streaming providers share `SSEParser` + `ToolCallAccumulator`.
- Images are held in memory only; history stores `image_id` references, never PNG bytes or base64.
- `core/update_check.py` checks versions only; it never downloads or installs.

### 1.6 Fifth touchpoint (v1.1 lesson, still true)
A new mutation tool needs **all** of these or verification fails closed:
1. `BlenderAdapter` method + `push_undo_step()`;
2. `ChangeVerifier` rule + `build_change_set_from_result` branch;
3. `MUTATION_TOOLS` entry in `agent/memory.py`;
4. registration in root `__init__.py`;
5. `bridge/exposure_policy.py` classification for MCP exposure.

---

## 2. Critical Gotchas

- **Timer callback identity:** store `self._callback_ref = self._timer_callback` and pass that exact object to both register and unregister. Rebuilt bound methods break `bpy.app.timers.unregister`.
- **SSE chunking:** TCP chunks split UTF-8 characters, lines and events. `SSEParser` works on raw bytes, buffers until `\n\n` / `\r\n\r\n`, strips exactly one space after `data:`, and caps events at 64 KB.
- **Tool-call streaming:** deltas arrive fragmented and are keyed by integer `index`. `ToolCallAccumulator.finalize()` must validate non-empty `call_id`, non-empty tool name, and JSON-object arguments.
- **Context ceiling:** `ContextBuilder` enforces `MAX_CONTEXT_CHARS=15000`. Add grounding data as compact structured results, not prose.
- **Loop guards:** `max_tool_rounds=5` and `max_plan_repairs=1` terminate runaway turns with structured errors. Do not raise these limits to hide a planning bug.
- **Approval tokens are single-use.** `runtime.approve()` consumes the token; replay or stale `turn_id` events are dropped and counted.
- **HUD hit testing:** click registry is rebuilt every draw and zero-size rects are ignored. New HUD controls must stop propagation, or clicks fall through to the 3D view and deselect objects.
- **Theme tokens only:** colours, spacing (4/8/16/24) and type sizes (14/12/11/10) live in `ui/gpu_overlay/theme.py`. A unit test fails on inline colours in the renderer.
- **N-panel is a launcher:** features belong in the HUD. Add behaviour to the shared `ai_sidebar.*` operators, not to a second UI path.
- **Procedural materials are lost on glTF export.** Use `bake_material` when the result must survive in Godot/Unity; image textures and `.glb` are file-first (write temp, verify, move).
- **Socket types matter:** Principled BSDF `Emission Color` needs a 4-element RGBA tuple on Blender 4.0+/5.0+. Three elements raise `TypeError`.
- **Bevel width is model-wide.** On joined thin parts a large bevel self-intersects and inverts normals; `polish_model` clamps overlap, and `check_model` reports `INVERTED_PART`.
- **Mesh edits prefer `bmesh`** over screen-context `bpy.ops`, which needs a fragile editor context.
- **`agy_cli` limits:** text only (`PROVIDER_UNSUPPORTED` for images), tool calls arrive as a JSON block, and a missing binary is `CONFIGURATION_ERROR` (never a hang).
- **Tool packs save context:** core modeling tools are always sent; `film`, `characters`, `textures`, `world` load by keyword or `enable_tools`. Over MCP all tools stay visible.
- **Blender 4.2–4.5 vs 5.0+ API differences:** Resolve Eevee engine dynamically via `RenderSettings.bl_rna.properties["engine"].enum_items` (`BLENDER_EEVEE_NEXT` vs `BLENDER_EEVEE`), and branch compositor access on `hasattr(scn, "compositing_node_group")` (`scn.compositing_node_group` on 5.0+ vs `scn.use_nodes`/`scn.node_tree` on 4.2–4.5).
- **Endpoint & bridge fail-closed rules:** `core/config.py` `is_local_endpoint` must parse exact authority/host without `urllib` (never substring `"://localhost"`), and `bridge/tool_host.py` `_risk_of()` must default to `RiskLevel.HIGH` on errors.

---

## 3. Conventions

- **Naming:** tools are snake_case verbs (`create_terrain`, `task_rollback`); agent modules are nouns (`runtime`, `verifier`, `policy`); pure logic lives in `core/`, `bpy` code in `adapter/mutators|readers/`.
- **Geometry intent:** prefer `create_from_spec` (AssetSpec IR), `loft_profiles`, `place_on_socket` over free-hand coordinates. Constraints (Z=0 ground contact, sockets, manifold output) are solved in pure Python and compiled in one atomic undo step.
- **Errors:** structured `ToolResult.fail(CODE)` with stable codes (`OBJECT_NOT_FOUND`, `INVALID_ARGUMENT`, `USER_REJECTED`, `VERIFICATION_FAILED`, `ASSET_NOT_FOUND`, `ASSET_LIBRARY_UNCONFIGURED`, `VIEWPORT_UNAVAILABLE`, `PROVIDER_UNSUPPORTED`). Never use empty `catch` blocks.
- **Persistence:** preferences in `bpy.utils.user_resource('CONFIG')/blender_ai_sidebar/config.json`; environment variables override file values.
- **Docs:** every doc stays under 200 lines. Update `CHANGELOG.md` for behaviour, `ROADMAP.md` only for remaining work, and `TASKS.md` for live checklists.

---

## 4. Testing Knowledge

- Unit suite: `python tests/run_unit_tests.py` — offline, no Blender, uses local HTTP servers on port 0 and test doubles for full protocol round-trips.
- Headless suite: `python tests/run_all_blender_tests.py` — live `bpy.data`, timers, UIList, datablock verification.
- Headless failures must call `sys.exit(1)`; Blender otherwise exits `0` on failed asserts.
- Manual live-endpoint check: `python tests/manual/test_live_openai_endpoint.py` (requires a configured endpoint; not a substitute for offline tests).
- MCP smoke bench: `python scripts/demo_bench_mcp.py --only crate`; model measurements: `python scripts/model_report.py`.

---

## 5. Where to Look

| Question | File |
| :--- | :--- |
| Turn lifecycle, events, state machine | `ARCHITECTURE.md` §2–3, `agent/runtime.py` |
| Thread bridge and timers | `ui/timer_bridge.py`, `core/event_queue.py` |
| Approval and plan review | `agent/policy.py`, `agent/plan_*.py` |
| Verification rules | `core/change_set.py`, `agent/verifier.py` |
| Blender mutations and undo | `adapter/blender_adapter.py`, `adapter/mutators/` |
| Task report and rollback | `adapter/task_ledger.py`, `tools/mutations/task_rollback.py` |
| MCP bridge and exposure | `bridge/`, `docs/MCP.md` |
| HUD rendering and tokens | `ui/gpu_overlay/` |
| Model benchmarks | `docs/MODELS.md`, `scripts/model_report.py` |
