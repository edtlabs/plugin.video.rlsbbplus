![RLSBB+ — a complete revision of ReleaseBB for Kodi](resources/art/v6/banner.png)

# RLSBB+ for Kodi

**A complete, modern revision of the ReleaseBB add-on — not just a rename.**

RLSBB+ keeps the ReleaseBB catalogue you know and rebuilds the parts that stopped
working: one-click AutoPlay that picks the best source and moves on when a mirror
fails, trailers that actually open, automatic subtitles, live-domain fallback when
the release site moves, and a scraper that lists every mirror the page posts.

Maintained by **Cybertr0n** · [edt-labs.xyz](https://edt-labs.xyz) ·
GPL-3.0-only · Kodi 19 and newer.

## Current version

**2.3.31** — fixes AutoPlay showing "AutoPlay: cancelled" and stopping after a
few dead sources: Kodi's error path calls `onPlayBackError` and then
`onPlayBackStopped`, and AutoPlay's own stop of a dead stream arrives as
`onPlayBackStopped` too; those stops no longer count as the user cancelling,
and skipping a playing source no longer ends the run. Built on 2.3.30, which
adds the Single File RAR backup fallback, with a buffering notice up to 25%
and a Yes/No resume prompt after a stop or crash, and fixes the resume Yes/No
dialogs on Kodi 19+; 2.3.29 added the optional gate resolver helper for
`protected.to/f-...` gate links and fixed free Uploady playback. The helper in
`tools/gate-resolver/` passes the Cloudflare check and solves the captcha so
the add-on can reach the real hoster link; set its address in
**Settings → General → Gate resolver URL**. Uploady free links now come
straight from the Uploady page.

## Why this is a complete revision

The original `plugin.video.releaseBB` had stopped moving while the release site
and Kodi both kept changing. This is not a new icon on the old code:
the scraper, AutoPlay, playback control, subtitles, trailers, artwork, update
path and key handling have all been rebuilt, and more than forty releases have
gone into it.

It is still honest about where it comes from. The code is a fork of
**Bugatsinho's `plugin.video.releaseBB`**, which is itself built on the work of
**@MrEntertainRepo**. Their credit, and the GPL-3.0-only licence, stay in place.

## What is new — in plain language

### One-click AutoPlay (no more picking links)

- **Choose AUTOPLAY once.** It fetches the release page, collects every mirror,
  and plays the best source it can find. If that source fails, it moves to the
  next one without asking.
- **Best quality first.** 1080p → 720p → everything else. A host that worked
  before can only win inside the same quality, so a remembered 480p mirror can
  never jump ahead of a 1080p one.
- **Remembers what worked.** The host that actually delivered a release is tried
  first the next time that release is opened.
- **Stops asking the same dead question.** A file Real-Debrid refuses (451) is
  remembered for 14 days, a dead host for 6 hours after 3 failures, a gone file
  for 24 hours, and a host whose free pass cannot work for 30 days.
- **Knows why a source failed.** A host that does not answer, a file that is gone
  from a working host, and a link that resolved to nothing are now three
  different failures, so one bad host cannot abandon a good release.
- **Shows every mirror.** Up to 1000 sources, including hosts the box has no
  resolver for — they are tried last instead of being hidden.
- **Skip anything you do not want.** Long-press a source → *Skip this source*;
  press the remote's menu button (or X) while a video plays; open *Skipped
  sources* to un-skip one or clear the list. Skips last 14 days and follow the
  URL, not its spelling.
- **STOP really stops.** 0 or STOP ends the whole run, even while a video is on
  screen, and holding 0 works too. The same episode does not start again when
  Kodi redraws the folder.
- **No replays.** A finished video ends instead of looping back to source 1.
- **Backup RAR as a last resort.** If every normal source fails, AutoPlay
  downloads the page's *Single File RAR: RAPiDGATOR Backup* through Real-Debrid
  and starts the video once 25% is downloaded. A buffering notification shows
  the progress to 25% until playback starts. The rest keeps downloading while
  you watch. If playback stops early or Kodi crashes, a Yes/No prompt offers to
  resume from the saved time. This needs the optional gate resolver for the
  backup link and a Real-Debrid account. It works with unencrypted RAR4 stored
  (uncompressed) single-video archives; other archive types are skipped.
- **Resume where you were.** A Yes/No prompt offers to continue an interrupted
  video from its exact time.
- **No freezes.** The old "loading forever after Back/STOP" and "Kodi freezes
  solid on STOP" bugs are fixed, and the progress dialog no longer leaves its
  corner text over the film.

### Mirrors, search and the site

- **Rebuilt for the current site.** The October 2026 redesign broke the old
  containers. The scraper now reads the links the site marks, the plain paragraph
  markup, the old wrappers, and the whole page as a last resort.
- **Post and comments.** It reads both the post body and the comment thread where
  most mirrors are posted: 167 sources on average across 49 real pages, up to 506
  on the busiest.
- **Every upload counts.** Several uploads of the same file to one host are no
  longer collapsed into one.
- **The site moves, the add-on follows.** A dedicated mirrors module picks a live
  domain (rlsbb.in, rlsbb.cc or rlsbb.to), remembers it for 6 hours, rejects
  parked pages, and builds every link on the domain that answered.
- **"Old" search results open.** They used to point at `old3.proxybb.com`, which
  no longer exists.
- **Deleted posts say so.** A removed release no longer shows the front page's
  links as if they were its sources.
- **Search finds TV again.** Episodes and season packs were filtered out because
  they carry no IMDb link; any real video release is kept now, and a search with
  no hits says "no results" instead of showing an empty folder.
- **No poisoned cache.** A page is cached only when it really contains the
  requested release; a thin or wrong page is rejected and refetched.
- **Fast, bounded checks.** Link checks run 12 at a time and stop after 20
  seconds; a resolve gives up after 25 seconds; a cancel is checked every quarter
  second.
- **Plots for TV and film.** TV episodes get their description again, and a
  release opened without one gets it from its page.

### Trailers

- **Trailers work.** The release page's own Trailer link is used first, so
  playback no longer depends on TMDB being reachable from the box.
- **Any SmartTube build.** RLSBB+ finds the SmartTube that is actually installed
  (Tech, stable, beta or an older app id) instead of launching the stock app that
  is not there.
- **Fallback built in.** With no SmartTube, trailers open through the YouTube
  add-on. A setting lets you force a specific app id.

### Subtitles

- **Subtitles from the release itself.** The page's Subtitles link (`sub.rar`) is
  pulled through Real-Debrid, unpacked with the bundled unrar, and the file that
  matches the playing release is loaded automatically.
- **OpenSubtitles as backup.** If the release has no site subtitle, the best
  OpenSubtitles match is fetched in the background.
- **Login kept alive.** An expired Real-Debrid token is renewed instead of
  failing with `bad_token`, and the renewed token is shared with playback.
- **The right episode, every time.** Season/episode and resolution must agree; a
  different title, a different episode, and the previous video's subtitle are all
  refused.
- **No adverts.** The one-line OpenSubtitles "VIP" placeholder is rejected
  instead of being attached over a working subtitle.
- **Housekeeping.** Site subtitles older than 7 days are cleaned up
  automatically.

### Look, feel and identity

- **RLSBB+, not a skin.** New name, new add-on id, and it installs beside the old
  ReleaseBB instead of overwriting it.
- **Nothing is lost.** First run copies settings, skipped sources, source memory
  and the small databases. Saved Kodi Favourites are rewritten to the new id.
- **EDT Labs artwork.** New icon, fanart, banner, clear logo and every menu icon,
  served from new paths so Kodi cannot keep showing its saved copies of the old
  images.
- **Its own News & Updates window.** RLSBB+ notes read from its own add-on file,
  links to EDT Labs, Real-Debrid, the update feed, the issue tracker and the
  source, a Donate (ETH) button with a scannable QR drawn offline, and a Report a
  bug entry. No upstream Telegram or support chat.
- **The 0 key fixed properly.** The binding now exists in every Kodi window that
  shadows it, and the add-on reloads keymaps itself, so no restart is needed.

### Updates

- **Keeps itself current.** From 2.3.9 the service updates RLSBB+ from its own
  repository, and only while nothing is playing.
- **Zip installs join in.** A box installed from a zip is switched to repository
  updates automatically.
- **Never mid-video.** An update no longer restarts the service into the film,
  reloads its subtitles, or pops a dialog.
- **One switch.** TOOLS → *Keep RLSBB+ updating automatically*.

## Screenshots

| News & Updates | Donate (ETH) |
| --- | --- |
| ![RLSBB+ News and Updates window](docs/screenshots/news-updates.jpg) | ![RLSBB+ Donate window with a scannable QR code](docs/screenshots/donate-eth.jpg) |

## Every release, in short

| Version | What changed |
| --- | --- |
| 2.2.0 | First rebuild: thread and empty-page crashes fixed, source resolver integrated, AutoPlay entry and trailer menu added |
| 2.2.1 | Next Page crash fixed |
| 2.2.2 | Verified on Kodi 21.2; Cloudflare retries, RSS fallback, 48-hour release cache, lazy ResolveURL import |
| 2.2.3 | Source and forum metadata, catalogue tooling |
| 2.2.4 | Background auto-subtitles, play-error popup fixed, AutoPlay cancel on 0/STOP, junk links filtered |
| 2.2.5 | Site subtitles from the release's own `sub.rar` |
| 2.2.6 | Seven-day subtitle cache cleanup |
| 2.2.7 | Cancel works during "Fetching sources" |
| 2.2.8 | 25-second resolve timeout, dead-source give-up, honest "no playable source" |
| 2.2.9 | AUTOPLAY-as-folder wedge fixed |
| 2.2.10 | Busy-dialog regression fixed |
| 2.2.11 | Parallel page fetch, cache reuse, 180-second fetch cap |
| 2.2.12 | Per-release source memory |
| 2.2.13 | Stops at the end; "resume from HH:MM:SS?" prompt; two settings |
| 2.2.14 | Crash from two concurrent busy dialogs fixed |
| 2.2.15 | Fallback for the site's new markup |
| 2.2.16 | Marked host links (superseded by 2.2.17) |
| 2.2.17 | Full post + comment scraper, resolver host detection, mirror de-duplication |
| 2.2.18 | No replay: playlist cleared and a done marker written |
| 2.2.19 | Article page only; RSS summary no longer poisons the cache |
| 2.2.20 | Real-Debrid two-pass resolve, so free resolvers get a turn |
| 2.2.21 | All links visible, unresolvable hosts tried last, stop latches |
| 2.2.22 | Quality order restored; reachability only breaks ties |
| 2.2.23 | Skip-source list (three ways), comment-box gate fixed, 1000-source cap |
| 2.2.24 | Freeze on STOP fixed (threaded playlist clear, dialog race) |
| 2.2.25 | Remote menu button skips the current source |
| 2.2.26 | Corner text cleared during playback; site-subtitle page fixed |
| 2.2.27 | TV plots parsed; trailers taken from the site's own link |
| 2.2.28 | 0/STOP keymap fixed in every window, with live reload |
| 2.3.0 | Renamed to RLSBB+ with its own add-on id; profile and settings carried over |
| 2.3.1 | Kodi directory-exists quirk fixed; subtitle cache sweep works |
| 2.3.2 | Legacy Favourites migrated; `SameFileError` fixed |
| 2.3.3 | Every distinct upload listed; subtitle isolation; image answers refused; bounded link check |
| 2.3.4 | Long-press 0 also stops |
| 2.3.5 | Real-Debrid token renewed for site subtitles |
| 2.3.6 | STOP no longer restarts the episode |
| 2.3.7 | Import-lock freeze after Back/STOP fixed |
| 2.3.8 | New EDT Labs artwork for the add-on and every menu |
| 2.3.9 | Idle-only automatic updates from the RLSBB+ Repository |
| 2.3.10 | Artwork moved to fresh paths so Kodi shows it immediately |
| 2.3.11 | Installed SmartTube detected for trailers |
| 2.3.12 | Search finds TV again; deleted releases say so; subtitle advert guard restored |
| 2.3.13 | One mirrors module with live-domain fallback for every screen |
| 2.3.14 | "Old" search results open on the live domain |
| 2.3.15 | "Report a bug" entry on the main menu |
| 2.3.16 | News & Updates and Donate (ETH) windows with an offline QR; AutoPlay failure memory for 451 links, dead hosts, gone files and hosts with no free route; GitHub issue and source links |
| 2.3.17 | "Report a bug" is GitHub-only: the email offer is gone and issues are the support channel |
| 2.3.18 | Remembered links are tried last, not dropped: no more 46-48% start or "no sources"; a missing free resolver no longer marks a host dead |
| 2.3.19 | Dead-streak stop still cuts a bad fresh list short and jumps to the remembered links; malformed sources are logged |
| 2.3.20 | Continue point survives a restart: the next play of the release asks Yes/No to continue from where it stopped |
| 2.3.21 | The continue offer cannot match a lookalike release, and never stacks on AutoPlay's dialog |
| 2.3.22 | New shield artwork: icon, fanart, banner and clear logo |
| 2.3.23 | Clear logo saved with a transparent background |
| 2.3.24 | Flat shield-style menu icons for every entry |
| 2.3.25 | Sharper Movies and EZTV icons; all artwork in one folder |
| 2.3.26 | Fanart pairs the RLSBB+ shield with the EDT Labs crest |
| 2.3.27 | Sharper EDT Labs badge: clean ring, smooth glow |
| 2.3.28 | Retired helper add-on removed from update bookkeeping |
| 2.3.29 | Optional gate resolver for `protected.to/f-...` gate links; Uploady free streams taken from the Uploady page |
| 2.3.30 | Single File RAR backup at 25% buffered when all normal sources fail; buffering notice up to 25%; Yes/No resume after stop or crash; Kodi 19+ resume dialogs fixed |
| 2.3.31 | AutoPlay no longer shows "AutoPlay: cancelled" after a dead source; failed streams and own stops do not count as a user cancel; skipping a source no longer ends the run |

## Install

1. Open <https://edt-labs.xyz/kodi/> on the device and download the RLSBB+
   Repository zip shown there (or add that address as a file source in Kodi's
   **File manager**).
2. In Kodi, open **Settings → Add-ons → Install from zip file**, choose that
   repository zip, then open **Add-ons → Install from repository → RLSBB+
   Repository → Video add-ons → RLSBB+**.
3. A Real-Debrid, Premiumize or AllDebrid account unlocks the premium mirrors.
   Free links work too.

From 2.3.9 the add-on keeps itself updated from that repository, only while
nothing is playing.

## Gate links

Some `protected.to` links are wrappers: a Cloudflare check and a captcha hide
the real hoster page. The add-on cannot pass that check from Kodi. The optional
helper in [`tools/gate-resolver/`](tools/gate-resolver/README.md) runs on a
computer you control, with real Chrome, over your own LAN or Tailscale. It does
not use the author's machine. Other sources do not need it. From a source
checkout of this repository:

    cd tools/gate-resolver
    ./setup.sh
    ./run.sh

Set **Add-ons → RLSBB+ → Settings → General → Gate resolver URL** to the
address `run.sh` prints, for example `http://100.64.0.10:8790`. Leave it empty
to keep the plain behaviour: gate links then fail, and everything else works as
before.

## Compatibility

- Kodi 19 or newer. Verified on **Kodi 21.2 Omega**, Android 13, arm64-v8a,
  Python 3.11.
- Kodi 22 ships Python 3.14. The `script.module.t0mm0.common` copy on the test box
  has a guarded `import cgi` patch for it; re-apply that patch if the module is
  reinstalled. Kodi 22 itself has not been fully tested.

## Credits and licence

- Original add-on: **Bugatsinho's `plugin.video.releaseBB`**
  (<https://github.com/bugatsinho/bugatsinho.github.io/tree/master/plugin.video.releaseBB>),
  built on the work of **@MrEntertainRepo**. This revision started from upstream
  2.1.2 and keeps every original credit.
- **Licence: GPL-3.0-only.** `LICENSE` is upstream's licence file, copied verbatim (sha256 `3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986`).
- Not affiliated with, endorsed by or supported by Bugatsinho, Team Kodi, RLSBB,
  Real-Debrid or any hoster. Please do not ask upstream for help with this
  revision.
- Not in Kodi's official add-on repository.

## Report a bug

Open an issue at
<https://github.com/edtlabs/plugin.video.rlsbbplus/issues/new> and say
which device and version you use, what you did, and what happened. A log or
screenshot helps.

Please keep serial numbers, account names and IP addresses out of an issue —
GitHub issues are public. If a report needs them, open the issue without those
details and say so.
