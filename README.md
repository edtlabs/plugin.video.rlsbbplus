# RLSBB+ (plugin.video.rlsbbplus)

A **private fork** of the ReleaseBB video add-on for Kodi: the legacy
`plugin.video.releaseBB` line, carried forward.

## Fork notice

- Upstream is [Bugatsinho's plugin.video.releaseBB]
  (https://github.com/bugatsinho/bugatsinho.github.io/tree/master/plugin.video.releaseBB),
  which is itself built on the work of **@MrEntertainRepo** (upstream's own
  credit). This fork started from upstream **2.1.2**.
- **All original authorship and credit stay with them.** The fork exists only
  because the legacy add-on stopped moving: upstream's last commit in that
  directory is **2.1.4, 28 December 2025**, and the site plus Kodi both changed
  underneath it. The same author later shipped a rewrite, `plugin.video.rlsbb`
  ("RLSBB Reborn"), which is a separate add-on — not a continuation of this one.
- **Not affiliated with, endorsed by, or supported by Bugatsinho or Team Kodi.**
  Do not ask upstream for help with this fork.
- **Licence: GPL-3.0-only** — `LICENSE` is upstream's licence file, copied
  verbatim (sha256 `3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986`).
  Changes made by this fork are listed in `changelog.txt`, newest first.
- Not in Kodi's official add-on repository, and it cannot be: Kodi's
  banned-add-ons list covers this add-on line (`kodi.wiki/view/Official:Forum_rules/Banned_add-ons`).

This repo is the source of truth; the box (Test-Box, Kodi 21.2 Omega) is kept
in sync from it manually — there is **no public auto-update repository** (the
old `repository.releasebb` GitHub Pages catalog was taken down on purpose and
both repository addons are disabled inside Kodi).

## Current version

**2.3.15** — "Report a bug" on the main menu shows the issue tracker URL; 2.3.14: search results marked "old" open on the live domain instead of dead old3.proxybb.com; 2.3.13: browsing and search use a live rlsbb domain when the configured one is down; 2.3.12: trailers detect the installed SmartTube app (SmartTube-Tech or stock); 2.3.10: artwork served from resources/art (fresh paths, no stale Kodi thumbnails); 2.3.9: idle-only auto-updates from the RLSBB+ Repository (see changelog.txt); playback code as verified in 2.3.7 on Kodi 21.2 Omega, Android 13, arm64-v8a, Python 3.11. 2.3.12: search no longer hides TV episodes (the result filter required an IMDb link, which episodes never carry), a deleted post says the release is gone instead of listing the front page's links, and the OpenSubtitles advert guard is back in service.py after the 26-11 releases replaced it. 2.3.13: `resources/lib/modules/mirrors.py` picks the domain once for the whole add-on - categories, listings, release pages and search all ask the domain that last answered and fall back to rlsbb.in/rlsbb.cc/rlsbb.to when it stops answering - and every link is built on that domain. 2.3.14: results the site marks "old" are linked on that domain too; they used to be sent to old3.proxybb.com, which does not resolve.
2.3.0 was the rename release: the add-on is `plugin.video.rlsbbplus` now, and the
first run copies the old add-on's settings, skip list and source memory across
(see "Installing / updating on the box"). 2.3.1 fixed that carry-over, which
never ran on the real box because Kodi's `xbmcvfs.exists()` answers `False` for
a directory passed without a trailing slash — the same quirk had silently
disabled the subtitle-cache sweep. Every directory test now goes through
`control.vfs_isdir()` / `service._isdir()`. 2.3.2 also automatically migrates
saved Kodi Favourites (`userdata/favourites.xml`) from `plugin.video.releaseBB`
to `plugin.video.rlsbbplus` so favourites saved before the rename keep working
after the old add-on is removed, and fixes a `SameFileError` in `sitesubs.py`
when an archive extracts a clean subtitle filename directly into the cache root.
2.3.3 lists every distinct upload a release posts (several uploads of one file
to the same host used to collapse into one), never attaches a subtitle from a
different title or from an earlier video's archive, and bounds the link check.
2.3.4 makes holding 0 stop a scan instead of restarting it. 2.3.5 renews an
expired Real-Debrid token for site subtitles instead of failing with bad_token.
2.3.6 makes STOP stop: Kodi re-opening the AUTOPLAY folder after playback no
longer starts the episode over. 2.3.7 stops Kodi freezing on "loading" after
Back or STOP during AutoPlay (a kill mid-import left Python locked).

`addon.xml` is the single source of truth for the version. This line is kept in
sync by `check_version_sync.py`; see "Keeping the version honest" below.

Key changes vs upstream 2.1.2 (see `changelog.txt` for the per-release detail):

- Site-proof scraper: release links are validated by whether they yield a
  **playable** source, trying the markup the site uses now (`class="host-<name>"`,
  plain `<p>` tags), then the old `div.postContent` / `div.content` wrappers, then
  the whole page — the site redesign of October 2026 broke the old containers
- No poisoned cache: dead release URLs answer with the site homepage, which used
  to be cached under the release and made it look empty forever; nothing is
  cached unless the page yields sources that match the requested release
- AutoPlay: per-release source memory (`source_memory.json`), a 25 s per-resolve
  timeout, cancel on 0/STOP, tracebacks on failure, and a 12-dead-source
  give-up instead of grinding the list. Sources are tried 1080p → 720p → the
  rest, with host reachability only breaking ties inside one quality band
- **Skipping a source you do not want** — three ways, all sharing one
  remembered list in `skipped_sources.json`:
  - long-press a source in a release listing → **Skip this source**; AutoPlay
    never offers it again
  - press **X** while AutoPlay is playing to skip the source on screen and
    carry on with the next mirror (**0** still stops the whole run)
  - **Skipped sources (un-skip one)** in the same context menu lists everything
    skipped, each with an Un-skip action, plus "clear the whole skip list"

  Skips last 14 days and are matched on a normalised URL (scheme, `?query` and
  a `.html` suffix are ignored), so a mirror cannot reappear under a different
  spelling.
- Playback that ends stops instead of replaying, with a Yes/No
  "resume from HH:MM:SS?" prompt (both can be switched off in settings)
- Auto-subtitles: site subtitles via Real-Debrid with a bundled unrar, falling
  back to OpenSubtitles; background service loads the best match on playback start
- Subtitle cache housekeeping: SRTs older than 7 days are removed at service
  start and every 6 hours
- 48-hour on-disk release cache in
  `userdata/addon_data/plugin.video.rlsbbplus/release-cache/` — cached
  releases open in ~5 s
- The **0/STOP key** really stops AutoPlay and the stream it is playing. Kodi's
  own keymaps map `<zero>` to `Number0` inside `<FullscreenVideo>` and a window
  section beats `<global>`, so the add-on now repeats its binding in every
  window Kodi shadows, and reloads keymaps itself (`ReloadKeymaps`) so a fixed
  mapping no longer waits for a Kodi restart
- `cloudflare_mode()` retry wrapper with longer timeouts — fixes listings
  dying when `post.rlsbb.in` returns 502 or responds slowly
- resolveurl import deferred until a link is actually resolved

## Installing / updating on the box

Normal updates now come from the **RLSBB+ Repository** (`repository.rlsbbplus`, served from this repo's `feed` branch): from 2.3.9 the service keeps the box on it and installs updates only while nothing is playing. A device that runs 2.3.9 once also gets switched over if it was installed from a zip.

For a first install, or to test a build before publishing, install a zip:

```bash
# run from kodi-debug/ (the add-on directory lives inside it - Kodi's "install
# from zip" needs exactly one top-level directory named after the add-on id).
# The version comes from addon.xml, never from a typed-in number. Note the
# `<addon` anchor: a bare search for version= matches the <?xml version="1.0"?>
# declaration and yields 1.0.
VERSION=$(sed -n 's/.*<addon[^>]*version="\([^"]*\)".*/\1/p' plugin.video.rlsbbplus/addon.xml)
zip -r plugin.video.rlsbbplus-$VERSION.zip plugin.video.rlsbbplus \
    -x "*/__pycache__/*" "*.pyc" "plugin.video.rlsbbplus/tools/*"

adb push plugin.video.rlsbbplus-$VERSION.zip /data/local/tmp/
adb shell "mv /data/local/tmp/plugin.video.rlsbbplus-$VERSION.zip \
    /sdcard/Android/data/org.xbmc.kodi/files/.kodi/"
# then in Kodi: Add-ons > Install from zip file (then restart Kodi once)
```

`python3 tools/deploy_box.py --show-adb` does the packaging half of that for
you (both this add-on and `script.rbbtrigger`) and prints the adb lines.

**The rename needs a zip install, not a file copy.** A *renamed* add-on is a new
add-on directory, and the box's add-on directories are app-owned `drwxr-s---`,
so `adb push` cannot create it. For an *existing* install, pushing files
individually does work, with two rules learned the hard way: truncate first
(`adb shell ": > <file>"`), because the box's FUSE path does not truncate on
overwrite and a shorter file keeps a stale tail, and then verify with `md5sum`
on both sides.

First run after the rename: the add-on copies `settings.xml`, the skip list and
`source_memory.json` from `addon_data/plugin.video.releaseBB/` into its own
profile once (the release and subtitle caches are rebuilt, not copied). Restart
Kodi after installing so the service starts with the new id.

## Keeping the version honest

```bash
python3 check_version_sync.py
```

It compares `addon.xml` against the README headline and the newest
`changelog.txt` entry, fails if a version has been typed into a zip filename in
the README, and fails if any `changelog.txt` header has no entries under it (the
stray duplicated headers that used to sit above 2.2.13, 2.2.14 and 2.2.15). A
version may appear twice only when both entries carry their own bullets — upstream
really did ship `2.0.3.1` twice. Run it before committing a version bump; it is
what would have caught the README sitting at 2.2.2 for fourteen releases.

Order of a bump: change `addon.xml`, add the `changelog.txt` entry, update the
README headline, then run the check.

### It runs automatically

`tools/git-hooks/pre-commit` runs the check on every commit, but only when
`addon.xml`, `README.md` or `changelog.txt` is staged — code-only commits are
untouched. It checks the **staged** copies, not the working tree, so a file you
edited again after staging cannot slip a stale version in.

It is versioned in the repo and activated with `core.hooksPath`, which is a local
setting, so a fresh clone needs one command:

```bash
sh tools/git-hooks/install.sh      # idempotent
```

Bypass when you mean it: `git commit --no-verify`, or
`SKIP_VERSION_CHECK=1 git commit ...` (which says so in the output).

## Notes for a future Kodi 22 upgrade

Kodi 22 ships Python 3.14, where `script.module.t0mm0.common` dies on
`import cgi` (removed in 3.14). The box copy of
`script.module.t0mm0.common/lib/t0mm0/common/addon.py` is already patched
with a guarded import (backward-safe). Re-apply that patch after any Kodi 22
install if you ever reinstall the module.

## Report a bug

Found a problem with the RLSBB+ Kodi add-on? Open an issue at
<https://git.edt-labs.xyz/cybertr0n/plugin.video.rlsbbplus/issues/new> (free account on git.edt-labs.xyz).
Say what device and version you have, what you did, and what happened; a screenshot or log helps.
No account? Email noreply@example.invalid.

**Security problem, or a report with private details** (serial numbers, account names, IP addresses)? Don't post it as an issue, since issues are visible to other users: email noreply@example.invalid instead.

