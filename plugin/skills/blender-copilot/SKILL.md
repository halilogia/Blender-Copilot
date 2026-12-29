---
name: blender-copilot
description: >-
  Use Blender through Blender Copilot's safe, undoable MCP tools
  (`blender-copilot`), or guide the user to connect Blender when the MCP
  bridge is unreachable.
---

# Blender Copilot

## When unreachable
- If `blender-copilot` MCP tools are missing or fail to connect, **stop
  immediately**. Do NOT probe the filesystem, download Blender, or run
  `pip`/`uv` to install PyPI `blender-mcp` (unrelated package).
- Reply plainly and briefly: ask the user to open Blender with the **Blender
  Copilot** MCP bridge enabled (or configure `BLENDER_PATH` /
  `BLENDER_COPILOT_REPO` for headless fallback), then try again.

## When connected
- **Inspect before mutating:** call `inspect_scene` first (pass
  `include_file_info: true` when checking file health, datablocks, linked
  libraries, or missing assets).
- **Verify visually and numerically:** after modeling or lighting changes, run
  `frame_view` + `capture_viewport`; run `check_model` before `export_gltf`.
- **Stay inside typed tools:** never ask to run arbitrary Python or bypass
  approval/gated tools. Review `task_report` after multi-step changes and never
  overwrite `.blend` files unless explicitly asked.
- **Delegate specialized workflows** to the bundled skills:
  - `blender-game-assets` — low-poly props, UVs, procedural baking, `.glb` export
  - `blender-to-godot` — Blender-to-Godot pipeline, scale, collisions
  - `blender-cinematic-shot` — lighting, camera moves, renders, video edits
  - `blender-character-animation` — rigging, lip sync, sequences, clips
  - `blender-character-artist`, `blender-vehicle-artist`, `blender-lego-artist`,
    `blender-procedural-pipeline`, `blender-asset-optimization`
