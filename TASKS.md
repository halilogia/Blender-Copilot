# TASKS.md — Work Checklist

Live task ledger for **Blender - Copilot**. Completed history stays in
[CHANGELOG.md](CHANGELOG.md); remaining direction and its rationale live in
[ROADMAP.md](ROADMAP.md). Update this file when a checkbox actually changes state.

Current release: **v1.18.1** (Blender 5.2.2 LTS, 995 unit tests, 38/38 headless suites).
Acceptance gate: unit green + headless green + hardening green + live GUI round (user-owned).

---

## 1. Done — shipped milestones

- [x] Core agent runtime: state machine, loop guards, cancellation, stale-turn protection.
- [x] Thread bridge: `ThreadSafeEventQueue` + `TimerBridge` with bounded batch draining.
- [x] Deterministic approval gate with single-use tokens and plan-level batch approval.
- [x] Closed-loop `ChangeVerifier` (pure Python, zero `bpy`) with epsilon tolerances.
- [x] Atomic undo on every mutation (`push_undo_step()`).
- [x] Providers: OpenAI-compatible, Anthropic Messages, local `agy` CLI; shared SSE + tool-call reassembly.
- [x] Grounding tools: scene, selection, object, material, mesh, viewport capture, visual verify.
- [x] Modeling tools: primitives, mesh edit pack, modifiers, booleans, loft, beams, extrusions, spec compiler.
- [x] Materials: presets, shader layers, gradient/rim/coat, bake to texture.
- [x] World pack: `create_terrain` and `scatter` (area, path, terrain, avoidance).
- [x] Film pack: cameras, looks, renders, contact sheets, video, soundtrack, `check_shot`.
- [x] Character pack: part-based rig, poses, animation, expressions, lip sync.
- [x] Quality gates: `check_model`, `check_shot`, `visual_verify` with per-finding fix hints.
- [x] Task ledger v1.18: `task_report`, `task_rollback`, HUD "What changed?" / "Undo AI task".
- [x] Local MCP bridge with token auth and exposure policy; headless server script.
- [x] Claude Code plugin: 9 skills + `/blender-connect`.
- [x] HUD as primary UI: history, menu, settings, task cards, hit-test isolation, theme tokens.
- [x] Model benchmarks: `scripts/model_report.py` → `docs/MODELS.md`.
- [x] Documentation consistency pass: badges, test counts, architecture, changelog.
- [x] Add missing Core Docs: `KNOWLEDGE.md`, `TASKS.md`, `AGENTS.md`.

---

## 2. In progress — current focus

- [ ] **UV + texture line** (ROADMAP step 3): `unwrap_uv` and `bake_material` exist; remaining work is validating
      seam-aware unwrap quality and procedural-to-texture baking across presets, then documenting the glTF path.
- [ ] **HUD polish** from the Unreleased audit: verify every drawn control has a handler, scroll behaviour on long
      answers, and no accidental click-through to the 3D view.
- [ ] **Provider parity**: keep `agy_cli` text-only limits explicit in UI and docs; confirm live provider switching
      closes the old transport cleanly.
- [ ] **Doc hygiene**: every root doc ≤200 lines; `README.md` links all Core Docs.

---

## 3. Live GUI acceptance round (user-owned, no code change)

- [ ] `delete_object` approval: card appears, `Y` approves and mutates, `N` rejects and returns `USER_REJECTED`.
- [ ] `capture_viewport(max_side=256)` vision turn returns `image_id`; no base64 written to disk.
- [ ] Asset import + `Ctrl+Z`: object appears, undo removes it, redo restores it.
- [ ] HUD long response does not overflow; N-panel history and diagnostics render.
- [ ] 500+ object scene: `AssetLibrary.refresh()` + `LocalIndex.query()` stay under 200 ms.
- [ ] Godot AI Sidebar → Settings → Blender connection works in a real window.

---

## 4. Backlog — next, in order

- [ ] **Asset Browser UI**: directory picker, search box, thumbnails.
- [ ] **Update flow badge**: surface `core/update_check.py` status in HUD/menu.
- [ ] **Extensions package**: Blender Extensions store listing and packaging check.
- [ ] **Sandboxed `run_script`**: writes only to the export folder, network and deletes disabled, explicit approval.
      `exec` / `eval` stay banned everywhere else.
- [ ] **Sculpt and free Geometry Nodes editing** (high risk; needs approval and verification design).
- [ ] **Every-task apply/reject window** — deliberately not built; rollback proved less intrusive.
- [ ] **Automatic `.blend` save** — deliberately not built; unsaved user work and `Ctrl+S` belong to the artist.

---

## 5. Deferred / frozen

- [ ] **Real armature / IK / NLA**: part-based characters already export animated `.glb`; reopen only when a game
      truly needs skeletal retargeting.
- [x] Frozen: new film camera presets, music features, props and film effects (quality and core gaps only).
- [x] Dropped: `animate_object` (low value).
- [x] Dropped: mandatory per-task Apply/Reject dialog (rollback is less intrusive).

---

## 6. Release checklist (repeat per version)

- [ ] Bump `blender_manifest.toml` version and keep `bl_info` in sync (the release workflow fails if the `v*` tag does not match both).
- [ ] Update `CHANGELOG.md` (Keep a Changelog, SemVer) and README test badges.
- [ ] Dry-run the release workflow with `workflow_dispatch`; a tag push runs unit tests, version check, `blender --command extension validate`, and requires exactly one zip in `dist/`.
- [ ] `python tests/run_unit_tests.py` → all green.
- [ ] `python tests/run_all_blender_tests.py` → 38/38 suites pass in Blender 5.2 LTS.
- [ ] Hardening suite green (`tests/unit/test_hardening.py`).
- [ ] Docs pass: no file over 200 lines, links valid, screenshots current.
