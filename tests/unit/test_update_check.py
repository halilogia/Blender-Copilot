"""Unit tests for check-only auto-update (v1.1 B). Pure Python."""

import importlib.util
import os
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

from core.update_check import (
    UpdateStatus,
    check_for_updates,
    check_for_updates_async,
    is_newer,
    parse_version,
    update_message,
    version_string,
)


class TestUpdateCheck(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("release 2.0.10"), (2, 0, 10))
        with self.assertRaises(ValueError):
            parse_version("no-version")

    def test_is_newer(self):
        self.assertTrue(is_newer("1.0.0", "1.1.0"))
        self.assertFalse(is_newer("1.1.0", "1.1.0"))
        self.assertFalse(is_newer("2.0.0", "1.9.9"))

    def test_available(self):
        st = check_for_updates("1.0.0", fetcher=lambda url: {"tag_name": "v1.1.0", "body": "notes"})
        self.assertTrue(st.update_available)
        self.assertEqual(st.latest, "1.1.0")

    def test_up_to_date(self):
        st = check_for_updates("1.1.0", fetcher=lambda url: {"tag_name": "v1.1.0"})
        self.assertFalse(st.update_available)

    def test_error_folds(self):
        def boom(url):
            raise OSError("offline")
        st = check_for_updates("1.0.0", fetcher=boom)
        self.assertFalse(st.update_available)
        self.assertIsNotNone(st.error)

    def test_malformed_tag(self):
        st = check_for_updates("1.0.0", fetcher=lambda url: {"tag_name": "??? "})
        self.assertFalse(st.update_available)
        self.assertIsNotNone(st.error)

    def test_default_repo_url_points_to_blender_copilot(self):
        seen = {}

        def capture(url):
            seen["url"] = url
            return {"tag_name": "v1.0.0"}

        check_for_updates("1.0.0", fetcher=capture)
        self.assertEqual(
            seen.get("url"),
            "https://api.github.com/repos/halilogia/Blender-Copilot/releases/latest",
        )

    def test_http_client_uses_default_repo_endpoint(self):
        class _FakeClient:
            def __init__(self):
                self.endpoint = None

            def get_json(self, endpoint, headers=None, timeout=None):
                self.endpoint = endpoint
                return {"tag_name": "v1.0.0"}

        client = _FakeClient()
        check_for_updates("1.0.0", http_client=client)
        self.assertEqual(client.endpoint, "/repos/halilogia/Blender-Copilot/releases/latest")

    def test_version_string_reads_tuple_and_rejects_missing(self):
        self.assertEqual(version_string({"version": (1, 18, 1)}), "1.18.1")
        self.assertEqual(version_string({"version": [2, 0, 3]}), "2.0.3")
        self.assertEqual(version_string({"version": "1.18.1"}), "1.18.1")
        for bad in ({}, {"version": None}, {"version": (1,)}, {"version": "n/a"}):
            with self.assertRaises(ValueError):
                version_string(bad)

    def test_update_message_variants(self):
        self.assertIn("Update available: 1.2.0 (current 1.0.0)", update_message(
            UpdateStatus(current="1.0.0", latest="1.2.0", update_available=True)))
        self.assertEqual(update_message(
            UpdateStatus(current="1.2.0", latest="1.2.0", update_available=False)),
            "Up to date (1.2.0).")
        self.assertIn("Update check failed: boom", update_message(
            UpdateStatus(current="1.0.0", latest=None, update_available=False, error="boom")))

    def test_async_check_does_not_block_and_reports_message(self):
        release = threading.Event()

        class SlowClient:
            def get_json(self, endpoint, headers=None, timeout=None):
                release.wait(2.0)
                return {"tag_name": "v1.18.2", "body": "notes"}

        results = []
        done = threading.Event()

        def on_result(status, message):
            results.append((status, message))
            done.set()

        started = time.perf_counter()
        thread = check_for_updates_async(
            "1.18.1",
            http_client=SlowClient(),
            on_result=on_result,
        )
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.5, "update check must return without waiting for HTTP")
        self.assertTrue(thread.is_alive(), "slow HTTP request should still be running")

        release.set()
        self.assertTrue(done.wait(2.0))
        thread.join(2.0)
        self.assertEqual(results[0][0].latest, "1.18.2")
        self.assertEqual(results[0][1], "Update available: 1.18.2 (current 1.18.1).")


class TestCheckUpdatesOperator(unittest.TestCase):
    """Exercise the operator with a stand-in bpy package and fake HTTP client."""

    def _load_operators(self, bl_info):
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        pkg_name = "_update_check_test_pkg"

        class FakeOperator:
            def __init__(self):
                self.reports = []

            def report(self, level, text):
                self.reports.append((level, text))

        fake_bpy = types.ModuleType("bpy")
        fake_props = types.ModuleType("bpy.props")
        fake_types = types.ModuleType("bpy.types")
        fake_props.StringProperty = lambda *args, **kwargs: ""
        fake_types.Operator = FakeOperator
        fake_bpy.props = fake_props
        fake_bpy.types = fake_types
        fake_bpy.app = types.SimpleNamespace(online_access=True)
        fake_bpy.utils = types.SimpleNamespace(
            register_class=lambda cls: None,
            unregister_class=lambda cls: None,
        )

        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [repo_root]
        pkg.bl_info = bl_info
        pkg.get_runtime = lambda: None
        ui_pkg = types.ModuleType(pkg_name + ".ui")
        ui_pkg.__path__ = [os.path.join(repo_root, "ui")]

        saved = {}
        injected = {
            "bpy": fake_bpy,
            "bpy.props": fake_props,
            "bpy.types": fake_types,
            pkg_name: pkg,
            pkg_name + ".ui": ui_pkg,
        }
        for name, module in injected.items():
            saved[name] = sys.modules.get(name)
            sys.modules[name] = module
        full_name = pkg_name + ".ui.operators"
        saved[full_name] = sys.modules.get(full_name)
        spec = importlib.util.spec_from_file_location(
            full_name,
            os.path.join(repo_root, "ui", "operators.py"),
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[full_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            for name, previous in saved.items():
                if previous is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = previous
            raise
        return module, saved

    def _restore(self, saved):
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous

    def test_execute_uses_bl_info_version_and_returns_before_http_finishes(self):
        module, saved = self._load_operators({"version": (1, 18, 1)})
        release = threading.Event()
        created = []

        class FakeHttpClient:
            def __init__(self, base_url=None, timeout=None):
                self.base_url = base_url
                self.timeout = timeout
                created.append(self)

            def get_json(self, endpoint, headers=None, timeout=None):
                release.wait(2.0)
                return {"tag_name": "v1.18.2"}

        try:
            module._update_check_thread = None
            module._update_check_pending_message = ""
            module._last_update_message = ""
            op = module.AISIDEBAR_OT_check_updates()
            with patch("agent.http_client.HttpClient", FakeHttpClient):
                started = time.perf_counter()
                result = op.execute(None)
                elapsed = time.perf_counter() - started
            self.assertEqual(result, {"FINISHED"})
            self.assertLess(elapsed, 0.5)
            self.assertEqual(created[0].base_url, "https://api.github.com")
            self.assertIn("1.18.1", module.get_last_update_message())
            self.assertNotIn("1.0.0", module.get_last_update_message())

            release.set()
            module._update_check_thread.join(2.0)
            self.assertEqual(
                module.get_last_update_message(),
                "Update available: 1.18.2 (current 1.18.1).",
            )
            self.assertEqual(
                module.consume_update_check_message(),
                "Update available: 1.18.2 (current 1.18.1).",
            )
            self.assertEqual(module.consume_update_check_message(), "")
        finally:
            release.set()
            self._restore(saved)

    def test_execute_reports_missing_version_without_falling_back(self):
        module, saved = self._load_operators({})
        try:
            op = module.AISIDEBAR_OT_check_updates()
            with patch("agent.http_client.HttpClient") as client_cls:
                result = op.execute(None)
            self.assertEqual(result, {"CANCELLED"})
            client_cls.assert_not_called()
            self.assertIn("Update check failed", module.get_last_update_message())
            self.assertNotIn("1.0.0", module.get_last_update_message())
        finally:
            self._restore(saved)


class TestUpdateMenuToast(unittest.TestCase):
    """Clicking the HUD update menu shows a checking toast, then the worker's result."""

    def _load_stack(self, bl_info):
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        pkg_name = "_update_menu_test_pkg"

        class FakeOperator:
            def __init__(self):
                self.reports = []

            def report(self, level, text):
                self.reports.append((level, text))

        fake_bpy = types.ModuleType("bpy")
        fake_props = types.ModuleType("bpy.props")
        fake_types = types.ModuleType("bpy.types")
        fake_props.StringProperty = lambda *args, **kwargs: ""
        fake_types.Operator = FakeOperator
        fake_bpy.props = fake_props
        fake_bpy.types = fake_types
        fake_bpy.app = types.SimpleNamespace(online_access=True)
        fake_bpy.utils = types.SimpleNamespace(
            register_class=lambda cls: None,
            unregister_class=lambda cls: None,
        )
        fake_bpy.ops = types.SimpleNamespace(ai_sidebar=types.SimpleNamespace())

        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [repo_root]
        pkg.bl_info = bl_info
        pkg.get_runtime = lambda: None
        ui_pkg = types.ModuleType(pkg_name + ".ui")
        ui_pkg.__path__ = [os.path.join(repo_root, "ui")]
        gpu_pkg = types.ModuleType(pkg_name + ".ui.gpu_overlay")
        gpu_pkg.__path__ = [os.path.join(repo_root, "ui", "gpu_overlay")]
        renderer_stub = types.ModuleType(pkg_name + ".ui.gpu_overlay.renderer")
        renderer_stub.draw_overlay_hud = lambda *args, **kwargs: None

        injected = {
            "bpy": fake_bpy,
            "bpy.props": fake_props,
            "bpy.types": fake_types,
            pkg_name: pkg,
            pkg_name + ".ui": ui_pkg,
            pkg_name + ".ui.gpu_overlay": gpu_pkg,
            pkg_name + ".ui.gpu_overlay.renderer": renderer_stub,
        }
        saved = {}
        for name, module in injected.items():
            saved[name] = sys.modules.get(name)
            sys.modules[name] = module
        for name in (
            pkg_name + ".ui.operators",
            pkg_name + ".ui.text_formatting",
            pkg_name + ".ui.gpu_overlay.state",
            pkg_name + ".ui.gpu_overlay.menu",
            pkg_name + ".ui.gpu_overlay.input_router",
            pkg_name + ".ui.gpu_overlay.modal",
        ):
            saved[name] = sys.modules.get(name)

        def load(full_name, path):
            spec = importlib.util.spec_from_file_location(full_name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[full_name] = module
            spec.loader.exec_module(module)
            return module

        try:
            operators_mod = load(
                pkg_name + ".ui.operators", os.path.join(repo_root, "ui", "operators.py")
            )
            ui_pkg.operators = operators_mod
            load(
                pkg_name + ".ui.text_formatting",
                os.path.join(repo_root, "ui", "text_formatting.py"),
            )
            state_mod = load(
                pkg_name + ".ui.gpu_overlay.state",
                os.path.join(repo_root, "ui", "gpu_overlay", "state.py"),
            )
            load(
                pkg_name + ".ui.gpu_overlay.menu",
                os.path.join(repo_root, "ui", "gpu_overlay", "menu.py"),
            )
            router_mod = load(
                pkg_name + ".ui.gpu_overlay.input_router",
                os.path.join(repo_root, "ui", "gpu_overlay", "input_router.py"),
            )
            modal_mod = load(
                pkg_name + ".ui.gpu_overlay.modal",
                os.path.join(repo_root, "ui", "gpu_overlay", "modal.py"),
            )
        except Exception:
            self._restore(saved)
            raise

        fake_bpy.ops.ai_sidebar.check_updates = (
            lambda: operators_mod.AISIDEBAR_OT_check_updates().execute(None)
        )
        return {
            "operators": operators_mod,
            "state": state_mod,
            "input_router": router_mod,
            "modal": modal_mod,
            "saved": saved,
        }

    def _restore(self, saved):
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous

    def test_menu_updates_shows_checking_toast_then_worker_result(self):
        stack = self._load_stack({"version": (1, 18, 1)})
        module = stack["operators"]
        router = stack["input_router"]
        overlay_state = stack["state"].overlay_state
        modal_mod = stack["modal"]
        release = threading.Event()

        class FakeHttpClient:
            def __init__(self, base_url=None, timeout=None):
                self.base_url = base_url
                self.timeout = timeout

            def get_json(self, endpoint, headers=None, timeout=None):
                release.wait(2.0)
                return {"tag_name": "v1.18.2"}

        try:
            module._update_check_thread = None
            module._update_check_pending_message = ""
            module._last_update_message = "Old update result"
            overlay_state.is_open = True
            overlay_state.toast = ""
            overlay_state.toast_until = 0.0
            with patch("agent.http_client.HttpClient", FakeHttpClient):
                router.dispatch_action(None, "menu:updates")
                self.assertEqual(overlay_state.active_toast(), "Checking for updates...")
                self.assertTrue(module._update_check_thread.is_alive())

            release.set()
            module._update_check_thread.join(2.0)

            modal_mod._router_sync_extras = lambda context: False
            hud = modal_mod.AISIDEBAR_OT_viewport_hud()
            hud.modal(
                types.SimpleNamespace(area=None, screen=None),
                types.SimpleNamespace(type="TIMER"),
            )
            self.assertEqual(
                overlay_state.active_toast(),
                "Update available: 1.18.2 (current 1.18.1).",
            )
        finally:
            release.set()
            thread = getattr(module, "_update_check_thread", None)
            if thread is not None:
                thread.join(2.0)
            self._restore(stack["saved"])


if __name__ == "__main__":
    unittest.main()
