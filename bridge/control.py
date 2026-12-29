"""Starts and stops the MCP bridge inside Blender (or in a headless script).

The only Blender-aware part of the bridge: it registers a ``bpy.app.timers`` callback that pumps the
main-thread executor. Headless scripts call ``run_headless`` instead (no timers run in --background).
"""

import time
from pathlib import Path
from typing import Any, Callable, Optional

from bridge import protocol
from core.logging_utils import get_logger

_logger = get_logger("bridge")
from bridge.http_server import BridgeServer
from bridge.main_thread import MainThreadExecutor
from bridge.settings import BridgeSettings, ensure_token, load_settings, save_settings
from bridge.tool_host import INSTRUCTIONS, RegistryToolHost

PUMP_INTERVAL_ACTIVE = 0.02
PUMP_INTERVAL_IDLE = 0.20
PUMP_IDLE_DELAY = 5.0
PUMP_INTERVAL = PUMP_INTERVAL_ACTIVE
VERSION = "1.18.1"


class BridgeController:
    def __init__(self, registry: Any, adapter: Any, settings_path: Path, version: str = VERSION):
        self.registry = registry
        self.adapter = adapter
        self.settings_path = Path(settings_path)
        self.version = version
        self.settings: BridgeSettings = load_settings(self.settings_path)
        self.executor = MainThreadExecutor()
        self.server: Optional[BridgeServer] = None
        self._timer_ref: Optional[Callable[[], Optional[float]]] = None
        self._last_activity: float = 0.0
        self.last_error: Optional[str] = None
        self.apply_settings_to_adapter()

    # -- settings ---------------------------------------------------------
    def apply_settings_to_adapter(self) -> None:
        try:
            self.adapter.export_dir = self.settings.export_dir
        except Exception as exc:
            _logger.debug("Could not apply export_dir to adapter: %s", exc)

    def update_settings(self, **changes: Any) -> None:
        for key, value in changes.items():
            if hasattr(self.settings, key):
                self.settings.set(key, value)
        save_settings(self.settings, self.settings_path)
        self.apply_settings_to_adapter()

    # -- lifecycle --------------------------------------------------------
    def is_running(self) -> bool:
        return self.server is not None and self.server.is_running()

    def start(self, port: Optional[int] = None) -> BridgeServer:
        if self.is_running():
            return self.server  # type: ignore[return-value]
        ensure_token(self.settings)
        host = RegistryToolHost(
            self.registry, self.adapter, submit=self.executor.submit,
            allow_gated=lambda: self.settings.allow_gated,
        )
        mcp = protocol.McpProtocol(host, server_version=self.version, instructions=INSTRUCTIONS)
        self.server = BridgeServer(mcp, self.settings.token, self.settings.port if port is None else port)
        self.settings.port = self.server.start()
        self.last_error = None
        self._last_activity = time.monotonic()
        save_settings(self.settings, self.settings_path)
        self._register_timer()
        return self.server

    def stop(self) -> None:
        self._unregister_timer()
        if self.server is not None:
            self.server.stop()
            self.server = None

    def maybe_autostart(self) -> bool:
        if self.settings.enabled and not self.is_running():
            try:
                self.start()
                return True
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                _logger.warning("Bridge autostart failed: %s", self.last_error)
                return False
        return False

    # -- main-thread pump -------------------------------------------------
    def _pump_step(self, now: Optional[float] = None) -> Optional[float]:
        if not self.is_running():
            return None
        try:
            ran = self.executor.pump()
        except Exception as exc:
            _logger.exception("Bridge executor pump failed: %s", exc)
            ran = 0
        now = time.monotonic() if now is None else now
        if ran > 0 or self.executor.pending() > 0:
            self._last_activity = now
            return PUMP_INTERVAL_ACTIVE
        if self._last_activity > 0.0 and (now - self._last_activity) < PUMP_IDLE_DELAY:
            return PUMP_INTERVAL_ACTIVE
        return PUMP_INTERVAL_IDLE

    def _register_timer(self) -> None:
        try:
            import bpy
        except ImportError:
            return
        if not hasattr(bpy.app, "timers"):
            return

        def _tick() -> Optional[float]:
            return self._pump_step()

        self._timer_ref = _tick
        if not bpy.app.timers.is_registered(_tick):
            bpy.app.timers.register(_tick, persistent=True)

    def _unregister_timer(self) -> None:
        if self._timer_ref is None:
            return
        try:
            import bpy
            if bpy.app.timers.is_registered(self._timer_ref):
                bpy.app.timers.unregister(self._timer_ref)
        except Exception as exc:
            _logger.debug("Failed to unregister bridge timer: %s", exc)
        self._timer_ref = None

    def run_headless(self, seconds: Optional[float] = None, stop_file: Optional[Path] = None) -> None:
        """Serve requests from the main thread of a ``blender --background`` script until time is up or
        ``stop_file`` appears. bpy.app.timers do not fire in background mode, so this loop is the pump."""
        deadline = None if seconds is None else time.time() + seconds
        while (deadline is None or time.time() < deadline) and not (stop_file and Path(stop_file).exists()):
            self.executor.pump()
            time.sleep(0.005)


_controller: Optional[BridgeController] = None


def get_controller() -> Optional[BridgeController]:
    return _controller


def attach(registry: Any, adapter: Any, settings_path: Path, version: str = VERSION) -> BridgeController:
    """Create (or replace) the global controller. Does not start listening unless settings/env say so."""
    global _controller
    if _controller is not None:
        _controller.stop()
    _controller = BridgeController(registry, adapter, settings_path, version)
    _controller.maybe_autostart()
    return _controller


def detach() -> None:
    global _controller
    if _controller is not None:
        _controller.stop()
        _controller = None
