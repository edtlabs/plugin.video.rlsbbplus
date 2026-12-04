#!/usr/bin/env python3
"""One-command deploy: package RLSBB+ + rbbtrigger, push both to the box.

Kodi's `Install from zip file` requires the zip to contain a single top-level
directory named exactly like the addon id, holding addon.xml — this script
builds each zip that way (matching the RUNBOOK's add-on zip layout).

Box deployment needs `adb push`, which the workspace agent policy blocks for
agents; this script therefore only *prints* the verified adb commands for the
user to run, then exits. Packaging itself always works offline.

Usage:
  python3 tools/deploy_box.py            # package both zips
  python3 tools/deploy_box.py --show-adb # also print the box push commands
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import zipfile
from pathlib import Path

BOX_ZIPDIR = Path(
    "/sdcard/Android/Data/org.xbmc.kodi/files/.kodi"
)
ADDON_RE = re.compile(r'<addon[^>]*\bversion="([^"]+)"')
ADDON_RE_EXPL = '<addon ... version="..." — a bare version= match finds the '
ADDON_RE_EXPL += '<?xml version="1.0"?> declaration instead.'


def addon_version(addon_xml: Path) -> str:
    """Extract the addon version from addon.xml (not the XML declaration)."""
    text = addon_xml.read_text(encoding="utf-8")
    m = ADDON_RE.search(text)
    if not m:
        raise SystemExit(f"no <addon> version= found in {addon_xml}")
    return m.group(1)


def build_zip(repo_dir: Path, out_zip: Path) -> Path:
    """Zip repo_dir as <id>/<files>, mirroring the RUNBOOK add-on zip recipe.

    Every entry sits under one top-level directory named after the add-on id,
    the layout Kodi's "install from zip file" requires. That means the id goes
    in front of the *whole* relative path - prefixing each path's parent (what
    this did first) files the library under resources/<id>/resources/... and
    installs a half-empty add-on. Kodi accepts the zip either way, so only
    looking inside it catches that.
    """
    addon_id = repo_dir.name
    version = addon_version(repo_dir / "addon.xml")
    target = out_zip.parent / f"{addon_id}-{version}.zip"
    if target.exists():
        target.unlink()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(repo_dir.rglob("*")):
            rel = path.relative_to(repo_dir)
            if any(
                part in rel.parts
                for part in ("__pycache__", ".git", "tools", ".ruff_cache", ".pytest_cache",
                             ".agent", ".trail")
            ):
                continue
            if path.is_file() and path.suffix not in (".pyc", ".pyo") \
                and path.name != ".gitignore":
                zf.write(path, arcname=str(Path(addon_id) / rel))
    print(f"  built {target.name}")
    return target


def stream_command_lines(zips: list[Path]) -> list[str]:
    """Verified adb commands to install the zips this run built.

    Only the zips just built: the directory also holds older releases, and an
    adb recipe that mixes them in invites installing the previous version.
    """
    cmds: list[str] = []
    for z in zips:
        name = z.name
        cmds.append(f'adb push "{z}" /data/local/tmp/{name}')
        cmds.append(
            f'adb shell mv /data/local/tmp/{name} "{BOX_ZIPDIR}/{name}"'
        )
    return cmds


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--show-adb", action="store_true",
        help="print the box push + install commands (requires the user)",
    )
    opts = ap.parse_args()
    here = Path(__file__).resolve().parent
    debug_dir = here.parent.parent
    plugin_dir = debug_dir / "plugin.video.rlsbbplus"
    trigger_dir = debug_dir / "script.rbbtrigger"
    zip_dir = debug_dir
    print("Packaging both addons for the box:")
    plugin_zip = build_zip(plugin_dir, zip_dir / "x")
    trigger_zip = build_zip(trigger_dir, zip_dir / "x")
    if opts.show_adb:
        print("\nCommands for you to run (box is real; agent never pushes):")
        for line in stream_command_lines([plugin_zip, trigger_zip]):
            print(f"  {line}")
        print("  # then in Kodi: Add-ons > Install from zip file,")
        print(f"  # pick {plugin_zip.name} first,")
        print(
            f"  # then {trigger_zip.name} "
            "(not listed in the main addon list after install)"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
