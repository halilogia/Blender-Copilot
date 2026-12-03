# AGENTS.md — Agent Governance & Coding Rules

Operating rules for every AI agent (and human contributor) changing **Blender - Copilot**.
Binding context: [ARCHITECTURE.md](ARCHITECTURE.md), [KNOWLEDGE.md](KNOWLEDGE.md), [SKILLS.md](SKILLS.md),
[CONTRIBUTING.md](CONTRIBUTING.md), [DESIGN.md](DESIGN.md).

---

## 1. Product Boundary

Blender - Copilot is a native Blender 5.2 add-on: an LLM agent with deterministic grounding, gated
mutations, atomic undo, closed-loop verification, and a GPU viewport HUD. It is not a code runner, not a
file manager, and not a cloud service.

**Agents must not:**
- execute arbitrary user or model Python (`exec` / `eval` / `run_script`) outside an approved sandbox;
- save or overwrite the user's `.blend` without an explicit request;
- add runtime dependencies, network calls outside `agent/http_client.py`, or new `subprocess` use outside
  `agent/agy_cli_provider.py`;
- weaken approval, verification, or undo to make a test pass;
- delete user work, tests, migrations, or documentation to resolve a failure.

---

## 2. Roles

| Role | Responsibility | Authority |
| :--- | :--- | :--- |
| **Human operator** | Sets goals, approves risky actions live, owns `Ctrl+S`, runs the GUI acceptance round | Final decision; may reject any plan |
| **Agent runtime (in-product)** | Calls tools, plans, repairs plans, summarizes results | Cannot self-approve MEDIUM/HIGH tools |
| **Coding agent (you)** | Implements, tests, documents, verifies | Must follow the gates below |
| **Maintainer** | Reviews PRs, cuts releases, owns SemVer and manifest version | Merge and release |
| **MCP client agent** (Claude Code, Codex) | Uses the local bridge tools | Token-scoped; exposure policy applies |

The LLM never selects the transport, never bypasses the approval gate, and never receives unverified
mutation state.

---

## 3. Architecture Rules

1. **Thread discipline.** `bpy` only on the Blender main thread through `TimerBridge.tick()` and
   `AgentRuntime.process_event()`. Network only on `AgentWorker`.
2. **Zero dependencies.** Standard library only in `agent/`, `adapter/`, `core/`, `tools/`.
   Prefer stdlib and existing modules over new abstractions.
3. **Layering.** Pure logic in `core/`; `bpy`/`bmesh` in `adapter/`; tool schemas and risk in `tools/`;
   transport in `agent/`; UI in `ui/`; MCP in `bridge/`. No horizontal dumping grounds.
4. **Tool contract.** Subclass `BaseTool`; declare `name`, `description`, `input_schema`, `risk_level`.
   Failures return `ToolResult.fail(CODE)`. No empty `except` blocks.
5. **Mutation checklist.** Adapter method + `push_undo_step()`, verifier rule, `MUTATION_TOOLS` memory entry,
   registry in `__init__.py`, exposure policy classification — all five, or the change is incomplete.
6. **Geometry intent.** Prefer `create_from_spec`, `loft_profiles`, `place_on_socket` over hand-computed
   coordinates; solve constraints in pure Python, compile in one atomic undo step.
7. **Single UI path.** HUD and N-panel both call the existing `ai_sidebar.*` operators. Never duplicate logic.
8. **Context economy.** Respect `MAX_CONTEXT_CHARS=15000`; tools are grouped into packs; do not inflate
   tool descriptions with what a schema already says.
9. **Docs stay short.** Each Markdown file ≤200 lines, one responsibility. Behaviour → `CHANGELOG.md`;
   remaining work → `ROADMAP.md`; live checklists → `TASKS.md`; invariants → `KNOWLEDGE.md`.
10. **Git safety.** Additive commits only. Never `git reset --hard`, `git push --force`, `git clean -fd`,
    or `git checkout .`. Do not commit keys, logs, `__pycache__`, or `archives/`.

---

## 4. Coding Guidelines

- Match surrounding style: dataclasses for data, explicit types on public functions, module docstring
  stating whether the module touches `bpy`, snake_case tools, nouns for modules.
- Keep modules focused. Split before a file becomes a second responsibility; a 500+ line source file is a
  review failure unless it is a generated table.
- Prefer surgical edits to full rewrites. Preserve comments and architectural documentation.
- Tests accompany behaviour: unit tests must run offline without Blender; integration tests prove live
  datablock effects. Use local HTTP servers on port 0 and deterministic fakes, never real API keys.
- No invented telemetry, fake demo data, placeholder metrics, or hard-coded pass values in tests.
- Error messages must name the failing entity and code; include expected vs actual for verification.
- Every mutation must remain undoable in one step and verifiable from tool arguments.

---

## 5. Verification Commands

Run from the repository root (`C:\Users\Halil Emre\Desktop\GitHub\Public\Blender Copilot`).

```bash
# 1. Offline unit suite (no Blender required)
python tests/run_unit_tests.py

# 2. Focused unit target while iterating
python tests/run_unit_tests.py tests/unit/test_hardening.py

# 3. Headless Blender integration suite (Blender 5.2 on PATH)
python tests/run_all_blender_tests.py

# 4. Manual live provider check (configured endpoint only, never CI)
python tests/manual/test_live_openai_endpoint.py

# 5. MCP smoke bench through a real agent
python scripts/demo_bench_mcp.py --only crate

# 6. Model measurements -> docs/MODELS.md
python scripts/model_report.py
```

Expected gate before claiming completion: unit green, headless 38/38 suites, hardening green, and the
relevant integration suite for the changed subsystem. Report the exact commands and outcomes; never claim a
run you did not execute. On Windows PowerShell use `python tests/run_unit_tests.py`; for headless Blender use
the configured `blender.exe --background --python tests/run_all_blender_tests.py` when `blender` is not on PATH.

---

## 6. Change Workflow

1. **Read before write.** Use `read_outline` / symbol reads for large files; locate symbols with
   `find_symbol` and callers with `find_references`.
2. **State the invariant you are touching.** If the change crosses threads, approvals, verification, or
   undo, re-read the matching section of `KNOWLEDGE.md` first.
3. **Implement the smallest working diff**, including the five mutation touchpoints when applicable.
4. **Test once, thoroughly.** Run the focused suite during development and the full gate once at the end.
5. **Document the behaviour delta.** `CHANGELOG.md` under `[Unreleased]`; update `TASKS.md` checkboxes only
   when reality changed; update `ROADMAP.md` only for remaining work.
6. **Review your own diff.** Check for inline colours in HUD code, `bpy` in `core/`, network imports outside
   `http_client.py`, and unguarded scene mutation.
7. **Report facts.** Commands, results, files changed, and any skipped step with its reason.

---

## 7. Definition of Done

- [ ] Add-on enables and unloads without errors; `bl_info` and `blender_manifest.toml` versions agree.
- [ ] Every mutation is one `Ctrl+Z` step and passes `ChangeVerifier`.
- [ ] Risky actions are gated and the rejection path returns `USER_REJECTED` to the model.
- [ ] Thread boundary and zero-dependency rules hold; hardening tests pass.
- [ ] Tests added or updated; unit and relevant integration suites pass.
- [ ] Docs updated and under 200 lines; links valid.
- [ ] No secrets, logs, caches, or generated archives staged for commit.

## Hafıza
- Oturum başında .agents/memory/MEMORY.md indeksini oku.
