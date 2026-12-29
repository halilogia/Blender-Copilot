"""Unit tests for the MCP bridge: protocol, tool host gating, main-thread executor and the loopback HTTP server.

Pure Python. Zero Blender (bpy) dependencies.
"""

import base64
import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request

from bridge import protocol
from bridge.exposure_policy import ExposurePolicy
from bridge.http_server import BridgeServer
from bridge.main_thread import MainThreadExecutor, StillRunningError
from bridge.tool_host import RegistryToolHost
from core.types import RiskLevel, ToolResult
from tools.base import BaseTool
from tools.registry import ToolRegistry


class _ReadTool(BaseTool):
    name = "zeta_read"
    description = "read"
    input_schema = {"type": "object", "properties": {}}
    risk_level = RiskLevel.READ_ONLY

    def execute(self, adapter, **kwargs):
        return ToolResult.ok(self.name, {"echo": "ansi \x1b[31mred\x1b[0m\x07 ok"})


class _MakeTool(BaseTool):
    name = "alpha_make"
    description = "make"
    input_schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"], "additionalProperties": False}
    risk_level = RiskLevel.LOW

    def execute(self, adapter, **kwargs):
        return ToolResult.ok(self.name, {"n": kwargs["n"]})


class _DeleteTool(BaseTool):
    name = "mid_delete"
    description = "delete"
    input_schema = {"type": "object", "properties": {}}
    risk_level = RiskLevel.MEDIUM

    def execute(self, adapter, **kwargs):
        return ToolResult.ok(self.name, {"deleted": True})


class _ShotTool(BaseTool):
    name = "shot"
    description = "shot"
    input_schema = {"type": "object", "properties": {}}
    risk_level = RiskLevel.READ_ONLY

    def execute(self, adapter, **kwargs):
        return ToolResult.ok(self.name, {"image_id": "vp_1", "width": 4})


def _open(registry):
    """Made-up test tools are not in the production exposure list: let this host show all of them."""
    return ExposurePolicy.allow_all_except(tool.name for tool in registry.list())


class _Adapter:
    def get_image_bytes(self, image_id):
        return b"\x89PNGfake" if image_id == "vp_1" else None


def _host(allow_gated=False):
    registry = ToolRegistry()
    for tool in (_ReadTool(), _MakeTool(), _DeleteTool(), _ShotTool()):
        registry.register(tool)
    return RegistryToolHost(registry, _Adapter(), exposure=_open(registry), submit=lambda fn, timeout=60.0: fn(), allow_gated=lambda: allow_gated)


def _rpc(method, params=None, msg_id=1):
    msg = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        msg["id"] = msg_id
    if params is not None:
        msg["params"] = params
    return msg


class TestProtocol(unittest.TestCase):
    def setUp(self):
        self.mcp = protocol.McpProtocol(_host(), server_version="1.2.3", instructions="hello")

    def test_discover_lists_versions_and_identity(self):
        res = self.mcp.handle(_rpc("server/discover"))["result"]
        self.assertEqual(res["supportedVersions"][0], "2026-07-28")
        self.assertEqual(res["resultType"], "complete")
        self.assertEqual(res["serverInfo"], {"name": "blender-copilot", "version": "1.2.3"})
        self.assertEqual(res["instructions"], "hello")

    def test_initialize_negotiates_supported_or_falls_back(self):
        ok = self.mcp.handle(_rpc("initialize", {"protocolVersion": "2025-11-25"}))["result"]
        self.assertEqual(ok["protocolVersion"], "2025-11-25")
        fallback = self.mcp.handle(_rpc("initialize", {"protocolVersion": "2099-01-01"}))["result"]
        self.assertEqual(fallback["protocolVersion"], protocol.DEFAULT_PROTOCOL_VERSION)

    def test_notification_has_no_reply_and_bad_requests_error(self):
        self.assertIsNone(self.mcp.handle(_rpc("notifications/initialized", msg_id=None)))
        self.assertEqual(self.mcp.handle([_rpc("ping")])["error"]["code"], protocol.ERR_INVALID_REQUEST)
        self.assertEqual(self.mcp.handle({"id": 1, "method": "ping"})["error"]["code"], protocol.ERR_INVALID_REQUEST)
        self.assertEqual(self.mcp.handle(_rpc("resources/list"))["error"]["code"], protocol.ERR_METHOD_NOT_FOUND)

    def test_unsupported_meta_version_is_rejected_with_supported_list(self):
        reply = self.mcp.handle(_rpc("tools/list", {"_meta": {protocol.META_VERSION: "2099-01-01"}}))
        self.assertEqual(reply["error"]["code"], protocol.ERR_UNSUPPORTED_VERSION)
        self.assertIn("2026-07-28", reply["error"]["data"]["supported"])

    def test_tools_list_is_sorted_annotated_and_cacheable(self):
        res = self.mcp.handle(_rpc("tools/list", {"_meta": {protocol.META_VERSION: "2026-07-28"}}))["result"]
        names = [t["name"] for t in res["tools"]]
        self.assertEqual(names, sorted(names))
        self.assertGreater(res["ttlMs"], 0)
        self.assertEqual(res["cacheScope"], "private")
        by_name = {t["name"]: t for t in res["tools"]}
        self.assertTrue(by_name["zeta_read"]["annotations"]["readOnlyHint"])
        self.assertFalse(by_name["alpha_make"]["annotations"]["readOnlyHint"])
        self.assertFalse(by_name["alpha_make"]["annotations"]["destructiveHint"])
        self.assertTrue(by_name["mid_delete"]["annotations"]["destructiveHint"])

    def test_tools_call_success_scrubs_text_and_carries_structured_content(self):
        res = self.mcp.handle(_rpc("tools/call", {"name": "zeta_read", "arguments": {}}))["result"]
        self.assertFalse(res["isError"])
        self.assertEqual(res["structuredContent"]["data"]["echo"], "ansi red ok")
        self.assertNotIn("\x1b", res["content"][0]["text"])
        self.assertEqual(res["resultType"], "complete")

    def test_tools_call_unknown_tool_and_schema_errors(self):
        self.assertEqual(self.mcp.handle(_rpc("tools/call", {"name": "nope"}))["error"]["code"], protocol.ERR_INVALID_PARAMS)
        missing = self.mcp.handle(_rpc("tools/call", {"name": "alpha_make", "arguments": {}}))["result"]
        self.assertTrue(missing["isError"])
        self.assertEqual(missing["structuredContent"]["error"]["type"], "INVALID_ARGUMENT")

    def test_screenshot_becomes_an_image_block(self):
        res = self.mcp.handle(_rpc("tools/call", {"name": "shot", "arguments": {}}))["result"]
        kinds = [c["type"] for c in res["content"]]
        self.assertEqual(kinds, ["text", "image"])
        self.assertEqual(base64.b64decode(res["content"][1]["data"]), b"\x89PNGfake")
        self.assertNotIn("image_base64", res["structuredContent"]["data"])

    def test_header_validation(self):
        call = _rpc("tools/call", {"name": "alpha_make"})
        self.assertIsNone(protocol.validate_headers(call, {"mcp-method": "tools/call", "mcp-name": "alpha_make", "mcp-protocol-version": "2026-07-28"}))
        self.assertEqual(protocol.validate_headers(_rpc("tools/list"), {"mcp-method": "tools/call"})["error"]["code"], protocol.ERR_HEADER_MISMATCH)
        self.assertEqual(protocol.validate_headers(call, {"mcp-name": "other"})["error"]["code"], protocol.ERR_HEADER_MISMATCH)
        self.assertEqual(protocol.validate_headers(call, {"mcp-protocol-version": "1999-01-01"})["error"]["code"], protocol.ERR_UNSUPPORTED_VERSION)
        self.assertIsNone(protocol.validate_headers(call, {}))


class TestGating(unittest.TestCase):
    def test_gated_tool_is_refused_unless_allowed(self):
        refused = _host(False).call_tool("mid_delete", {})
        self.assertFalse(refused["success"])
        self.assertEqual(refused["error"]["type"], "APPROVAL_REQUIRED")
        self.assertTrue(_host(True).call_tool("mid_delete", {})["success"])

    def test_excluded_tool_is_hidden(self):
        registry = ToolRegistry()
        registry.register(_ReadTool())
        host = RegistryToolHost(registry, _Adapter(), exposure=_open(registry), submit=lambda fn, timeout=60.0: fn(), exclude={"zeta_read"})
        self.assertFalse(host.has_tool("zeta_read"))
        self.assertEqual(host.list_tools(), [])

    def test_timeout_and_bridge_errors_are_reported_not_raised(self):
        registry = ToolRegistry()
        registry.register(_ReadTool())

        def slow(fn, timeout=60.0):
            raise TimeoutError("late")

        res = RegistryToolHost(registry, _Adapter(), exposure=_open(registry), submit=slow).call_tool("zeta_read", {})
        self.assertEqual(res["error"]["type"], "TIMEOUT")

        def already_running(fn, timeout=60.0):
            raise StillRunningError("started")

        res = RegistryToolHost(registry, _Adapter(), exposure=_open(registry), submit=already_running).call_tool("zeta_read", {})
        self.assertEqual(res["error"]["type"], "STILL_RUNNING")
        self.assertIn("task_report", res["error"]["message"])
        self.assertIn("do not retry", res["error"]["message"])

        def boom(fn, timeout=60.0):
            raise RuntimeError("x")

        res = RegistryToolHost(registry, _Adapter(), exposure=_open(registry), submit=boom).call_tool("zeta_read", {})
        self.assertEqual(res["error"]["type"], "BRIDGE_ERROR")

    def test_render_timeout_message_uses_the_long_render_window(self):
        class _RenderTool(_ReadTool):
            name = "render_image"

        registry = ToolRegistry()
        registry.register(_RenderTool())
        seen = {}

        def slow(fn, timeout=60.0):
            seen["timeout"] = timeout
            raise TimeoutError("late")

        res = RegistryToolHost(registry, _Adapter(), exposure=_open(registry), submit=slow).call_tool("render_image", {})
        self.assertEqual(res["error"]["type"], "TIMEOUT")
        self.assertEqual(seen["timeout"], 600.0)
        self.assertIn("600 s", res["error"]["message"])
        self.assertNotIn("60 s", res["error"]["message"])


class TestMainThreadExecutor(unittest.TestCase):
    def test_worker_thread_call_runs_on_the_pumping_thread(self):
        executor = MainThreadExecutor()
        seen = {}

        def worker():
            seen["value"] = executor.submit(lambda: threading.current_thread().name, timeout=5)

        t = threading.Thread(target=worker)
        t.start()
        deadline = time.time() + 5
        while t.is_alive() and time.time() < deadline:
            executor.pump()
            time.sleep(0.005)
        t.join()
        self.assertEqual(seen["value"], threading.current_thread().name)

    def test_exceptions_propagate_and_timeouts_abandon_the_call(self):
        executor = MainThreadExecutor()
        errors = []

        def worker():
            try:
                executor.submit(lambda: 1 / 0, timeout=5)
            except ZeroDivisionError as exc:
                errors.append(exc)

        t = threading.Thread(target=worker)
        t.start()
        while t.is_alive():
            executor.pump()
            time.sleep(0.005)
        t.join()
        self.assertEqual(len(errors), 1)

        ran = []
        late = threading.Thread(target=lambda: self.assertRaises(TimeoutError, executor.submit, lambda: ran.append(1), 0.05))
        late.start()
        late.join()
        executor.pump()
        self.assertEqual(ran, [])

    def test_main_thread_submit_runs_inline(self):
        self.assertEqual(MainThreadExecutor().submit(lambda: 7), 7)

    def test_timeout_before_start_abandons_the_queued_call(self):
        executor = MainThreadExecutor()
        ran = []
        outcome = {}

        def worker():
            try:
                executor.submit(lambda: ran.append(1), timeout=0.05)
            except Exception as exc:
                outcome["exc"] = exc

        t = threading.Thread(target=worker)
        t.start()
        t.join()
        self.assertIsInstance(outcome["exc"], TimeoutError)
        self.assertNotIsInstance(outcome["exc"], StillRunningError)
        executor.pump()
        self.assertEqual(ran, [])

    def test_timeout_after_start_raises_still_running_and_work_finishes(self):
        executor = MainThreadExecutor()
        started = threading.Event()
        release = threading.Event()
        completed = threading.Event()
        outcome = {}

        def work():
            started.set()
            release.wait(2)
            completed.set()
            return "done"

        def worker():
            try:
                outcome["value"] = executor.submit(work, timeout=0.05)
            except Exception as exc:
                outcome["exc"] = exc

        t = threading.Thread(target=worker)
        t.start()
        pump_thread = threading.Thread(target=executor.pump)
        pump_thread.start()
        self.assertTrue(started.wait(2))
        t.join(2)
        self.assertIsInstance(outcome.get("exc"), StillRunningError)
        release.set()
        pump_thread.join(2)
        t.join(2)
        self.assertTrue(completed.is_set())
        self.assertNotIn("value", outcome)


class TestHttpServer(unittest.TestCase):
    TOKEN = "secret-token-123"

    def setUp(self):
        self.executor = MainThreadExecutor()
        registry = ToolRegistry()
        registry.register(_MakeTool())
        host = RegistryToolHost(registry, _Adapter(), exposure=_open(registry), submit=self.executor.submit)
        self.server = BridgeServer(protocol.McpProtocol(host, "9.9.9"), self.TOKEN, 0)
        self.port = self.server.start()
        self._stop = threading.Event()
        self._pump = threading.Thread(target=self._loop, daemon=True)
        self._pump.start()

    def tearDown(self):
        self._stop.set()
        self._pump.join(2)
        self.server.stop()

    def _loop(self):
        # The test thread is the "main thread" of this executor; pump from a helper that impersonates it.
        while not self._stop.is_set():
            self.executor.pump()
            time.sleep(0.005)

    def _raw_post(self, raw_request, timeout=5.0):
        with socket.create_connection(("127.0.0.1", self.port), timeout=timeout) as sock:
            sock.sendall(raw_request)
            response = b""
            try:
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    response += chunk
            except socket.timeout:
                pass
            return response

    def _raw_post_bytes(self, host_header, body=None, extra_headers=""):
        body = json.dumps(_rpc("ping")).encode("utf-8") if body is None else body
        head = (
            f"POST /mcp HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"Authorization: Bearer {self.TOKEN}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"{extra_headers}"
            f"Connection: close\r\n\r\n"
        ).encode("utf-8")
        return head + body

    def _post(self, body, headers=None, path="/mcp", method="POST"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data if method == "POST" else None, method=method)
        req.add_header("Content-Type", "application/json")
        for k, v in (headers if headers is not None else {"Authorization": f"Bearer {self.TOKEN}"}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as err:
            raw = err.read()
            return err.code, (json.loads(raw) if raw else None)

    def test_auth_origin_method_and_path(self):
        self.assertEqual(self._post(_rpc("ping"), headers={})[0], 401)
        self.assertEqual(self._post(_rpc("ping"), headers={"Authorization": "Bearer wrong"})[0], 401)
        self.assertEqual(self._post(_rpc("ping"), headers={"Authorization": f"Bearer {self.TOKEN}", "Origin": "http://evil"})[0], 403)
        self.assertEqual(self._post(_rpc("ping"), path="/other")[0], 404)
        self.assertEqual(self._post(b"", method="GET")[0], 405)
        self.assertEqual(self._post(b"{not json")[0], 400)

    def test_happy_path_notification_and_header_mismatch(self):
        status, body = self._post(_rpc("server/discover"))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["serverInfo"]["version"], "9.9.9")
        self.assertEqual(self._post(_rpc("notifications/initialized", msg_id=None))[0], 202)
        mismatch = {"Authorization": f"Bearer {self.TOKEN}", "Mcp-Method": "tools/call"}
        status, body = self._post(_rpc("tools/list"), headers=mismatch)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], protocol.ERR_HEADER_MISMATCH)

    def test_tool_call_runs_through_the_main_thread_executor(self):
        status, body = self._post(_rpc("tools/call", {"name": "alpha_make", "arguments": {"n": 5}}))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["structuredContent"]["data"]["n"], 5)

    def test_start_requires_a_token(self):
        with self.assertRaises(ValueError):
            BridgeServer(protocol.McpProtocol(_host()), "", 0)

    def test_empty_origin_rejected_and_handler_has_timeout(self):
        self.assertEqual(self._post(_rpc("ping"), headers={"Authorization": f"Bearer {self.TOKEN}", "Origin": ""})[0], 403)

    def test_non_loopback_host_is_rejected(self):
        for host in ("0.0.0.0", "192.168.1.10", "example.com", ""):
            with self.assertRaises(ValueError):
                BridgeServer(protocol.McpProtocol(_host()), self.TOKEN, 0, host=host)

    def test_invalid_host_header_is_rejected(self):
        invalid_hosts = [
            "evil.example",
            f"127.0.0.1:{self.port + 1}",
            f"localhost:{self.port + 1}",
            "",
        ]
        for host in invalid_hosts:
            response = self._raw_post(self._raw_post_bytes(host))
            self.assertTrue(
                response.startswith(b"HTTP/1.1 403"),
                f"Host {host!r} should be rejected, got {response[:80]!r}",
            )

        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}"):
            response = self._raw_post(self._raw_post_bytes(host))
            self.assertTrue(
                response.startswith(b"HTTP/1.1 200"),
                f"Loopback Host {host!r} should be accepted, got {response[:80]!r}",
            )

    def test_slow_body_times_out_with_408_or_clean_close(self):
        slow_server = BridgeServer(protocol.McpProtocol(_host()), self.TOKEN, 0, timeout=0.2)
        port = slow_server.start()
        try:
            body = json.dumps(_rpc("ping")).encode("utf-8")
            head = (
                f"POST /mcp HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Authorization: Bearer {self.TOKEN}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("utf-8")
            started = time.perf_counter()
            with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
                sock.sendall(head + body[:2])
                response = sock.recv(4096)
            elapsed = time.perf_counter() - started
            self.assertLess(elapsed, 2.0)
            self.assertTrue(
                response == b"" or response.startswith(b"HTTP/1.1 408"),
                f"Expected a 408 or clean close after timeout, got {response[:80]!r}",
            )
        finally:
            slow_server.stop()

    def test_risk_of_fails_closed_to_high_on_classifier_error(self):
        from core.types import RiskLevel
        from bridge.tool_host import _risk_of

        class _BrokenRiskTool:
            name = "broken_tool"
            risk_level = RiskLevel.READ_ONLY

            def get_risk_level(self, _args):
                raise RuntimeError("boom")

        self.assertEqual(_risk_of(_BrokenRiskTool(), {}), RiskLevel.HIGH)

    def test_claude_command_shape(self):
        cmd = self.server.claude_add_command()
        self.assertIn("claude mcp add --transport http blender", cmd)
        self.assertIn(f":{self.port}/mcp", cmd)
        self.assertIn(self.TOKEN, cmd)


class TestBridgeController(unittest.TestCase):
    def _make_controller(self, enabled=False):
        import tempfile
        from pathlib import Path
        from bridge import control

        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        settings_path = Path(tmpdir.name) / "bridge.json"
        if enabled:
            settings_path.write_text(json.dumps({"enabled": True, "port": 0, "token": "tok"}), encoding="utf-8")
        ctrl = control.BridgeController(ToolRegistry(), _Adapter(), settings_path)
        return control, ctrl

    def test_pump_step_returns_none_when_stopped(self):
        _control, ctrl = self._make_controller()
        self.assertIsNone(ctrl._pump_step(now=100.0))

    def test_pump_step_adaptive_intervals(self):
        control, ctrl = self._make_controller()
        ctrl.is_running = lambda: True  # type: ignore[method-assign]

        state = {"ran": 1, "pending": 0}
        ctrl.executor.pump = lambda: state["ran"]  # type: ignore[method-assign]
        ctrl.executor.pending = lambda: state["pending"]  # type: ignore[method-assign]

        self.assertEqual(ctrl._pump_step(now=10.0), control.PUMP_INTERVAL_ACTIVE)
        self.assertEqual(ctrl._last_activity, 10.0)
        # Within idle delay -> stays active
        state["ran"] = 0
        self.assertEqual(ctrl._pump_step(now=10.0 + control.PUMP_IDLE_DELAY - 0.1), control.PUMP_INTERVAL_ACTIVE)
        # At idle delay -> switches to idle
        self.assertEqual(ctrl._pump_step(now=10.0 + control.PUMP_IDLE_DELAY), control.PUMP_INTERVAL_IDLE)
        # Pending work -> wakes back to active and updates _last_activity
        state["pending"] = 1
        self.assertEqual(ctrl._pump_step(now=20.0), control.PUMP_INTERVAL_ACTIVE)
        self.assertEqual(ctrl._last_activity, 20.0)
        self.assertEqual(control.PUMP_INTERVAL, control.PUMP_INTERVAL_ACTIVE)
        self.assertEqual(control.VERSION, "1.18.1")

    def test_pump_step_survives_pump_exception(self):
        control, ctrl = self._make_controller()
        ctrl.is_running = lambda: True  # type: ignore[method-assign]

        def _boom():
            raise RuntimeError("pump blew up")

        ctrl.executor.pump = _boom  # type: ignore[method-assign]
        interval = ctrl._pump_step(now=50.0)
        self.assertEqual(interval, control.PUMP_INTERVAL_IDLE)

    def test_maybe_autostart_captures_last_error_without_raising(self):
        _control, ctrl = self._make_controller(enabled=True)

        def _fail_start():
            raise OSError("port already in use")

        ctrl.start = _fail_start  # type: ignore[method-assign]
        self.assertFalse(ctrl.maybe_autostart())
        self.assertIsNotNone(ctrl.last_error)
        self.assertIn("OSError", ctrl.last_error)
        self.assertIn("port already in use", ctrl.last_error)


if __name__ == "__main__":
    unittest.main()
