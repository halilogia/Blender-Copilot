"""Phase 8: Unit-level hardening tests.

Tests:
1. Runtime isolation (no bpy in core/agent/tools, no adapter in ui, etc.)
2. Security boundary (no eval, exec, subprocess, network calls)
3. JSON serialization hardening (special floats, None, nested data)
4. History memory bound enforcement
5. Concurrent prompt submission rejection
"""

import ast
import json
import math
import os
import unittest
from unittest.mock import MagicMock

from core.types import RiskLevel, ToolError, ToolResult
from agent.models import ToolCall, ProviderResponse, AgentResult
from agent.state_machine import AgentState, AgentStateMachine
from agent.history import RuntimeHistory, HistoryKind, HistoryItem
from agent.runtime import AgentRuntime
from agent.dispatcher import ToolDispatcher
from tools.registry import ToolRegistry


class TestRuntimeIsolationAndSecurity(unittest.TestCase):
    """Verify architectural boundaries and security constraints."""

    def setUp(self):
        self.project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

    def _get_python_files(self, rel_dir: str):
        target_dir = os.path.join(self.project_root, rel_dir)
        py_files = []
        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")
                       and not os.path.isdir(os.path.join(root, d, ".git"))]
            for f in files:
                if f.endswith(".py"):
                    py_files.append(os.path.join(root, f))
        return py_files

    def test_no_bpy_in_pure_python_layers(self):
        """core, agent, and tools must not import bpy."""
        for folder in ["core", "agent", "tools"]:
            files = self._get_python_files(folder)
            for file_path in files:
                with open(file_path, "r", encoding="utf-8") as fh:
                    tree = ast.parse(fh.read(), filename=file_path)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertNotEqual(
                                alias.name, "bpy",
                                f"Forbidden 'import bpy' in {file_path}"
                            )
                    elif isinstance(node, ast.ImportFrom):
                        self.assertNotEqual(
                            node.module, "bpy",
                            f"Forbidden 'from bpy ...' in {file_path}"
                        )
                        if node.module:
                            self.assertFalse(
                                node.module.startswith("bpy."),
                                f"Forbidden 'from bpy... in {file_path}"
                            )

    def test_ui_has_no_direct_adapter_or_tool_access(self):
        """ui layer must not import adapter or tools."""
        files = self._get_python_files("ui")
        for file_path in files:
            with open(file_path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=file_path)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        "adapter" in node.module,
                        f"Forbidden adapter import in {file_path}"
                    )
                    self.assertFalse(
                        "tools" in node.module,
                        f"Forbidden tools import in {file_path}"
                    )

    def test_security_forbidden_calls(self):
        """Entire codebase must not use eval, exec, or subprocess; networking restricted to http_client."""
        forbidden_calls = {"eval", "exec"}
        forbidden_modules = {"subprocess", "urllib", "requests", "http.client", "socket"}

        for folder in ["core", "agent", "tools", "adapter", "ui", "bridge"]:
            files = self._get_python_files(folder)
            for file_path in files:
                # Designated transport and launcher modules
                norm_path = file_path.replace("\\", "/")
                is_http_client = norm_path.endswith("agent/http_client.py")
                # The agy provider is the one designated local-process launcher (the CLI replaces HTTP).
                is_cli_launcher = norm_path.endswith("agent/agy_cli_provider.py")

                with open(file_path, "r", encoding="utf-8") as fh:
                    content = fh.read()
                    tree = ast.parse(content, filename=file_path)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call):
                        if isinstance(node.func, ast.Name):
                            self.assertNotIn(
                                node.func.id, forbidden_calls,
                                f"Forbidden call '{node.func.id}' in {file_path}"
                            )
                    elif isinstance(node, (ast.Import, ast.ImportFrom)):
                        mod = getattr(node, "module", None) or getattr(node, "names", [None])[0].name
                        base_mod = mod.split(".")[0]
                        if is_http_client and base_mod in {"urllib", "http", "socket", "ssl"}:
                            continue
                        if is_cli_launcher and base_mod == "subprocess":
                            continue
                        self.assertNotIn(
                            base_mod, forbidden_modules,
                            f"Forbidden module '{base_mod}' in {file_path}"
                        )


class TestJsonSerializationHardening(unittest.TestCase):
    """Verify JSON serialization robustly handles edge-case values."""

    def test_tool_result_json_serialization(self):
        data = {
            "none_val": None,
            "bool_true": True,
            "bool_false": False,
            "int_val": 42,
            "negative_zero": -0.0,
            "float_val": 3.14159,
            "empty_list": [],
            "empty_dict": {},
            "nested": {
                "items": [1, 2, "str", None],
                "map": {"a": True, "b": []}
            }
        }
        res = ToolResult.ok(tool="test_tool", data=data)
        serialized = json.dumps(res.to_dict())
        loaded = json.loads(serialized)
        self.assertTrue(loaded["success"])
        self.assertEqual(loaded["data"]["none_val"], None)
        self.assertEqual(loaded["data"]["bool_true"], True)
        self.assertEqual(loaded["data"]["empty_list"], [])

    def test_tool_error_json_serialization(self):
        error_res = ToolResult.fail(
            tool="test_tool",
            error_type="OBJECT_NOT_FOUND",
            message="Item does not exist",
            details={"key_b": 2, "key_a": 1, "nested": None}
        )
        serialized = json.dumps(error_res.to_dict())
        loaded = json.loads(serialized)
        self.assertFalse(loaded["success"])
        self.assertEqual(loaded["error"]["type"], "OBJECT_NOT_FOUND")
        self.assertEqual(list(loaded["error"]["details"].keys()), ["key_a", "key_b", "nested"])


class TestHistoryMemoryPolicy(unittest.TestCase):
    """Verify history bounding behavior."""

    def test_history_cap_at_max_items(self):
        history = RuntimeHistory(max_items=5)
        for i in range(10):
            history.add(
                item_id=f"item_{i}",
                turn_id=f"turn_{i}",
                kind=HistoryKind.USER,
                title=f"Title {i}",
            )

        self.assertEqual(len(history.items), 5)
        self.assertEqual(history.items[0].item_id, "item_5")
        self.assertEqual(history.items[-1].item_id, "item_9")


class TestRuntimeConcurrencyHardening(unittest.TestCase):
    """Verify runtime protection against concurrent requests."""

    def test_concurrent_submit_is_queued(self):
        mock_provider = MagicMock()
        mock_dispatcher = MagicMock()
        mock_worker = MagicMock()
        mock_worker.is_running = True

        runtime = AgentRuntime(
            provider=mock_provider,
            dispatcher=mock_dispatcher,
            worker=mock_worker,
        )

        # First submit -> status moves to PROCESSING
        runtime.submit_prompt("first prompt")
        self.assertEqual(runtime.current_state, AgentState.PROCESSING)

        # Second submit while PROCESSING is retained in FIFO order.
        queued_id = runtime.submit_prompt("second prompt")
        self.assertEqual(queued_id, "queued_1")
        self.assertEqual(len(runtime.queued_prompts), 1)
        self.assertEqual(runtime.history.items[-1].status, "QUEUED")

        runtime.cancel_current_turn()
        started_id = runtime.pump_prompt_queue()
        self.assertEqual(started_id, "turn_2")
        self.assertEqual(runtime.current_turn_id, "turn_2")
        queued_item = runtime.history.get_by_id("queued_1")
        self.assertIsNotNone(queued_item)
        self.assertEqual(queued_item.status, "RUNNING")


class TestArchitecturalHardening(unittest.TestCase):
    """Permanent architectural regression tests for versions, layers, cycles, and tool registration."""

    def setUp(self):
        self.project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

    @staticmethod
    def _is_type_checking_guard(node: ast.expr) -> bool:
        if isinstance(node, ast.Name) and node.id == "TYPE_CHECKING":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING":
            return True
        return False

    def _iter_runtime_imports(self, tree: ast.Module):
        def walk(stmt: ast.AST):
            if isinstance(stmt, ast.If) and self._is_type_checking_guard(stmt.test):
                for s in stmt.orelse:
                    yield from walk(s)
                return
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    yield alias.name, 0, []
            elif isinstance(stmt, ast.ImportFrom):
                yield stmt.module or "", stmt.level, [a.name for a in stmt.names]
            for child in ast.iter_child_nodes(stmt):
                if isinstance(child, (ast.stmt, ast.ExceptHandler)):
                    yield from walk(child)

        for top_stmt in tree.body:
            yield from walk(top_stmt)

    def _collect_layer_modules(self, layers):
        mods = {}
        for layer in layers:
            layer_dir = os.path.join(self.project_root, layer)
            if not os.path.isdir(layer_dir):
                continue
            for root, dirs, files in os.walk(layer_dir):
                dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")
                           and not os.path.isdir(os.path.join(root, d, ".git"))]
                for f in files:
                    if not f.endswith(".py"):
                        continue
                    full_path = os.path.join(root, f)
                    rel = os.path.relpath(full_path, self.project_root).replace("\\", "/")
                    if rel.endswith("/__init__.py"):
                        mod_name = rel[:-12].replace("/", ".")
                    else:
                        mod_name = rel[:-3].replace("/", ".")
                    mods[mod_name] = full_path
        return mods

    @staticmethod
    def _resolve_import(mod_name: str, is_pkg_init: bool, target: str, level: int) -> str:
        if level == 0:
            return target
        pkg = mod_name if is_pkg_init else (mod_name.rsplit(".", 1)[0] if "." in mod_name else "")
        parts = pkg.split(".") if pkg else []
        up = level - 1
        base_parts = parts[: len(parts) - up] if up <= len(parts) else []
        return ".".join(base_parts + ([target] if target else []))

    def test_manifest_and_bl_info_versions_match(self):
        """bl_info['version'] in __init__.py must match version in blender_manifest.toml."""
        init_path = os.path.join(self.project_root, "__init__.py")
        with open(init_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=init_path)

        bl_version_tuple = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id == "bl_info":
                        bl_dict = ast.literal_eval(node.value)
                        bl_version_tuple = bl_dict.get("version")
                        break

        self.assertIsInstance(bl_version_tuple, tuple, "bl_info['version'] not found in __init__.py")
        bl_version_str = ".".join(str(x) for x in bl_version_tuple)

        manifest_path = os.path.join(self.project_root, "blender_manifest.toml")
        with open(manifest_path, "rb") as fh:
            manifest_bytes = fh.read()
        try:
            import tomllib
            manifest_version = tomllib.loads(manifest_bytes.decode("utf-8")).get("version")
        except ImportError:
            import re
            m = re.search(r'^version\s*=\s*"([^"]+)"', manifest_bytes.decode("utf-8"), re.MULTILINE)
            manifest_version = m.group(1) if m else None

        self.assertEqual(bl_version_str, manifest_version)

    def test_layer_dependency_direction(self):
        """Enforce acyclic downward layer dependency rules (ignoring TYPE_CHECKING)."""
        forbidden = {
            "core": {"agent", "adapter", "tools", "ui", "bridge"},
            "adapter": {"agent", "ui", "bridge"},
            "tools": {"ui", "bridge"},
            "agent": {"ui", "bridge"},
        }
        allowlist = {"tools/serve_mcp_headless.py"}
        mods = self._collect_layer_modules(("core", "adapter", "tools", "agent"))

        violations = []
        for mod_name, full_path in sorted(mods.items()):
            rel = os.path.relpath(full_path, self.project_root).replace("\\", "/")
            if rel in allowlist:
                continue
            layer = rel.split("/")[0]
            with open(full_path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=full_path)
            is_init = rel.endswith("/__init__.py")
            for target, level, _names in self._iter_runtime_imports(tree):
                resolved = self._resolve_import(mod_name, is_init, target, level)
                top_pkg = resolved.split(".")[0] if resolved else ""
                if top_pkg in forbidden[layer]:
                    violations.append(f"{rel} imports {resolved}")

        self.assertEqual(violations, [], f"Layer dependency violations: {violations}")

    def test_zero_circular_imports(self):
        """Tarjan SCC over runtime imports across all layers must find zero cycles."""
        mods = self._collect_layer_modules(("core", "adapter", "tools", "agent", "ui", "bridge"))
        edges = {m: set() for m in mods}

        for mod_name, full_path in sorted(mods.items()):
            with open(full_path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=full_path)
            is_init = full_path.replace("\\", "/").endswith("/__init__.py")
            for target, level, names in self._iter_runtime_imports(tree):
                resolved = self._resolve_import(mod_name, is_init, target, level)
                if resolved in mods and resolved != mod_name:
                    edges[mod_name].add(resolved)
                for n in names:
                    cand = f"{resolved}.{n}" if resolved else n
                    if cand in mods and cand != mod_name:
                        edges[mod_name].add(cand)

        idx = 0
        indices = {}
        lowlink = {}
        stack = []
        on_stack = set()
        sccs = []

        def strongconnect(v: str):
            nonlocal idx
            indices[v] = lowlink[v] = idx
            idx += 1
            stack.append(v)
            on_stack.add(v)
            for w in sorted(edges[v]):
                if w not in indices:
                    strongconnect(w)
                    lowlink[v] = min(lowlink[v], lowlink[w])
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])
            if lowlink[v] == indices[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    sccs.append(comp)

        for v in sorted(mods):
            if v not in indices:
                strongconnect(v)

        self.assertEqual(sccs, [], f"Circular import SCCs detected: {sccs}")

    def test_mutation_tools_registered_in_memory_and_exposure_policy(self):
        """Every BaseTool in tools/mutations/ must be registered in __init__.py, exposure_policy, and (if mutating) MUTATION_TOOLS."""
        import importlib
        import inspect
        import pkgutil
        import tools.mutations
        from tools.base import BaseTool
        from bridge.exposure_policy import category_of
        from agent.memory import MUTATION_TOOLS

        init_path = os.path.join(self.project_root, "__init__.py")
        with open(init_path, "r", encoding="utf-8") as fh:
            init_tree = ast.parse(fh.read(), filename=init_path)

        registered_classes = set()
        for node in ast.walk(init_tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "register"
                and len(node.args) == 1
                and isinstance(node.args[0], ast.Call)
                and isinstance(node.args[0].func, ast.Name)
            ):
                registered_classes.add(node.args[0].func.id)

        discovered = []
        for _, modname, _ in pkgutil.iter_modules(tools.mutations.__path__):
            mod = importlib.import_module(f"tools.mutations.{modname}")
            for cname, obj in inspect.getmembers(mod, inspect.isclass):
                if issubclass(obj, BaseTool) and obj is not BaseTool:
                    discovered.append((cname, obj()))

        self.assertGreater(len(discovered), 0)
        for cname, inst in discovered:
            self.assertIn(cname, registered_classes, f"{cname} not registered in __init__.py")
            self.assertTrue(
                bool(category_of(inst.name)),
                f"{inst.name} missing from bridge/exposure_policy.py",
            )
            if inst.risk_level != RiskLevel.READ_ONLY:
                self.assertIn(
                    inst.name,
                    MUTATION_TOOLS,
                    f"Mutating tool {inst.name} missing from agent/memory.py MUTATION_TOOLS",
                )


if __name__ == "__main__":
    unittest.main()
