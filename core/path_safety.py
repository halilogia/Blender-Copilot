"""Pure-Python path traversal guard.

Stdlib only (pathlib), zero Blender (bpy) dependencies.
"""

from __future__ import annotations

from pathlib import Path


def is_safe_path(root: str | Path, candidate: str | Path) -> bool:
    """True if candidate resolves inside root (traversal guard)."""
    if root is None or candidate is None or str(root).strip() == "" or str(candidate).strip() == "":
        return False
    try:
        r = Path(root).resolve()
        c = (
            (r / str(candidate)).resolve()
            if not Path(str(candidate)).is_absolute()
            else Path(str(candidate)).resolve()
        )
        return r == c or r in c.parents
    except (OSError, ValueError, TypeError):
        return False
