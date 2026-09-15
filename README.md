# plugin.video.releaseBB — fixed & enhanced

Community-maintained fix release of the **ReleaseBB** Kodi video plugin (upstream:
Bugatsinho, v2.1.4), repaired for current Kodi (tested on Kodi 21.2 Omega, Android
64-bit) and extended with an autoplay source-testing mode.

## What was fixed

### 1. "No sources" crash — `TypeError: 'NoneType' object is not callable`
The plugin shipped a custom `Thread` class that assigned `self._target` **before**
calling `threading.Thread.__init__(self)`. The base constructor then overwrote
`_target` with `None`, so every link-tester thread crashed at spawn. With
*Test links* enabled, all scrape results silently disappeared.

**Fix:** base-class `__init__` first, then set `_target`/`_args`.

### 2. Crash when the site is unreachable — `six.ensure_text(None)`
`cloudflare_mode()` passed the raw result of the HTTP fetch straight into
`six.ensure_text()`. If the network request fails, the fetch returns `None` and
every Movies/TV listing died with
`TypeError: not expecting type '<class 'NoneType'>'`.

**Fix:** `cloudflare_mode()` now retries once after a short delay and, if the
site is still unreachable, returns an empty string and logs the failure. The
categories listing shows a clear "site unreachable" message instead of raising.

### 3. filespayouts.com support
rlsbb.in serves most playable links through **filespayouts.com** (SibSoft
XFileSharing). The plugin resolves these links through a runtime-registered
resolver class (Android scoped storage denies *creating new* files in
`script.module.resolveurl`'s plugin directory, so no separate plugin file is
shipped). Implementation details are intentionally not documented here.



## AUTOPLAY mode

Every sources list has a **`> AUTOPLAY - try each source until one plays`** entry:

- scrapes all host links from the release page and sorts them
  by resolution
- resolves each source in turn, skipping dead links automatically
- stops skipping once playback starts; pressing *stop* skips to the next source
- watching past 2 minutes, letting a file end, or two rapid stops ends autoplay
- runs in the background after finalizing the directory listing, so Kodi's busy
  spinner never stays on screen during playback
- refuses to start if something is already playing (living-room safe)

## Trailer context menu (v2.2.0)

Long-press (context menu) on any movie/TV item shows a green **Trailer** action.
It plays the trailer without leaving your flow:

1. The release name is parsed locally: `Some.Name.2024.1080p.Group` →
   *"Some Name" (2024)*; TV detection via `S01E01` markers picks the TMDB
   *tv* search instead of *movie*.
2. The matching TMDB entry is found via the public TMDB **website** search
   (no API key needed), preferring the result whose year matches.
3. The entry's `/videos` page is scanned for YouTube video IDs, ranked by
   *official* > *trailer* > *4K/1080* labels.
4. Playback: by default through the **SmartTube** Android app
   (`StartAndroidActivity` with a `VIEW` intent on the watch URL —
   up to 4K; return to Kodi with the home/back button). Optionally the
   official **YouTube addon** can play in-Kodi instead (addon settings →
   *Trailer player*).

Note: Kodi cannot remove its **native** context items (Play next, Queue,
Favorites...), but addon-provided items always render above the native ones,
so *Trailer* sits at the very top of the menu.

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
- Fixes in this tree: thread init ordering, unreachable-site handling,
  filespayouts resolver, autoplay engine

## Disclaimer

All content is hosted on third-party sites. This plugin hosts nothing. See the
disclaimer in `addon.xml`.
