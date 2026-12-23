"""Check-only auto-update helper (v1.1 B).

Stdlib only, zero bpy. Never downloads or installs anything.
Network I/O strictly via agent/http_client.HttpClient (hardening invariant).
All transport errors fold into UpdateStatus (no exceptions to UI).
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

DEFAULT_REPO = "halilogia/Blender-Copilot"
RELEASES_PATH = "/repos/{repo}/releases/latest"
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_logger = logging.getLogger(__name__)


def parse_version(text: str) -> Tuple[int, int, int]:
    """Parse 'v1.2.3' / '1.2.3' -> (1,2,3). Raises ValueError if absent."""
    m = _VERSION_RE.search(str(text or ""))
    if not m:
        raise ValueError(f"No semantic version found in '{text}'.")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer(current: str, latest: str) -> bool:
    """True if latest > current (tuple compare)."""
    return parse_version(latest) > parse_version(current)


def version_string(bl_info: Any) -> str:
    """Return 'major.minor.patch' from add-on bl_info; raise ValueError if missing or invalid."""
    version = bl_info.get("version") if isinstance(bl_info, Mapping) else None
    if isinstance(version, str):
        return "%d.%d.%d" % parse_version(version)
    if isinstance(version, (tuple, list)) and len(version) in (2, 3):
        if all(isinstance(part, int) and not isinstance(part, bool) and part >= 0 for part in version):
            parts = tuple(version) + ((0,) if len(version) == 2 else ())
            return "%d.%d.%d" % parts
    raise ValueError(f"Missing or invalid bl_info version: {version!r}.")


def update_message(status: "UpdateStatus") -> str:
    """Human-readable one-line result for the UI."""
    if status.error:
        return f"Update check failed: {status.error}"
    if status.update_available:
        return f"Update available: {status.latest} (current {status.current})."
    return f"Up to date ({status.current})."


@dataclass(frozen=True)
class UpdateStatus:
    current: str
    latest: Optional[str]
    update_available: bool
    notes: str = ""
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        return {"current": self.current, "latest": self.latest,
                "update_available": self.update_available,
                "notes": self.notes, "error": self.error}


def check_for_updates(
    current_version: str,
    repo: str = DEFAULT_REPO,
    timeout: float = 10.0,
    fetcher: Optional[Callable[[str], Dict]] = None,
    http_client=None,
) -> UpdateStatus:
    """Check GitHub latest release. Never raises; errors fold into UpdateStatus."""
    try:
        if fetcher is not None:
            data = fetcher(f"https://api.github.com{RELEASES_PATH.format(repo=repo)}")
        elif http_client is None:
            return UpdateStatus(
                current=current_version,
                latest=None,
                update_available=False,
                error="No HTTP client or fetcher configured.",
            )
        else:
            data = http_client.get_json(
                RELEASES_PATH.format(repo=repo),
                headers={"User-Agent": "blender-copilot-update-check"},
                timeout=timeout,
            )
        if not isinstance(data, dict):
            raise ValueError("Unexpected release payload.")
        tag = str(data.get("tag_name", "") or data.get("name", ""))
        latest = "%d.%d.%d" % parse_version(tag)
        available = is_newer(current_version, latest)
        notes = str(data.get("body", "") or "")[:500]
        return UpdateStatus(current=current_version, latest=latest,
                            update_available=available, notes=notes)
    except Exception as exc:
        return UpdateStatus(current=current_version, latest=None,
                            update_available=False, error=f"{type(exc).__name__}: {exc}")


def check_for_updates_async(
    current_version: str,
    *,
    http_client: Any = None,
    repo: str = DEFAULT_REPO,
    timeout: float = 10.0,
    on_result: Optional[Callable[["UpdateStatus", str], None]] = None,
) -> threading.Thread:
    """Run check_for_updates on a daemon thread so callers never wait on the network."""
    def _run() -> None:
        status = check_for_updates(
            current_version,
            repo=repo,
            timeout=timeout,
            http_client=http_client,
        )
        message = update_message(status)
        if on_result is not None:
            try:
                on_result(status, message)
            except Exception as exc:
                _logger.warning("Update-check result callback failed: %s", type(exc).__name__)

    thread = threading.Thread(target=_run, name="update-check", daemon=True)
    thread.start()
    return thread
