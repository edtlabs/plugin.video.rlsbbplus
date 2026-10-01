# plugin.video.releaseBB

Personal, **private** working copy of the ReleaseBB video addon for Kodi.
This repo is the source of truth; the box (Test-Box, Kodi 21.2 Omega) is kept
in sync from it manually — there is **no public auto-update repository** (the
old `repository.releasebb` GitHub Pages catalog was taken down on purpose and
both repository addons are disabled inside Kodi).

## Current version

**2.2.2** — verified on Kodi 21.2 Omega, Android 13, arm64-v8a, Python 3.11.

Key changes vs upstream 2.1.2 (see `changelog.txt` for details):

- `cloudflare_mode()` retry wrapper with longer timeouts — fixes listings
  dying when `post.rlsbb.in` returns 502 or responds slowly
- RSS fallback (`links_from_feed()`): full post bodies are parsed from the
  feed's `content:encoded` when site pages fail
- 48-hour on-disk release cache in
  `userdata/addon_data/plugin.video.releaseBB/release-cache/` — cached
  releases open in ~5 s
- resolveurl import deferred until a link is actually resolved

## Installing / updating on the box

No repo addons are used. Install a zip manually:

```bash
# package from this directory (from the repo root):
zip -r plugin.video.releaseBB-2.2.2.zip plugin.video.releaseBB \
    -x "*/__pycache__/*" "*.pyc"

adb push plugin.video.releaseBB-2.2.2.zip /data/local/tmp/
adb shell "mv /data/local/tmp/plugin.video.releaseBB-2.2.2.zip \
    /sdcard/Android/data/org.xbmc.kodi/files/.kodi/"
# then in Kodi: Add-ons > Install from zip file
```

Or push files directly (needs `adb root`, then `chown -R 10108:1078` and
`chmod` on the addon dir, then `adb unroot` — and re-establish
`adb forward tcp:8080 tcp:8080` afterwards).

## Notes for a future Kodi 22 upgrade

Kodi 22 ships Python 3.14, where `script.module.t0mm0.common` dies on
`import cgi` (removed in 3.14). The box copy of
`script.module.t0mm0.common/lib/t0mm0/common/addon.py` is already patched
with a guarded import (backward-safe). Re-apply that patch after any Kodi 22
install if you ever reinstall the module.
