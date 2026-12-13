#!/usr/bin/env python3
"""One-command release: put an RLSBB+ upgrade in front of every box.

    python3 tools/publish_feed.py            # publish
    python3 tools/publish_feed.py --dry-run  # show what would happen, change nothing

What it does, in order:
  1. Checks the add-on repo: on main, nothing uncommitted, and the remote
     refs step 3 pushes (main and the version tag) still matching - a rewritten
     history would otherwise fail there after the zips were built - plus
     addon.xml / README / changelog on the same version
     (check_version_sync.py).
  2. Compares each add-on with what the live feed already serves. If the files
     changed but the version did NOT, it stops: bump the version first (that is
     the only way Kodi notices an upgrade). Unchanged add-ons are skipped.
  3. Checks the publishing host is reachable, then tags new versions
     (v<version>) and pushes main + tags to the VPS Gitea and to GitHub
     (`origin`, when that remote exists). Each tag that has no release yet
     gets one on GitHub and on the VPS Gitea, with the changelog notes and the
     add-on zip attached, so neither releases page can fall behind the tags or
     differ from the other. A missing or signed-out `gh`, or no Gitea
     credential, only warns: the feed is what boxes read, a release is for
     people.
  4. Rebuilds the feed (addons.xml, addons.xml.md5, one zip per add-on) and
     pushes it to the `feed` branch Kodi reads.
  5. Refreshes the install page https://edt-labs.xyz/kodi/ (the repository
     add-on zip that users install once).

Boxes with the "RLSBB+ Repository" add-on pick the upgrade up on their next
update check (Kodi checks about once a day, and on start-up).

The repository add-on's own source lives in tools/repository.rlsbbplus/.
Change it only together with its version number.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RLSBB = HERE.parent
ADDONS = {  # add-on id -> git repo
    "plugin.video.rlsbbplus": RLSBB,
}
REPO_SRC = HERE / "repository.rlsbbplus"
REMOTE = "gitea"
ORIGIN = "origin"
FEED_URL = "https://edt-labs.xyz/kodi/"
# The host and path behind FEED_URL are deliberately not stored in this repo.
# Set RLSBB_FEED_HOST (an SSH alias is best) and, if it differs, RLSBB_FEED_DIR.
FEED_HOST = os.environ.get("RLSBB_FEED_HOST", "edt-feed")
KODI_DIR = os.environ.get("RLSBB_FEED_DIR", "/var/www/edt-labs/kodi")
VERSION_RE = re.compile(r'<addon\b[^>]*\bversion="([^"]+)"')


def git(repo: Path, *args: str, binary: bool = False, check: bool = True):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=not binary)
    if check and r.returncode:
        err = r.stderr if not binary else r.stderr.decode(errors="replace")
        sys.exit(f"git {' '.join(args)} failed in {repo.name}:\n{err.strip()}")
    return r.stdout


def vkey(v: str):
    return tuple(int(x) if x.isdigit() else x for x in re.split(r"[.\-]", v))


def zip_files(data: bytes) -> dict[str, bytes]:
    z = zipfile.ZipFile(io.BytesIO(data))
    return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def git_rc(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """Like git(), but hands back the whole result so a caller can inspect a failure."""
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def has_remote(repo: Path, name: str) -> bool:
    return name in git(repo, "remote").split()


def preflight_feed_host() -> None:
    """Stop cleanly before any push when the publishing host is not usable."""
    probe = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", FEED_HOST,
         f"test -d {KODI_DIR}"],
        capture_output=True, text=True,
    )
    if probe.returncode:
        sys.exit(f"feed host {FEED_HOST!r} is unreachable or {KODI_DIR} is not a directory - "
                 "nothing was pushed or published.\n"
                 f"  ssh {FEED_HOST} 'test -d {KODI_DIR}'")


def remotes_for(repo: Path) -> list[str]:
    """The remotes step 3 pushes to, public home first."""
    return [r for r in (ORIGIN, REMOTE) if has_remote(repo, r)]


def remote_can_fast_forward(repo: Path, remote: str) -> bool:
    """True when <remote>/main is an ancestor of main, so step 3 pushes without --force."""
    if not git(repo, "rev-parse", "--verify", "-q", f"{remote}/main", check=False).strip():
        return True  # nothing there yet: a plain push creates the branch
    return git_rc(repo, "merge-base", "--is-ancestor", f"{remote}/main", "main").returncode == 0


def stale_refs(repo: Path, tag: str, remote: str) -> list[str]:
    """Refs that `git push <remote> main <tag>` would reject: main and/or the tag."""
    stale = [] if remote_can_fast_forward(repo, remote) else ["main"]
    local = git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False).strip()
    probe = git_rc(repo, "ls-remote", remote, f"refs/tags/{tag}")
    if probe.returncode:
        sys.exit(f"{repo.name}: cannot read {remote} to check tag {tag}:\n{probe.stderr.strip()}")
    remote_sha = probe.stdout.strip().split("\t")[0]
    if local and remote_sha and local != remote_sha:
        stale.append(tag)
    return stale


def require_refs_in_sync(addons: dict[str, Path], tags: dict[str, str], dry_run: bool) -> None:
    """Stop before anything is built when any remote lags a rewritten history."""
    blocked = []
    for addon_id, repo in addons.items():
        for remote in remotes_for(repo):
            refs = stale_refs(repo, tags[addon_id], remote)
            if refs:
                blocked.append((addon_id, repo, remote, refs))
    for addon_id, repo, remote, refs in blocked:
        print(f"{addon_id}: {remote} already has a different {' and '.join(refs)}, so the push "
              f"in step 3 would fail after the zips were built.", file=sys.stderr)
        print(f"  git -C {repo} push --force {remote} " + " ".join(refs), file=sys.stderr)
    if not blocked:
        return
    if not dry_run:
        sys.exit("refusing to publish until that push lands")
    print("(dry run: a real publish would refuse until that force-push lands; the list below "
          "still shows what would be published)", file=sys.stderr)


def verify_pushed(addons: dict[str, Path], tags: dict[str, str]) -> None:
    """After step 3, refuse to publish the feed unless every remote has main + the tag."""
    for addon_id, repo in addons.items():
        head = git(repo, "rev-parse", "HEAD").strip()
        tag_sha = git(repo, "rev-parse", f"refs/tags/{tags[addon_id]}").strip()
        for remote in remotes_for(repo):
            for ref, want in (("refs/heads/main", head), (f"refs/tags/{tags[addon_id]}", tag_sha)):
                got = git_rc(repo, "ls-remote", remote, ref)
                if got.returncode:
                    sys.exit(f"{addon_id}: cannot read {remote} ({got.stderr.strip() or 'no route'}) "
                             "- feed not published")
                sha = got.stdout.strip().split("\t")[0]
                if sha != want:
                    sys.exit(f"{addon_id}: {remote} {ref} is {sha or 'missing'} but local is {want} "
                             "- feed not published")


CHANGELOG_HEAD = re.compile(
    r"^\+\s*\[B\]\[COLOR lime\]([0-9]+\.[0-9]+\.[0-9]+)\[/B\]\[/COLOR\]"
    r"\s*\[COLOR gold\]\(([0-9]{2}-[0-9]{2}-[0-9]{4})\)\[/COLOR\]\s*$"
)


def changelog_notes(repo: Path, version: str, tag: str, compare_base: str | None = None) -> str:
    """Release notes for one version: its changelog.txt section, BBCode stripped.

    changelog.txt is the one place the shipped change list is written down, so
    the release page repeats it instead of asking for a second copy. A repo
    without a section (or without a changelog) still gets the compare link.
    compare_base is the host that holds the release, so the link works there.
    """
    text = git(repo, "show", "main:changelog.txt", check=False)
    bullets, cur = [], None
    for raw in text.splitlines():
        line = raw.strip()
        head = CHANGELOG_HEAD.match(line)
        if head:
            cur = head.group(1)
            continue
        if not line:
            cur = None
        elif cur == version and line.startswith("-"):
            bullets.append("- " + re.sub(r"\[/?[A-Za-z][^\]]*\]", "", line)[1:].strip())
    prev = git(repo, "describe", "--tags", "--abbrev=0", f"{tag}^", check=False).strip()
    if bullets:
        head = "\n".join(bullets) + "\n\n"
    else:
        head = f"RLSBB+ {version}.\n\n"
    if not prev:
        return head
    base = compare_base or f"https://github.com/{github_slug(repo)}"
    return head + f"**Full Changelog**: {base}/compare/{prev}...{tag}\n"


def github_slug(repo: Path) -> str:
    """owner/name from the GitHub remote, for the compare link in the notes."""
    url = git(repo, "remote", "get-url", ORIGIN, check=False).strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else "edtlabs/plugin.video.rlsbbplus"


def github_release(addon_id: str, repo: Path, tag: str, version: str, data: bytes) -> None:
    """Create the GitHub release for a published tag, with notes and the zip.

    Never fatal: the feed is what boxes update from. A release only makes the
    newest version visible to people on the repository page, and before this
    existed only 2.3.16 had one, so the page sat on that version through eleven
    later tags.
    """
    if not has_remote(repo, ORIGIN):
        return
    if not shutil.which("gh"):
        print(f"{addon_id}: gh not installed - no GitHub release for {tag} "
              "(the feed is published anyway)")
        return
    if subprocess.run(["gh", "release", "view", tag], cwd=repo,
                      capture_output=True).returncode == 0:
        print(f"{addon_id}: GitHub release {tag} already exists")
        return
    with tempfile.TemporaryDirectory() as tmp:
        notes = Path(tmp) / "notes.md"
        notes.write_text(changelog_notes(repo, version, tag), encoding="utf-8")
        asset = Path(tmp) / f"{addon_id}-{version}.zip"
        asset.write_bytes(data)
        r = subprocess.run(["gh", "release", "create", tag, "--title", version,
                            "--notes-file", str(notes), str(asset)],
                           cwd=repo, capture_output=True, text=True)
    if r.returncode:
        print(f"{addon_id}: GitHub release {tag} NOT created - "
              f"{(r.stderr or r.stdout).strip().splitlines()[-1:]}\n"
              "  the feed is published; make it with: gh release create "
              f"{tag} --title {version} --notes-file <notes>", file=sys.stderr)
    else:
        print(f"{addon_id}: GitHub release {tag} created")


def gitea_api(url: str, auth: str, method: str = "GET", data: bytes | None = None,
              ctype: str = "application/json") -> tuple[int, bytes]:
    """One Gitea API call. Returns (status, body); a 4xx/5xx is data, not an exit."""
    # Cloudflare in front of the host answers 403 "error code: 1010" to the
    # default Python-urllib agent, so a name is always sent.
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": "Basic " + auth,
                                          "Content-Type": ctype,
                                          "Accept": "application/json",
                                          "User-Agent": "publish_feed/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except OSError as e:
        return 0, str(e).encode()


def gitea_release(addon_id: str, repo: Path, tag: str, version: str, data: bytes) -> None:
    """Create the VPS Gitea release for a published tag, so both hosts match.

    Never fatal, for the same reason as the GitHub step: the feed is what boxes
    update from. The account password in ~/.gitea-credentials is accepted as
    basic auth; GITEA_TOKEN and GITEA_USER override it. On 2026-12-13 the Gitea
    release list was still empty while GitHub had every tag, so a reader of the
    Gitea page saw nothing after 2.3.16.
    """
    if not has_remote(repo, REMOTE):
        return
    url = git(repo, "remote", "get-url", REMOTE, check=False).strip()
    m = re.search(r"(https?://[^/]+)/([^/]+/[^/]+?)(?:\.git)?$", url)
    if not m:
        print(f"{addon_id}: cannot read the {REMOTE} remote URL - no Gitea release for {tag}")
        return
    base, slug = m.group(1), m.group(2)
    token = os.environ.get("GITEA_TOKEN", "")
    if not token:
        cred = Path.home() / ".gitea-credentials"
        token = cred.read_text(encoding="utf-8").strip() if cred.is_file() else ""
    if not token:
        print(f"{addon_id}: no Gitea credential - no Gitea release for {tag} "
              "(set GITEA_TOKEN, or write ~/.gitea-credentials)")
        return
    auth = base64.b64encode(
        f"{os.environ.get('GITEA_USER', slug.split('/')[0])}:{token}".encode()).decode()
    api = f"{base}/api/v1/repos/{slug}"
    code, body = gitea_api(api + "/releases?limit=50", auth)
    if code != 200:
        print(f"{addon_id}: cannot list Gitea releases (HTTP {code or 'no route'}) - "
              f"no Gitea release for {tag}", file=sys.stderr)
        return
    if tag in {r.get("tag_name") for r in json.loads(body or b"[]")}:
        print(f"{addon_id}: Gitea release {tag} already exists")
        return
    notes = changelog_notes(repo, version, tag, compare_base=f"{base}/{slug}")
    payload = json.dumps({"tag_name": tag, "target_commitish": "main", "name": version,
                          "body": notes, "draft": False, "prerelease": False}).encode()
    code, body = gitea_api(api + "/releases", auth, "POST", payload)
    if code != 201:
        print(f"{addon_id}: Gitea release {tag} NOT created - HTTP {code} "
              f"{body[:120].decode('utf-8', 'replace')}\n"
              f"  the feed is published; make it at {base}/{slug}/releases/new",
              file=sys.stderr)
        return
    rel_id = json.loads(body)["id"]
    code, body = gitea_api(f"{api}/releases/{rel_id}/assets?name={addon_id}-{version}.zip",
                           auth, "POST", data, "application/zip")
    print(f"{addon_id}: Gitea release {tag} created"
          + ("" if code == 201 else f" (zip upload failed: HTTP {code})"))


def build_addon_zip(addon_id: str, repo: Path) -> tuple[str, str, bytes]:
    xml = git(repo, "show", "main:addon.xml")
    ver = VERSION_RE.search(xml).group(1)
    data = git(repo, "archive", "--format=zip", f"--prefix={addon_id}/", "main", "--",
               ".", ":!.gitignore", ":!tools", ":!docs", ":!README.md", binary=True)
    return xml, ver, data


def build_repo_zip() -> tuple[str, str, bytes]:
    """Built from main like the add-ons, so a dirty tree cannot change the bytes."""
    rel = REPO_SRC.relative_to(RLSBB).as_posix()
    xml = git(RLSBB, "show", f"main:{rel}/addon.xml")
    assert FEED_URL in xml, f"{rel}/addon.xml must point at " + FEED_URL
    ver = VERSION_RE.search(xml).group(1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(git(RLSBB, "ls-tree", "--name-only", f"main:{rel}").split()):
            z.writestr(f"repository.rlsbbplus/{name}",
                       git(RLSBB, "show", f"main:{rel}/{name}", binary=True))
    return xml, ver, buf.getvalue()


def addons_xml(built) -> str:
    """addons.xml as Kodi reads it: each add-on's metadata block, one after another."""
    xmls = [re.sub(r"^<\?xml[^>]*\?>\s*", "", xml).strip()
            for xml, ver, data in built.values()]
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<addons>\n'
            + "\n".join(xmls) + "\n</addons>\n")


def refresh_install_page(built, retired=()) -> None:
    """Publish the install page and the update feed on https://edt-labs.xyz/kodi/.

    The feed itself lives here, not only on the Gitea `feed` branch: Gitea's
    raw/ URLs answer anonymous readers with a redirect to the login page, so a
    box (and the repository add-on in it) cannot read the feed branch directly.
    The branch stays as the versioned copy of the feed.
    """
    rxml, rver, rdata = built["repository.rlsbbplus"]
    name = f"repository.rlsbbplus-{rver}.zip"
    index = (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>RLSBB+ Kodi source</title></head>'
             f'<body><h1>RLSBB+ Kodi source</h1>'
             f'<p>In Kodi: Add-ons &rarr; Install from zip file &rarr; this source &rarr; the zip below.</p>'
             f'<a href="{name}">{name}</a></body></html>\n')
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out / name).write_bytes(rdata)
        (out / "index.html").write_text(index)
        xml_text = addons_xml(built)
        (out / "addons.xml").write_text(xml_text)
        (out / "addons.xml.md5").write_text(hashlib.md5(xml_text.encode()).hexdigest())
        for addon_id, (xml, ver, data) in built.items():
            (out / addon_id).mkdir(exist_ok=True)
            (out / addon_id / f"{addon_id}-{ver}.zip").write_bytes(data)
        subprocess.run(["ssh", "-o", "BatchMode=yes", FEED_HOST,
                        f"find {KODI_DIR} -maxdepth 1 -name 'repository.rlsbbplus-*.zip' ! -name '{name}' -delete"],
                       check=True)
        subprocess.run(["scp", "-q", "-r", *[str(p) for p in sorted(out.iterdir())],
                        f"{FEED_HOST}:{KODI_DIR}/"], check=True)
        subprocess.run(["ssh", "-o", "BatchMode=yes", FEED_HOST, f"chmod -R a+rX {KODI_DIR}"], check=True)
        for addon_id in retired:
            subprocess.run(["ssh", "-o", "BatchMode=yes", FEED_HOST,
                            f"rm -rf {KODI_DIR}/{addon_id}"], check=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="check and report only")
    a = ap.parse_args()

    # 1. repo checks
    for addon_id, repo in ADDONS.items():
        branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
        if branch != "main":
            sys.exit(f"{addon_id}: on branch '{branch}', switch to main first")
        if git(repo, "status", "--porcelain").strip():
            if not a.dry_run:
                sys.exit(f"{addon_id}: uncommitted changes - commit them first")
            print(f"{addon_id}: uncommitted changes (dry run continues; zips come from main)",
                  file=sys.stderr)
        for remote in remotes_for(repo):
            git(repo, "fetch", "-q", remote)
    tags = {addon_id: f"v{VERSION_RE.search(git(repo, 'show', 'main:addon.xml')).group(1)}"
            for addon_id, repo in ADDONS.items()}
    require_refs_in_sync(ADDONS, tags, a.dry_run)
    if subprocess.run([sys.executable, str(RLSBB / "check_version_sync.py")]).returncode:
        sys.exit("RLSBB+ version numbers disagree (addon.xml / README / changelog) - fix that first")

    # 2. compare with the live feed
    git(RLSBB, "fetch", "-q", REMOTE, "feed")
    live_xml = git(RLSBB, "show", f"{REMOTE}/feed:addons.xml")
    live = dict(re.findall(r'<addon id="([^"]+)"[^>]*?version="([^"]+)"', live_xml))
    built, changes = {}, []
    for addon_id, repo in ADDONS.items():
        built[addon_id] = build_addon_zip(addon_id, repo)
    built["repository.rlsbbplus"] = build_repo_zip()
    for addon_id, (xml, ver, data) in built.items():
        old_ver = live.get(addon_id)
        if old_ver is None or vkey(ver) > vkey(old_ver):
            changes.append(f"{addon_id}: {old_ver or 'new'} -> {ver}")
            continue
        if vkey(ver) < vkey(old_ver):
            sys.exit(f"{addon_id}: version {ver} is LOWER than the published {old_ver}")
        live_zip = git(RLSBB, "show", f"{REMOTE}/feed:{addon_id}/{addon_id}-{ver}.zip", binary=True)
        if zip_files(live_zip) != zip_files(data):
            sys.exit(f"{addon_id}: files changed since {ver} was published, but the version is still {ver}.\n"
                     f"Bump the version (addon.xml, plus README + changelog for RLSBB+), commit, run again.")
    retired = sorted(set(live) - set(built))
    if not a.dry_run:
        preflight_feed_host()
    if not changes and not retired:
        print("Nothing new to publish: the feed already has these exact versions.")
        if not a.dry_run:
            refresh_install_page(built, retired)
            print("Install page https://edt-labs.xyz/kodi/ checked/refreshed.")
        return 0
    if changes:
        print("Will publish:\n  " + "\n  ".join(changes))
    if retired:
        print("Will retire from the feed:\n  " + "\n  ".join(retired))
    if a.dry_run:
        print("(dry run - nothing changed)")
        return 0

    # 3. tags + push to both hosts, then prove both took it
    for addon_id, repo in ADDONS.items():
        tag = tags[addon_id]
        if not git(repo, "tag", "-l", tag).strip():
            git(repo, "tag", tag, "main")
        for remote in remotes_for(repo):
            git(repo, "push", "-q", remote, "main", tag)
    verify_pushed(ADDONS, tags)
    for addon_id, repo in ADDONS.items():
        xml, ver, data = built[addon_id]
        github_release(addon_id, repo, tags[addon_id], ver, data)
        gitea_release(addon_id, repo, tags[addon_id], ver, data)

    # 4. feed commit on top of the existing feed branch
    with tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / "feed"
        git(RLSBB, "worktree", "add", "-q", "--detach", str(wt), f"{REMOTE}/feed")
        try:
            for p in list(wt.iterdir()):
                if p.name != ".git":
                    subprocess.run(["rm", "-rf", str(p)], check=True)
            for addon_id, (xml, ver, data) in built.items():
                (wt / addon_id).mkdir(exist_ok=True)
                (wt / addon_id / f"{addon_id}-{ver}.zip").write_bytes(data)
            addons = addons_xml(built)
            (wt / "addons.xml").write_text(addons)
            (wt / "addons.xml.md5").write_text(hashlib.md5(addons.encode()).hexdigest())
            git(wt, "add", "-A")
            summary = changes + ["retire " + addon_id for addon_id in retired]
            git(wt, "commit", "-q", "-m", "Publish: " + "; ".join(summary))
            git(wt, "push", "-q", REMOTE, "HEAD:refs/heads/feed")
        finally:
            git(RLSBB, "worktree", "remove", "--force", str(wt), check=False)

    refresh_install_page(built, retired)
    print("Published. Boxes with the RLSBB+ Repository add-on get it on their next update check.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
