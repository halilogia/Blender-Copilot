"""Pure-Python scene object filtering and bounded pagination (zero bpy, stdlib only)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple


def filter_scene_objects(
    objects_summary: Sequence[Dict[str, Any]],
    query: Optional[str] = None,
    object_type: Optional[str] = None,
    limit: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], int, bool]:
    """Filter and bound serialized scene objects deterministically.

    Returns:
        (filtered_objects, matched_count, truncated)
    """
    q = str(query).strip().lower() if query is not None else ""
    obj_type = str(object_type).strip().upper() if object_type is not None else ""

    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError(f"limit must be a positive integer, got {limit!r}.")

    filtered: List[Dict[str, Any]] = []
    for item in objects_summary:
        if obj_type and str(item.get("type", "")).upper() != obj_type:
            continue
        if q and q not in str(item.get("name", "")).lower():
            continue
        filtered.append(item)

    matched_count = len(filtered)
    truncated = False
    if limit is not None and matched_count > limit:
        filtered = filtered[:limit]
        truncated = True
    return filtered, matched_count, truncated


def summarize_blend_file(
    filepath: Optional[str],
    is_dirty: bool,
    blender_version: Any,
    render_engine: Optional[str],
    datablock_counts: Dict[str, int],
    linked_libraries: Sequence[Dict[str, str]],
    missing_files: Sequence[str],
    max_items: int = 50,
) -> Dict[str, Any]:
    """Normalize and bound .blend file metadata deterministically.

    Drops zero/non-positive datablock counts, sorts lists deterministically,
    caps list lengths at ``max_items``, and sets truncation flags only when capped.
    """
    if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 1:
        raise ValueError(f"max_items must be a positive integer, got {max_items!r}.")

    if isinstance(blender_version, (tuple, list)):
        version_str = ".".join(str(part) for part in blender_version)
    elif blender_version is None:
        version_str = ""
    else:
        version_str = str(blender_version)

    normalized_counts = {
        str(key): int(count)
        for key, count in sorted(datablock_counts.items(), key=lambda kv: str(kv[0]))
        if not isinstance(count, bool) and int(count) > 0
    }

    normalized_libs = sorted(
        (
            {
                "filepath": str(item.get("filepath", "") or ""),
                "name": str(item.get("name", "") or ""),
            }
            for item in linked_libraries
        ),
        key=lambda entry: (entry["name"], entry["filepath"]),
    )
    libs_truncated = len(normalized_libs) > max_items
    if libs_truncated:
        normalized_libs = normalized_libs[:max_items]

    normalized_missing = sorted({str(path) for path in missing_files if path})
    missing_truncated = len(normalized_missing) > max_items
    if missing_truncated:
        normalized_missing = normalized_missing[:max_items]

    summary: Dict[str, Any] = {
        "blender_version": version_str,
        "datablock_counts": normalized_counts,
        "filepath": str(filepath) if filepath else "",
        "is_dirty": bool(is_dirty),
        "linked_libraries": normalized_libs,
        "missing_files": normalized_missing,
        "render_engine": str(render_engine) if render_engine else "",
    }
    if libs_truncated:
        summary["linked_libraries_truncated"] = True
    if missing_truncated:
        summary["missing_files_truncated"] = True
    return summary
