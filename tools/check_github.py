#!/usr/bin/env python3
"""Check that the GitHub remote can receive this repo's history.

    python3 tools/check_github.py                  # this repo
    python3 tools/check_github.py ../other-addon   # another repo

Read-only: never pushes, fetches or changes a remote, and it does not wait for
credentials (a missing one fails the check; an SSH host-key prompt is bounded
by the 45-second timeout). It answers the things that quietly break the first
push:

  * the remote's hash algorithm. GitHub has offered SHA-256 repositories since
    2026-12-03, chosen at creation and not changeable afterwards, and Git
    cannot push a SHA-1 history into one ("mismatched algorithms");
  * whether the remote already holds unrelated commits. A repo created with a
    README has its own root commit, so `git push -u origin main` is rejected
    and needs --force (the hint names that command);
  * which tags would be left behind. A branch push never sends tags and these
    add-on tags are lightweight, so --follow-tags would not either; this is
    reported, not failed - the exit code is about the branch;
  * whether `origin` is the repo the add-on advertises in addon.xml. HTTPS and
    SSH forms of the same repository count as the same.

Exit code 0 means the branch push will work (or already has); the trailing
Tags line says whether tags still need sending.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE_RE = re.compile(r"<source>\s*([^<\s]+)\s*</source>")
URL_RE = re.compile(r"^(?:(?:https?|ssh|git)://)?(?:[^@/]+@)?([^/:]+)[:/](.+)$")


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def identity(url: str) -> str | None:
    """github.com/owner/repo for HTTPS, SSH, ssh:// and git@host:owner/repo forms."""
    url = url.strip().rstrip("/")
    m = URL_RE.match(url)
    if not m:
        return None
    host, path = m.group(1).lower(), m.group(2).rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return f"{host}/{path.lower()}"


def same_repo(a: str, b: str) -> bool:
    ia, ib = identity(a), identity(b)
    return ia == ib if ia and ib else a.strip().rstrip("/") == b.strip().rstrip("/")


def main() -> int:
    repo = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else HERE.parent
    if not (repo / "addon.xml").exists():
        sys.exit(f"{repo} has no addon.xml - is that an add-on repo?")
    checks: list[tuple[bool, str, str]] = []  # (ok, what, detail)

    local_fmt = git(repo, "rev-parse", "--show-object-format").stdout.strip() or "unknown"
    checks.append((local_fmt == "sha1", "local history is SHA-1", local_fmt))

    origin = git(repo, "remote", "get-url", "origin")
    origin_url = origin.stdout.strip() if origin.returncode == 0 else ""
    checks.append((bool(origin_url), "origin is configured", origin_url or "no origin remote"))

    advertised = SOURCE_RE.search((repo / "addon.xml").read_text(encoding="utf-8"))
    expected = advertised.group(1) if advertised else ""
    checks.append((bool(expected) and same_repo(origin_url, expected),
                   "origin matches addon.xml <source>",
                   f"{origin_url or 'none'} vs {expected or 'no <source>'}"))

    refs: dict[str, str] = {}
    try:
        probe = subprocess.run(["git", "-C", str(repo), "ls-remote", "origin"],
                               capture_output=True, text=True,
                               env={**os.environ, "GIT_TRACE_PACKET": "1", "GIT_TERMINAL_PROMPT": "0"},
                               timeout=45)
        out, err, rc = probe.stdout, probe.stderr, probe.returncode
    except (subprocess.TimeoutExpired, OSError) as exc:
        out, err, rc = "", f"could not run git ({exc.__class__.__name__})", 1
    fmt = re.search(r"object-format=(\w+)", err)
    reachable = rc == 0 or bool(fmt)
    remote_fmt = fmt.group(1) if fmt else ("sha1" if reachable else "unknown")
    if reachable:
        checks.append((remote_fmt == local_fmt, "remote accepts this hash algorithm",
                       f"remote {remote_fmt}, local {local_fmt}"
                       + ("" if remote_fmt == local_fmt else
                          " - delete the repo and recreate it with SHA-1")))
    else:
        lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
        reason = next((ln for ln in lines if ln.startswith("fatal:")), lines[-1] if lines else "no error text")
        checks.append((False, "remote accepts this hash algorithm",
                       f"cannot read it - login, network, or the repo does not exist ({reason})"))

    if not reachable:
        checks.append((False, "remote is ready for a push", "not checked - remote unreadable"))
    else:
        refs = {ln.split("\t", 1)[1]: ln.split("\t", 1)[0]
                for ln in out.splitlines() if "\t" in ln}
        branches = sorted(r for r in refs if r.startswith("refs/heads/"))
        if not refs:
            checks.append((True, "remote is ready for a push", "empty, no commits yet"))
        elif refs.get("refs/heads/main") == git(repo, "rev-parse", "HEAD").stdout.strip() \
                and remote_fmt == local_fmt:
            checks.append((True, "remote is ready for a push", "already has this exact main"))
        else:
            seen = f"{len(branches)} branch(es): {', '.join(branches[:3])}" if branches \
                else f"{len(refs)} tag ref(s), no branches"
            checks.append((False, "remote is ready for a push",
                           f"{seen} - push to an unrelated history needs --force"))

    width = max(len(what) for _, what, _ in checks)
    failed = 0
    for ok, what, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {what.ljust(width)}  {detail}")
        failed += not ok
    print()

    if failed:
        print(f"{failed} check(s) failed - fix them before pushing.")
        if failed == 1 and refs.get("refs/heads/main"):
            print("  origin's main is a different history. If it holds only the README GitHub")
            print("  adds at creation, replace it: git push --force -u origin main")
        ready = False
    elif checks[-1][2].startswith("already has"):
        print("Branch up to date: origin already has this commit.")
        ready = True
    else:
        print("Ready: git push -u origin main")
        ready = True

    # A branch push leaves tags behind, and these tags are lightweight, so
    # --follow-tags would not send them either: name the second command.
    local_tags = dict(ln.split(" ", 1) for ln in
                      git(repo, "for-each-ref", "refs/tags",
                          "--format=%(refname:short) %(objectname)").stdout.splitlines()
                      if " " in ln)
    if local_tags and reachable:
        on_origin = {r.split("refs/tags/", 1)[1]: sha for r, sha in refs.items()
                     if r.startswith("refs/tags/")}
        missing = [t for t, sha in local_tags.items() if on_origin.get(t) != sha]
        if missing:
            print(f"Tags: {len(missing)} of {len(local_tags)} not on origin - a branch push sends "
                  f"none, so also run: git push origin --tags")
        else:
            print(f"Tags: all {len(local_tags)} already on origin")

    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
