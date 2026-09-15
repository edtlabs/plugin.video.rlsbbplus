#!/usr/bin/env python3
"""Build the ReleaseBB Kodi repository catalog and add-on zips.

Outputs (under --out):
  addons.xml                                            Kodi catalog (all add-ons)
  addons.xml.md5                                        "<md5>  addons.xml" checksum file
  plugin.video.releaseBB/plugin.video.releaseBB-<ver>.zip
  repository.releasebb/repository.releasebb-<ver>.zip   catalog copy (datadir path)
  repository.releasebb-<ver>.zip                        manual-install copy ("Install from zip")
  index.html                                            human-facing page
  .nojekyll                                             skip GitHub Pages Jekyll processing

The layout matches Kodi's repository format:
  <info compressed="false">      -> addons.xml (plain, not gzipped)
  <checksum verify="md5">        -> addons.xml.md5 ("HEX  addons.xml")
  <datadir zip="true">           -> <base>/<addonid>/<addonid>-<version>.zip

Usage:
  python tools/build_repo.py \
      --base-url https://example.invalid/plugin.video.releaseBB \\
      [--plugin-ref v2.2.3] [--repo-version 1.0.0] [--out dist/repo]

Release checklist (after a code change):
  1. bump <version> + <news> in addon.xml, commit, tag vX.Y.Z, push main + tag
  2. python tools/build_repo.py --base-url ... --plugin-ref vX.Y.Z
  3. publish dist/repo/* to your web host of choice
  4. create the GitHub release and attach the two zips
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET

DEFAULT_REPO_ADDON_ID = "repository.releasebb"

REPO_ADDON_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<addon id="{id}" name="ReleaseBB Repository" version="{version}" provider-name="cybertr0n">
    <requires>
        <import addon="xbmc.addon" version="12.0.0"/>
    </requires>
    <extension point="xbmc.addon.repository" name="ReleaseBB Repository">
        <dir minversion="18.0.0">
            <info compressed="false">{base}/addons.xml</info>
            <checksum verify="md5">{base}/addons.xml.md5</checksum>
            <datadir zip="true">{base}</datadir>
        </dir>
    </extension>
    <extension point="xbmc.addon.metadata">
        <summary lang="en_GB">Catalog add-on for the ReleaseBB fork</summary>
        <description lang="en_GB">Catalog data for the ReleaseBB fork add-on.</description>
        <disclaimer lang="en_GB">Unofficial community repository for the maintained ReleaseBB fork.</disclaimer>
        <platform>all</platform>
        <assets>
            <icon>icon.png</icon>
        </assets>
    </extension>
</addon>
"""

INDEX_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>ReleaseBB Kodi Repository</title>
<style>body{{font-family:system-ui,sans-serif;max-width:40em;margin:3em auto;color:#222;padding:0 1em}}
code{{background:#f4f4f4;padding:.1em .3em}}</style></head><body>
<h1>ReleaseBB Kodi Repository</h1>
<p>Kodi add-on catalog. Install <code>repository.releasebb-{repo_ver}.zip</code> from the
<a href="https://git.edt-labs.xyz/cybertr0n/plugin.video.releaseBB/releases">GitHub Releases</a> page
via <em>Add-ons &rarr; Install from zip file</em>; plugin.video.releaseBB then installs and
updates itself from here.</p>
<ul>
<li><a href="addons.xml">addons.xml</a> (md5: <code>{md5}</code>)</li>
<li><a href="{repo_id}/{repo_id}-{repo_ver}.zip">{repo_id}-{repo_ver}.zip</a></li>
</ul>
</body></html>
"""


def git(args, binary=False, check=True):
    proc = subprocess.run(["git"] + args, capture_output=True)
    if check and proc.returncode != 0:
        sys.stderr.write(proc.stderr.decode("utf-8", "replace"))
        raise SystemExit(f"git {' '.join(args)} failed ({proc.returncode})")
    return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")


def strip_xml_decl(text):
    return re.sub(r"^\s*<\?xml[^>]*\?>\s*", "", text).strip()


def main():
    ap = argparse.ArgumentParser(description="Build the ReleaseBB Kodi repository catalog")
    ap.add_argument("--base-url", required=True,
                    help="public base URL of the catalog, no trailing slash")
    ap.add_argument("--plugin-ref", default="HEAD", help="git ref to build the plugin zip from")
    ap.add_argument("--repo-version", default="1.0.0")
    ap.add_argument("--repo-id", default=DEFAULT_REPO_ADDON_ID)
    ap.add_argument("--out", default="dist/repo")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    plugin_xml = git(["show", f"{args.plugin_ref}:addon.xml"])
    plugin_root = ET.fromstring(plugin_xml)
    plugin_id, plugin_ver = plugin_root.attrib["id"], plugin_root.attrib["version"]

    out = os.path.abspath(args.out)
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(os.path.join(out, plugin_id))
    os.makedirs(os.path.join(out, args.repo_id))

    # 1) plugin zip straight from git so the catalog zip == the tagged commit
    plugin_zip = os.path.join(out, plugin_id, f"{plugin_id}-{plugin_ver}.zip")
    with open(plugin_zip, "wb") as fh:
        subprocess.run(["git", "archive", "--format=zip", f"--prefix={plugin_id}/",
                        args.plugin_ref], stdout=fh, check=True)

    # 2) repository add-on (not tracked in git; generated with the base URL baked in)
    icon = git(["show", f"{args.plugin_ref}:icon.png"], binary=True, check=False)
    staging = tempfile.mkdtemp(prefix="releasebb-repo-")
    rep = os.path.join(staging, args.repo_id)
    os.makedirs(rep)
    with open(os.path.join(rep, "addon.xml"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(REPO_ADDON_XML.format(id=args.repo_id, version=args.repo_version, base=base))
    if icon:
        with open(os.path.join(rep, "icon.png"), "wb") as fh:
            fh.write(icon)

    repo_zip = os.path.join(out, args.repo_id, f"{args.repo_id}-{args.repo_version}.zip")
    with zipfile.ZipFile(repo_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(os.listdir(rep)):
            z.write(os.path.join(rep, name), f"{args.repo_id}/{name}")
    shutil.copyfile(repo_zip, os.path.join(out, f"{args.repo_id}-{args.repo_version}.zip"))

    # 3) catalog
    with open(os.path.join(rep, "addon.xml"), encoding="utf-8") as fh:
        repo_xml = fh.read()
    catalog = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<addons>\n'
               + strip_xml_decl(plugin_xml) + "\n"
               + strip_xml_decl(repo_xml) + "\n</addons>\n")
    ET.fromstring(catalog)  # fail loudly on invalid XML
    with open(os.path.join(out, "addons.xml"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(catalog)
    digest = hashlib.md5(catalog.encode("utf-8")).hexdigest()
    with open(os.path.join(out, "addons.xml.md5"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(f"{digest}  addons.xml\n")

    with open(os.path.join(out, "index.html"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(INDEX_HTML.format(repo_ver=args.repo_version, repo_id=args.repo_id, md5=digest))
    with open(os.path.join(out, ".nojekyll"), "w", encoding="utf-8") as fh:
        fh.write("")

    print(f"plugin  {plugin_id} {plugin_ver} -> {plugin_id}/{plugin_id}-{plugin_ver}.zip")
    print(f"repo    {args.repo_id} {args.repo_version}")
    print(f"catalog {base}/addons.xml  (md5 {digest})")
    print(f"output  {out}")


if __name__ == "__main__":
    main()
