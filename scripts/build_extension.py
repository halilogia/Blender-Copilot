"""Validate and build the Blender Copilot extension package.

Checks version agreement across __init__.py, blender_manifest.toml,
plugin/.claude-plugin/plugin.json, and plugin/plugin.json, verifies that
[build].paths_exclude_pattern prevents stray/secret files from entering the
archive, and optionally invokes `blender --command extension build`.
"""

import argparse
import ast
import fnmatch
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import zipfile

FORBIDDEN_PARTS = {".git", ".agents", ".claude", ".github", ".gravityguard", ".kilo", ".vscode", ".idea", "tests", "docs", "logs", "archives", "screenshots", "__pycache__"}
FORBIDDEN_NAMES = {".env", "config.json", "Launch.exe", "icon.ico"}
FORBIDDEN_SUFFIXES = (".pyc", ".log", ".blend", ".blend1", ".lnk")


def _parse_bl_info_version(init_path: Path) -> str:
    tree = ast.parse(init_path.read_text(encoding="utf-8"), filename=str(init_path))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "bl_info":
                    info = ast.literal_eval(node.value)
                    ver = info.get("version")
                    if isinstance(ver, tuple):
                        return ".".join(str(x) for x in ver)
    raise ValueError(f"bl_info['version'] not found in {init_path}")


def check_versions(root: Path) -> str:
    """Ensure __init__.py, blender_manifest.toml, and both plugin.json versions agree."""
    bl_ver = _parse_bl_info_version(root / "__init__.py")
    manifest = tomllib.loads((root / "blender_manifest.toml").read_text(encoding="utf-8"))
    manifest_ver = str(manifest.get("version", ""))
    claude_plugin_data = json.loads((root / "plugin" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    claude_plugin_ver = str(claude_plugin_data.get("version", ""))
    agy_plugin_data = json.loads((root / "plugin" / "plugin.json").read_text(encoding="utf-8"))
    agy_plugin_ver = str(agy_plugin_data.get("version", ""))
    if len({bl_ver, manifest_ver, claude_plugin_ver, agy_plugin_ver}) != 1 or not manifest_ver:
        raise ValueError(
            "Version mismatch: "
            f"__init__.py={bl_ver!r}, blender_manifest.toml={manifest_ver!r}, "
            f"plugin/.claude-plugin/plugin.json={claude_plugin_ver!r}, "
            f"plugin/plugin.json={agy_plugin_ver!r}"
        )
    return manifest_ver


def _is_excluded(rel_posix: str, patterns: list[str]) -> bool:
    parts = rel_posix.split("/")
    name = parts[-1]
    for pat in patterns:
        p = pat.strip()
        if not p:
            continue
        if p.startswith("/") and p.endswith("/"):
            seg = p.strip("/")
            if rel_posix == seg or rel_posix.startswith(seg + "/"):
                return True
        elif p.startswith("/"):
            target = p.lstrip("/")
            if fnmatch.fnmatch(rel_posix, target):
                return True
        elif p.endswith("/"):
            seg = p.rstrip("/")
            if seg in parts[:-1]:
                return True
        else:
            if fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel_posix, p):
                return True
    return False


def _is_forbidden(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    name = parts[-1]
    if any(part in FORBIDDEN_PARTS for part in parts[:-1]):
        return True
    if name in FORBIDDEN_NAMES or name.startswith(".env.") or name.endswith(FORBIDDEN_SUFFIXES):
        return True
    return False


def collect_package_files(root: Path) -> tuple[list[Path], int]:
    """Return included files under manifest excludes and assert zero forbidden leaks."""
    manifest = tomllib.loads((root / "blender_manifest.toml").read_text(encoding="utf-8"))
    patterns = list(manifest.get("build", {}).get("paths_exclude_pattern", []))
    included: list[Path] = []
    leaked: list[str] = []
    total_bytes = 0
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(root).as_posix()
        if _is_excluded(rel, patterns):
            continue
        if _is_forbidden(rel):
            leaked.append(rel)
        included.append(path)
        total_bytes += path.stat().st_size
    if leaked:
        raise ValueError(f"Forbidden files not excluded by blender_manifest.toml: {leaked[:10]}")
    return included, total_bytes


def _find_blender(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    for env_name in ("BLENDER_BIN", "BLENDER_PATH"):
        env_bin = os.environ.get(env_name)
        if env_bin and Path(env_bin).exists():
            return env_bin
    return shutil.which("blender")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and build Blender Copilot extension.")
    parser.add_argument("--check-only", action="store_true", help="Validate versions and manifest excludes only.")
    parser.add_argument("--blender", default=None, help="Path to blender executable.")
    parser.add_argument("--output", default="dist", help="Output directory for built .zip.")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parent.parent
    version = check_versions(root)
    files, total_bytes = collect_package_files(root)
    print(f"[build_extension] version={version} files={len(files)} raw_kb={total_bytes / 1024:.1f} excludes=OK")

    if args.check_only:
        return 0

    blender_bin = _find_blender(args.blender)
    if not blender_bin:
        print("[build_extension] ERROR: Blender executable not found (pass --blender or set BLENDER_BIN/BLENDER_PATH).", file=sys.stderr)
        return 1

    out_dir = (root / args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [blender_bin, "--command", "extension", "build", "--source-dir", str(root), "--output-dir", str(out_dir)]
    res = subprocess.run(cmd, check=False)
    if res.returncode != 0:
        return res.returncode

    zips = sorted(out_dir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not zips:
        print("[build_extension] ERROR: No .zip produced in output directory.", file=sys.stderr)
        return 1
    with zipfile.ZipFile(zips[0], "r") as zf:
        bad = [n for n in zf.namelist() if _is_forbidden(n)]
        if bad:
            print(f"[build_extension] ERROR: Forbidden entries inside {zips[0].name}: {bad[:10]}", file=sys.stderr)
            return 1
    print(f"[build_extension] Built {zips[0]} ({zips[0].stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
