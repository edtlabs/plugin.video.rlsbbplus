# plugin.video.releaseBB — maintenance fork

Source-code maintenance fork of the **ReleaseBB** Kodi video plugin (upstream:
Bugatsinho, v2.1.4), updated to run on current Kodi (tested on Kodi 21.2 Omega,
Android 64-bit).

This is a bug-fix fork, not a distribution channel. It does not operate a Kodi
repository catalog, does not host any media, and does not accept feature
requests. Install and update manually from the GitHub Releases page.

## Fixes included

### 1. "No sources" crash — `TypeError: 'NoneType' object is not callable`
The upstream plugin shipped a custom `Thread` class that assigned `self._target`
**before** calling `threading.Thread.__init__(self)`. The base constructor then
overwrote `_target` with `None`, so every link-tester thread crashed at spawn.
With *Test links* enabled, all results silently disappeared.

**Fix:** base-class `__init__` first, then set `_target`/`_args`.

### 2. Crash when the upstream site is unreachable
The HTTP layer passed the raw result of a failed network request straight into
`six.ensure_text()`, so every listing died with
`TypeError: not expecting type '<class 'NoneType'>'` whenever the upstream site
could not be reached.

**Fix:** the request layer retries once after a short delay and, if the site is
still unreachable, returns an empty result and logs the failure. The categories
listing shows a clear "site unreachable" message instead of raising.

### 3. Host link compatibility updates (v2.2.0–v2.2.3)
Routine compatibility updates for upstream changes in host link formats and
error handling. Implementation details are intentionally not documented here.

## Changelog (this fork)

- **2.2.3** — catalog-independent packaging fixes; source/forum metadata points
  to this fork
- **2.2.2** — error handlers log the real exception to kodi.log before showing
  the generic toast
- **2.2.1** — fix "Ooops! Something wrong!!" on Next Page (section param crash)
- **2.2.0** — trailer context-menu lookup (release name parsed locally, matched
  via the public TMDB website, played through the system's YouTube app or the
  official YouTube addon); background source tester; graceful handling when the
  upstream site is unreachable

## Deploying to an Android Kodi box

**`adb push` does not reliably truncate existing files on Android** — pushing a
shorter file over a longer one leaves a corrupt tail (Python then dies with
`IndentationError` at the end of the file). Deploy with a shell redirect instead:

```bash
adb connect <box>:5555
adb shell "cat > /sdcard/Android/data/org.xbmc.kodi/files/.kodi/addons/plugin.video.releaseBB/default.py" < default.py
adb shell md5sum /sdcard/Android/data/org.xbmc.kodi/files/.kodi/addons/plugin.video.releaseBB/default.py
md5sum default.py   # must match
```

## Credits

- Original plugin: **Bugatsinho** and @MrEntertainRepo (see `addon.xml`)
- Library modules derived from the Tulip routines by **Twilight0**
- Fixes in this tree: thread init ordering, unreachable-site handling,
  host-link compatibility

## License

This fork is distributed under the **GNU General Public License v3** (or, at
your option, any later version), matching the license declarations in the
upstream source headers — see `LICENSE`. The original plugin by Bugatsinho and
@MrEntertainRepo, and the Tulip library modules by Twilight0, remain the work
of their respective authors.

This repository contains source code only. It hosts no media, indexes no
content, and provides no catalog of any kind.
