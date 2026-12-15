# -*- coding: utf-8 -*-
# RLSBB+ background service (rewritten 2026-10-01):
#  1. Auto-subtitles: when playback starts, search OpenSubtitles (hash for
#     local files, title/season/episode fallback for http streams) and load
#     the best match automatically via Player.setSubtitles(). Uses anonymous
#     login first, then the credentials stored in the
#     service.subtitles.opensubtitles addon settings.
#  2. Keymap self-install: maps the '0' key to RunPlugin(autoplay_cancel) so
#     AutoPlay can always be cancelled, even before anything starts playing.
#     The mapping lives in resources/lib/modules/control.py (KEYMAP) and is
#     refreshed (and reloaded live) here and by default.py, so a fixed mapping
#     does not have to wait for the next Kodi restart.
#  3. AutoPlay cancel: the autoplay_cancel plugin route writes a flag file
#     that the running AutoPlay loop polls every 0.5 s.
#  4. Updates (2.3.9): keeps RLSBB+ updating from repository.rlsbbplus, and
#     only while nothing is playing - see resources/lib/modules/autoupdate.py.
#     If an update restarts this service mid-video, the video already
#     playing is adopted as-is (no subtitle reload, no popup).

import os
import re
import shutil
import time
import base64
import gzip
import json
import threading

import xbmc
import xbmcvfs
import xbmcaddon
import xbmcgui

ADDON = xbmcaddon.Addon('plugin.video.rlsbbplus')
ADDON_ID = ADDON.getAddonInfo('id')
DATA_PATH = xbmcvfs.translatePath(ADDON.getAddonInfo('profile'))
NAME = 'RLSBB+'

def log(msg, level=xbmc.LOGINFO):
    xbmc.log('%s [service]: %s' % (NAME, msg), level)


def _isdir(path):
    """True when a directory exists (Kodi's exists() needs the trailing slash).

    `xbmcvfs.exists()` reports False for a directory passed without a trailing
    slash, even one that is plainly there. Here that meant the subtitle-cache
    sweep never ran at all: `if not xbmcvfs.exists(d): return 0` returned on
    every call. Same helper as control.vfs_isdir(), kept local because the
    service should not depend on an import that can fail.
    """
    try:
        if xbmcvfs.exists(str(path).rstrip('/') + '/'):
            return True
    except Exception:
        pass
    try:
        return os.path.isdir(path)
    except Exception:
        return False


def _ensure_keymap():
    """Install/refresh the keymap and make it live (see control.ensure_keymap()).

    The content lives in control.py: default.py refreshes the same file on
    every plugin open, and a keymap that is merely present but stale looks
    installed while doing nothing - which is how the 0 key stayed broken for a
    week (a window section in Kodi's own keymaps shadowed the global mapping;
    see the comment block above KEYMAP in control.py).
    """
    try:
        from resources.lib.modules import control
        if control.ensure_keymap():
            log('keymap written and reloaded live (0 = stop)')
    except Exception as e:
        log('keymap install failed: %s' % e, xbmc.LOGWARNING)


# ---------------------------------------------------------------------------
# OpenSubtitles XML-RPC helper
# ---------------------------------------------------------------------------

class OpenSubs(object):
    SERVER = 'https://api.opensubtitles.org/xml-rpc'
    UA = 'SubLoader v2.2'

    def __init__(self):
        self.token = None

    def _call(self, method, *args):
        from xmlrpc.client import ServerProxy
        server = ServerProxy(self.SERVER, allow_none=True)
        return getattr(server, method)(*args)

    def login(self, user='', password=''):
        try:
            r = self._call('LogIn', user or '', password or '', 'en', self.UA)
            if r and r.get('status') == '200 OK':
                self.token = r.get('token')
                return True
            log('OS login failed: %s' % (r and r.get('status')))
        except Exception as e:
            log('OS login error: %s' % e, xbmc.LOGWARNING)
        return False

    def search(self, params):
        try:
            r = self._call('SearchSubtitles', self.token, [params])
            if r and r.get('status') == '200 OK' and r.get('data'):
                return r['data']
        except Exception as e:
            log('OS search error: %s' % e, xbmc.LOGWARNING)
        return []

    def download(self, sub_id):
        try:
            r = self._call('DownloadSubtitles', self.token, [sub_id])
            if r and r.get('status') == '200 OK' and r.get('data'):
                raw = base64.b64decode(r['data'][0]['data'])
                try:
                    return gzip.decompress(raw)
                except Exception:
                    return raw
        except Exception as e:
            log('OS download error: %s' % e, xbmc.LOGWARNING)
        return None


def _os_hash(path):
    """OpenSubtitles chunked hash for a local file; None if not possible."""
    try:
        if not xbmcvfs.exists(path):
            return None
        f = xbmcvfs.File(path, 'rb')
        chunk = f.read(65536)
        f.seek(-65536, 2)
        chunk += f.read(65536)
        f.close()
        import struct
        ints = struct.unpack('<%dQ' % (len(chunk) // 8), chunk)
        return '%016x' % (sum(ints) & 0xFFFFFFFFFFFFFFFF)
    except Exception:
        return None


def _safe_name(title):
    try:
        return re.sub(r'[^A-Za-z0-9_.-]+', '_', title or 'stream')[:60]
    except Exception:
        return 'stream'


def _best(hits):
    """Pick the best hit: highest score, preferring non-hearing-impaired."""
    if not hits:
        return None

    def key(h):
        try:
            return (-int(h.get('Score') or 0),
                    0 if h.get('HearingImpaired') == '0' else 1)
        except Exception:
            return (0, 0)

    return sorted(hits, key=key)[0]


def _get_creds():
    try:
        osa = xbmcaddon.Addon('service.subtitles.opensubtitles')
        return osa.getSetting('OSuser') or '', osa.getSetting('OSpass') or ''
    except Exception:
        return '', ''


def _subs_dir():
    d = os.path.join(DATA_PATH, 'subtitles')
    if not _isdir(d):
        try:
            xbmcvfs.mkdirs(d)
        except Exception:
            pass
    return d


SUBS_MAX_AGE_S = 7 * 24 * 3600   # site SRTs older than 7 days are stale
CLEANUP_INTERVAL_S = 6 * 3600    # sweep the cache six-hourly


def cleanup_subtitles_cache(max_age_s=SUBS_MAX_AGE_S):
    """Delete files in the subtitle cache older than max_age_s so the folder
    can never grow unbounded. Returns the number of files removed."""
    removed = 0
    try:
        d = _subs_dir()
        if not _isdir(d):
            return 0
        now = time.time()
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
                if name.startswith('extract-') and os.path.isdir(p):
                    # a per-archive extraction dir sitesubs normally removes
                    # itself; one left behind (Kodi killed the script) is junk
                    if now - os.path.getmtime(p) > 3600:
                        shutil.rmtree(p, ignore_errors=True)
                        removed += 1
                    continue
                if not os.path.isfile(p):
                    continue
                if now - os.path.getmtime(p) > max_age_s:
                    os.remove(p)
                    removed += 1
            except OSError:
                continue
        if removed:
            log('subtitle cache cleanup: removed %d file(s) older than %d days'
                % (removed, max_age_s // 86400))
    except Exception as e:
        log('subtitle cache cleanup failed: %s' % e, xbmc.LOGWARNING)
    return removed


def _name_from_url(url):
    """Last URL path segment, cleaned up — fallback display/search name for
    streams where the player tags are empty."""
    try:
        seg = url.split('?')[0].rstrip('/').split('/')[-1]
        seg = re.sub(r'\.(mkv|mp4|m4v|avi|ts|webm|html?)$', '', seg, flags=re.I)
        seg = seg.replace('.', ' ').replace('%20', ' ').replace('_', ' ').strip()
        seg = re.sub(r'\s+', ' ', seg)
        return seg or ''
    except Exception:
        return ''


def _autoplay_release_page():
    """The release page URL AutoPlay is currently walking, or ''.

    sitesubs used to rebuild the release-page slug from the stream file
    name, but the site slugs release titles differently than file names
    (long titles get abbreviated), so the rebuilt slug 404'd and the
    Subtitles link was never found. AutoPlay writes the page it is actually
    walking to autoplay_release; that page is the ground truth.
    """
    try:
        p = os.path.join(DATA_PATH, 'autoplay_release')
        if os.path.exists(p):
            with open(p) as f:
                line = (f.read().strip().splitlines() or [''])[0]
        else:
            line = ''
    except Exception:
        return ''
    if line.startswith(('http://', 'https://')):
        return line
    return ''


_AD_MARKERS = ('osdb.link', 'vip member')


def _looks_like_subtitle(data):
    """Is this a real subtitle file, or OpenSubtitles' advert placeholder?

    An anonymous DownloadSubtitles comes back as a one-cue SRT holding only
    "Become OpenSubtitles.org VIP Member ...". Nothing used to check it, so the
    advert was written to the cache and handed to setSubtitles, replacing a
    working subtitle (The Odyssey, 2026-11-15: the real site subtitle was
    swapped for the advert a few minutes into playback). A real file carries
    hundreds of cue timestamps; the advert carries one spanning four hours.
    """
    try:
        text = data.decode('utf-8', 'replace') if isinstance(data, bytes) else (data or '')
    except Exception:
        return False
    low = text.lower()
    if any(m in low for m in _AD_MARKERS):
        return False
    if text.count('-->') >= 5:          # srt
        return True
    return sum(1 for line in text.splitlines()
               if line.startswith('Dialogue:')) >= 5    # ass/ssa


def auto_subtitles(player, url, tag):
    """Find + load the best subtitle for what is playing."""
    title = ''
    try:
        title = tag.getTitle() or ''
    except Exception:
        pass
    if not title:
        try:
            title = tag.getLabel() or ''
        except Exception:
            pass
    if not title:
        title = _name_from_url(url)
    if not title:
        return

    lang = (ADDON.getSetting('subtitle.language') or 'eng').strip() or 'eng'
    local_path = ''
    if url and not url.startswith(('http://', 'https://', 'plugin://')):
        try:
            if xbmcvfs.exists(url):
                local_path = url
        except Exception:
            pass

    # 0) exact-match subtitle from the release's own site listing (the
    #    "Subtitles" link in the release header -> sub.rar with per-variant
    #    SRTs). Most accurate when present; falls back to OpenSubtitles.
    if url.startswith(('http://', 'https://')) and (
            ADDON.getSetting('subtitle.site') or 'true') == 'true':
        try:
            # reload sitesubs from disk, so a sitesubs.py fix goes live on
            # the next playback start instead of at the next Kodi restart
            import sys
            sys.modules.pop('resources.lib.modules.sitesubs', None)
            from resources.lib.modules import sitesubs
            fname = url.split('?')[0].rstrip('/').split('/')[-1]
            pick = sitesubs.auto_attach(
                url, fname, cache_dir=os.path.join(DATA_PATH, 'release-cache'),
                page_url=_autoplay_release_page() or None)
            if pick:
                player.setSubtitles(pick)
                xbmcgui.Dialog().notification(
                    NAME, 'Site subtitle: %s' % os.path.basename(pick)[:44],
                    xbmcgui.NOTIFICATION_INFO, 4000)
                log('site subtitle loaded: %s' % os.path.basename(pick))
                return
            log('no site subtitle for this release; trying OpenSubtitles')
        except Exception as e:
            log('site subtitle chain error: %s' % e, xbmc.LOGWARNING)

    os_api = OpenSubs()
    if not os_api.login():
        user, pw = _get_creds()
        if user:
            os_api.login(user, pw)
    if not os_api.token:
        # anonymous login is rejected by OpenSubtitles these days; without the
        # account credentials from the subtitle addon there is nothing to try
        log('OpenSubtitles login failed (no account credentials found)', xbmc.LOGWARNING)
        return

    hits = []
    if local_path:
        h = _os_hash(local_path)
        try:
            size = xbmcvfs.Stat(local_path).st_size()
        except Exception:
            size = 0
        if h and size:
            hits = os_api.search({'moviehash': h, 'moviebytesize': str(size),
                                  'sublanguageid': lang})
    if not hits:
        season = ''
        episode = ''
        year = ''
        try:
            if tag.getSeason() and tag.getSeason() > -1:
                season = str(tag.getSeason())
                episode = str(tag.getEpisode())
        except Exception:
            pass
        try:
            year = str(tag.getYear() or '')
            if year in ('0', '1970'):
                year = ''
        except Exception:
            pass
        q = {'sublanguageid': lang, 'query': title}
        if season and episode:
            q['season'] = season
            q['episode'] = episode
        if year:
            q['year'] = year
        hits = os_api.search(q)

    hit = _best(hits)
    if not hit:
        xbmcgui.Dialog().notification(NAME, 'No subtitle found',
                                      xbmcgui.NOTIFICATION_INFO, 4000)
        log('no subtitle for: %s' % title)
        return

    data = os_api.download(hit.get('IDSubtitleFile'))
    if not data:
        return
    if not _looks_like_subtitle(data):
        # never write the advert to the cache or attach it over a working
        # subtitle: an anonymous download returns it instead of a real file
        log('subtitle: OpenSubtitles returned a placeholder, not a subtitle; '
            'keeping the current one', xbmc.LOGWARNING)
        xbmcgui.Dialog().notification(NAME, 'No usable subtitle found',
                                      xbmcgui.NOTIFICATION_INFO, 4000)
        return
    sub_path = os.path.join(_subs_dir(), '%s.%s.srt' % (
        _safe_name(title), hit.get('SubLanguageID', lang)))
    try:
        f = xbmcvfs.File(sub_path, 'w')
        f.write(data)
        f.close()
    except Exception as e:
        log('subtitle write failed: %s' % e, xbmc.LOGWARNING)
        return
    player.setSubtitles(sub_path)
    xbmcgui.Dialog().notification(
        NAME, 'Subtitle: %s' % hit.get('SubFileName', '')[:48],
        xbmcgui.NOTIFICATION_INFO, 4000)
    log('auto-subtitle loaded: %s' % hit.get('SubFileName', ''))


# ---------------------------------------------------------------------------
# End-of-playback handling: stop instead of replay, and offer to resume
# ---------------------------------------------------------------------------

AUTOPLAY_ACTIVE_FILE = os.path.join(DATA_PATH, 'autoplay_active')

# Last time the main loop saw an AutoPlay run alive. The AutoPlay finally-block
# deletes the flag file as it exits - exactly when a user STOP is being
# processed - so an exists() check alone races and loses; the sighting gives a
# short grace window after AutoPlay during which the service keeps its hands
# off the GUI.
_AUTOPLAY_LAST_SEEN = 0.0
AUTOPLAY_QUIET_WINDOW = 10     # s - GUI silence after AutoPlay was last seen

RESUME_MIN_ELAPSED = 60        # s - below this there is nothing worth resuming
RESUME_MIN_REMAINING = 120     # s - must be this far from the end to count as
                               #     "stopped prematurely" rather than finished
REPLAY_GUARD_WINDOW = 20       # s - same file restarting this soon = a replay
REPLAY_GUARD_SECONDS = 30      # s - a "restart" already past this is a new play
RESUME_PROMPT_TIMEOUT = 30     # s - the yes/no dialog closes itself

# ---------------------------------------------------------------------------
# Continue point: where an interrupted video stopped, kept on disk
# ---------------------------------------------------------------------------
# The resume prompt above only works while the service is alive. A Kodi
# restart, an app kill or an update that restarts the add-on loses it, and the
# next start of the same video begins at 0:00. This small file survives that:
# the position is written every 20 s and again on stop, and the next play of
# the same release asks "continue from here?" with a Yes/No dialog.
CONTINUE_FILE = os.path.join(DATA_PATH, 'continue_point.json')
CONTINUE_SAVE_EVERY = 20          # s between position saves while playing
CONTINUE_MIN_AGE = 30             # s - younger than this is this playback
CONTINUE_MIN_ELAPSED = 60         # s - nothing worth continuing before this
CONTINUE_MIN_REMAINING = 120      # s - near the end means finished, not paused
CONTINUE_MAX_AGE = 7 * 24 * 3600  # s - a week-old point is not offered
CONTINUE_PROMPT_TIMEOUT = 30      # s - the yes/no dialog closes itself


def _continue_worth_saving(elapsed, total):
    """Is this position worth writing to disk?"""
    try:
        elapsed = float(elapsed or 0)
        total = float(total or 0)
    except (TypeError, ValueError):
        return False
    return (elapsed >= CONTINUE_MIN_ELAPSED and total > 0
            and (total - elapsed) >= CONTINUE_MIN_REMAINING)


def _continue_is_usable(point, now=None):
    """Should a saved point be offered on the next start?"""
    if not isinstance(point, dict):
        return False
    try:
        elapsed = float(point.get('elapsed') or 0)
        total = float(point.get('total') or 0)
        ts = float(point.get('ts') or 0)
    except (TypeError, ValueError):
        return False
    if not _continue_worth_saving(elapsed, total):
        return False
    now = time.time() if now is None else float(now)
    age = now - ts
    return CONTINUE_MIN_AGE <= age <= CONTINUE_MAX_AGE


def load_continue_point():
    try:
        with open(CONTINUE_FILE, 'r') as fh:
            data = json.loads(fh.read())
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_continue_point(path, title, elapsed, total):
    """Write the current position, so a restart can offer to continue."""
    try:
        if (ADDON.getSetting('resume.prompt') or 'true') != 'true':
            return
        if not _continue_worth_saving(elapsed, total):
            return
        data = {'path': path or '', 'title': title or '',
                'elapsed': float(elapsed or 0), 'total': float(total or 0),
                'ts': time.time()}
        tmp = CONTINUE_FILE + '.tmp'
        with open(tmp, 'w') as fh:
            fh.write(json.dumps(data))
        os.rename(tmp, CONTINUE_FILE)
    except Exception as e:
        log('continue point save failed: %s' % e, xbmc.LOGWARNING)


def clear_continue_point():
    """The video was continued, declined or finished: forget the point."""
    try:
        if os.path.isfile(CONTINUE_FILE):
            os.remove(CONTINUE_FILE)
    except Exception:
        pass


# Words that appear on nearly every release filename. They say nothing about
# WHICH show this is, so they must not make two different shows look alike.
_CONTINUE_GENERIC = set(
    '1080p 2160p 720p 480p 540p 576p 4k uhd web webrip webdl hdtv bluray '
    'bdrip brrip remux x264 x265 h264 h265 hevc aac ac3 ddp mkv mp4 avi html '
    'the and with show series movie season episode'
    .split())
_CONTINUE_RESOLUTIONS = set('480 540 576 720 1080 2160 264 265'.split())


def _continue_title_words(text):
    """The show-name words in a path or title, without quality/source noise."""
    words = set()
    for word in _release_key(text or ''):
        if word in _CONTINUE_GENERIC:
            continue
        if re.match(r'^s\d{1,3}(e\d{1,3})?$', word):
            continue
        words.add(word)
    return words


def _continue_numbers(text):
    """Sequel or year numbers that must agree (1080p vs 2160p must not block)."""
    nums = set()
    try:
        base = os.path.basename((text or '').split('?')[0].split('#')[0])
        base = re.sub(r'\.(html?|mkv|mp4|avi)$', '', base, flags=re.I)
        for token in re.split(r'[^0-9a-z]+', base.lower()):
            if not token.isdigit() or token in _CONTINUE_RESOLUTIONS:
                continue
            if len(token) == 4 and token[:2] in ('19', '20'):
                nums.add(token)
            elif len(token) == 1 and token != '0':
                nums.add(token)
    except Exception:
        pass
    return nums


def _continue_matches(point, path, title):
    """Is the saved point about the video that is starting now?

    The path and the title are each tried, so an opaque host link can still be
    matched by its title. An episode token that differs on both sides means a
    different episode, full stop; quality and source words are ignored, so a
    page of 1080p/WEB/x264 links cannot make two shows look the same.
    """
    try:
        pairs = ((point.get('path'), path), (point.get('title'), title))
        for old, new in pairs:
            if not old or not new:
                continue
            ea, eb = _episode_of(old), _episode_of(new)
            if ea and eb and ea != eb:
                continue
            na, nb = _continue_numbers(old), _continue_numbers(new)
            if na and nb and not (na & nb):
                continue   # The Equalizer 3 is not The Equalizer 2
            a, b = _continue_title_words(old), _continue_title_words(new)
            if not a or not b:
                continue
            shared = len(a & b)
            if shared and shared >= max(1, int(min(len(a), len(b)) * 0.6)):
                return True
    except Exception:
        pass
    return False


def _release_key(url):
    """The release a link belongs to, as comparable words.

    Two links are the same release when their filenames share most words, so a
    replay that lands on a different mirror (AutoPlay re-walks its list) still
    matches, while a genuinely different release does not.
    """
    try:
        name = (url or '').split('?')[0].rsplit('/', 1)[-1]
        name = re.sub(r'\.html?$', '', name, flags=re.I)
        # drop the host-side id segment: /view/ABC123/Film.mkv -> Film.mkv
        words = [w for w in re.split(r'[^a-z0-9]+', name.lower()) if len(w) >= 3]
        return set(words)
    except Exception:
        return set()


def _same_release(a, b):
    """Do two stream URLs point at the same release?"""
    ka, kb = _release_key(a), _release_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    # a different episode of the same show is a DIFFERENT release, full stop:
    # S2026E167 and S2026E168 share every other word of the filename and are
    # two different videos, so word overlap alone must not merge them
    ea, eb = _episode_of(a), _episode_of(b)
    if ea and eb and ea != eb:
        return False
    shared = len(ka & kb)
    return shared >= max(2, int(min(len(ka), len(kb)) * 0.6))


# Season/episode tokens say WHICH episode a release is. One character changes
# the release completely, so they are compared exactly rather than by overlap.
_EPISODE_RE = re.compile(r's\d+e\d+')


def _episode_of(url):
    """The season/episode token in a stream URL's filename, if any."""
    try:
        name = (url or '').split('?')[0].rsplit('/', 1)[-1].lower()
        m = _EPISODE_RE.search(name)
        return m.group(0) if m else ''
    except Exception:
        return ''


def _hhmmss(seconds):
    try:
        seconds = int(max(0, seconds))
    except Exception:
        return '?'
    return '%d:%02d:%02d' % (seconds // 3600, (seconds % 3600) // 60, seconds % 60)


def _autoplay_owns_playback():
    """True while the plugin's AutoPlay loop is driving playback."""
    try:
        return os.path.exists(AUTOPLAY_ACTIVE_FILE)
    except Exception:
        return False


def _clear_stale_autoplay_marker():
    """Remove an AutoPlay marker left behind by a Kodi crash/restart.

    Called once from service startup, before any plugin AutoPlay can be alive;
    keeping a stale marker would suppress the service's resume prompts forever.
    """
    try:
        if os.path.exists(AUTOPLAY_ACTIVE_FILE):
            os.remove(AUTOPLAY_ACTIVE_FILE)
            log('cleared stale autoplay active marker after restart')
    except Exception:
        pass


def _note_autoplay_sighting():
    """Record that AutoPlay is alive right now (called from the main loop)."""
    global _AUTOPLAY_LAST_SEEN
    try:
        if os.path.exists(AUTOPLAY_ACTIVE_FILE):
            _AUTOPLAY_LAST_SEEN = time.time()
    except Exception:
        pass


def _autoplay_recently_active():
    """True within AUTOPLAY_QUIET_WINDOW seconds of AutoPlay being seen.

    A stop during AutoPlay must never produce a resume prompt: AutoPlay is
    tearing that same playback down, and a yesno dialog opened from the
    service thread while the GUI is busy with the dying player is the
    nested-modal jam that froze the box (2026-10-05 13:23, STOP during
    AutoPlay: screen dead, remote dead, no exit log line).
    """
    if _autoplay_owns_playback():
        return True
    try:
        return (time.time() - _AUTOPLAY_LAST_SEEN) < AUTOPLAY_QUIET_WINDOW
    except Exception:
        return False


def _box_is_idle():
    """Nothing playing, no AutoPlay run, no dialog, not in fullscreen video.

    The add-on update check (autoupdate.py) only runs while this holds.
    """
    try:
        if xbmc.Player().isPlaying():
            return False
        if xbmc.getCondVisibility('Window.IsActive(fullscreenvideo)'):
            return False
    except Exception:
        return False
    if _autoplay_owns_playback() or _autoplay_recently_active():
        return False
    if _modal_dialog_open():
        return False
    return True

def _updates_enabled():
    return (ADDON.getSetting('updates.manage') or 'true') == 'true'

def _something_is_playing():
    try:
        return xbmc.Player().isPlayingVideo()
    except Exception:
        return False


def _modal_dialog_open():
    try:
        return bool(xbmc.getCondVisibility(
            'Window.IsModal(DialogConfirm.xml) | Window.IsModal(DialogYesNo.xml)'
            ' | Window.IsModal(DialogSelect.xml) | Window.IsModal(DialogOK.xml)'
            ' | Window.IsModal(DialogBusy.xml) | Window.IsModal(DialogProgress.xml)'))
    except Exception:
        return False


def resume_playback(item):
    """Restart the interrupted file at the position it stopped at."""
    path, elapsed, title = item
    monitor = xbmc.Monitor()
    player = xbmc.Player()
    liz = xbmcgui.ListItem(label=title or 'Resume')
    # Kodi honours ResumeTime when it opens the item; the explicit seek below
    # is the belt to that pair of braces, since http streams sometimes ignore it
    liz.setProperty('ResumeTime', str(int(elapsed)))
    log('resuming %s at %s' % (os.path.basename(path), _hhmmss(elapsed)))
    try:
        player.play(path, liz)
    except Exception as e:
        log('resume play failed: %s' % e, xbmc.LOGWARNING)
        return
    deadline = time.time() + 20
    while time.time() < deadline and not player.isPlayingVideo():
        if monitor.waitForAbort(0.5):
            return
    if player.isPlayingVideo():
        try:
            player.seekTime(elapsed)
        except Exception:
            pass


def offer_resume(item, already_asked):
    """Yes/no dialog after a premature stop. Returns True when resumed.

    All the rules for "was this premature, and should we even ask?" live here
    so there is a single place that decides, not a caller.
    """
    path, elapsed, total, title = item
    if (ADDON.getSetting('resume.prompt') or 'true') != 'true':
        return False
    if not path or total is None or total <= 0:
        return False
    # barely started, or close enough to the end that this was a normal finish
    if elapsed < RESUME_MIN_ELAPSED or (total - elapsed) < RESUME_MIN_REMAINING:
        return False
    if already_asked(item):
        return False
    if _autoplay_owns_playback() or _autoplay_recently_active() \
            or _something_is_playing() or _modal_dialog_open():
        return False
    remaining = (total or 0) - elapsed
    log('premature stop at %s of %s (%s left) - offering resume: %s'
        % (_hhmmss(elapsed), _hhmmss(total), _hhmmss(remaining), title))
    try:
        answer = xbmcgui.Dialog().yesno(
            'Playback stopped',
            '%s\nStopped at %s of %s (%s left). Resume from here?'
            % (title or 'Resume playback?', _hhmmss(elapsed),
               _hhmmss(total), _hhmmss(remaining)),
            nolabel='No', yeslabel='Yes',
            autoclose=RESUME_PROMPT_TIMEOUT * 1000)
    except Exception as e:
        log('resume dialog failed: %s' % e, xbmc.LOGWARNING)
        return False
    if not answer:
        log('resume declined')
        clear_continue_point()
        return False
    resume_playback((path, elapsed, title))
    return True


# ---------------------------------------------------------------------------
# Player monitor
# ---------------------------------------------------------------------------

class RBBPlayer(xbmc.Player):
    """Receives playback callbacks and auto-loads subtitles on AV start.

    Note: xbmc.Monitor has NO onAVStarted callback on Kodi 21 - AV events
    only fire on xbmc.Player subclasses, so this must be a Player object.
    A poll fallback in main() covers events the callbacks may miss.
    """

    def __init__(self):
        xbmc.Player.__init__(self)
        self.handled = set()
        self._poll_key = None
        self._position = 0.0      # last known playback position, seconds
        self._total = 0.0
        self._path = ''
        self._title = ''
        self._ended_at = 0.0      # when playback ended naturally
        self._asked = set()       # (path, position) pairs already offered
        self.pending_resume = None
        self._continue_saved = 0.0    # last time the position was written
        self._continue_checked = False  # asked about the point for this play

    # -- position tracking --------------------------------------------------
    def sample_position(self):
        """Remember where we are, so a stop can be judged after the fact."""
        try:
            if not self.isPlayingVideo():
                return
            self._position = float(self.getTime() or 0.0)
            self._total = float(self.getTotalTime() or 0.0)
            self._path = self.getPlayingFile() or ''
            try:
                tag = self.getVideoInfoTag()
                self._title = tag.getTitle() or ''
            except Exception:
                pass
            if time.time() - self._continue_saved >= CONTINUE_SAVE_EVERY:
                self._continue_saved = time.time()
                save_continue_point(self._path, self._title,
                                    self._position, self._total)
        except Exception:
            pass

    def _queue_resume(self):
        """After a stop that was NOT a natural end, queue a resume offer.

        Only sanity-checks here; offer_resume() owns the real rules.
        """
        # A stop during AutoPlay belongs to AutoPlay: its loop reacts to it and
        # tears the run down. Offering a resume on top of that is how two modal
        # dialogs ended up racing the dying player and froze the GUI.
        if _autoplay_owns_playback() or _autoplay_recently_active():
            return
        path, elapsed, total = self._path, self._position, self._total
        if not path or total <= 0:
            return
        self.pending_resume = (path, elapsed, total, self._title or os.path.basename(path))

    def _replay_guard(self):
        """Stop the same release from silently starting again right after it ended.

        An AutoPlay run leaves the playlist holding only the AUTOPLAY entry, and
        Kodi can hand control back to it when a stream finishes, which replays
        the very same release. This catches that whatever caused it.

        Matching is on the release NAME, not the exact URL: when AutoPlay is
        re-entered it walks its source list again, and source memory may put a
        different mirror first, so an exact-URL comparison missed the common
        case where the release came back on a different link.
        """
        if (ADDON.getSetting('replay.guard') or 'true') != 'true':
            return
        if not self._ended_at or (time.time() - self._ended_at) > REPLAY_GUARD_WINDOW:
            return
        try:
            if not self.isPlayingVideo():
                return
            now = self.getPlayingFile() or ''
            if not now:
                return
            if not _same_release(now, self._path):
                return
            if float(self.getTime() or 0.0) > REPLAY_GUARD_SECONDS:
                return  # this is a genuine restart elsewhere, not a replay
            log('replay guard: %s restarted right after ending - stopping it'
                % os.path.basename(now), xbmc.LOGWARNING)
            self._ended_at = 0.0
            self._clear_playlist()
            self.stop()
        except Exception:
            pass

    def _clear_playlist(self):
        """Empty the playlist so Kodi cannot advance into the AUTOPLAY entry.

        The replay is a playlist problem: after AutoPlay finishes, the playlist
        still holds the lone AUTOPLAY directory item, so Kodi's "advance to next
        item" runs it again from source 1.
        """
        try:
            import json
            for playlistid in (1, 0):
                xbmc.executeJSONRPC(json.dumps({
                    'jsonrpc': '2.0', 'id': 1, 'method': 'Playlist.Clear',
                    'params': {'playlistid': playlistid}}))
        except Exception:
            pass

    def _maybe_autoload(self):
        if (ADDON.getSetting('subtitle.auto') or 'true') != 'true':
            return False
        try:
            if not self.isPlayingVideo():
                return False
        except Exception:
            return False
        try:
            tag = self.getVideoInfoTag()
            key = tag.getURL() or ''
        except Exception:
            key = ''
        if not key:
            try:
                key = self.getPlayingFile()
            except Exception:
                key = ''
        if not key or key in self.handled:
            return False
        self.handled.add(key)
        try:
            tag = self.getVideoInfoTag()
        except Exception:
            tag = None
        threading.Thread(target=auto_subtitles, args=(self, key, tag)).start()
        return True

    # -- callbacks ---------------------------------------------------------
    def onAVStarted(self):
        try:
            self._ended_at = 0.0
            self.sample_position()
            self._maybe_autoload()
        except Exception as e:
            log('onAVStarted error: %s' % e, xbmc.LOGWARNING)

    def onPlayBackStarted(self):
        # some builds never deliver onAVStarted for http streams
        try:
            self._ended_at = 0.0
            self.sample_position()
            self._maybe_autoload()
        except Exception as e:
            log('onPlayBackStarted error: %s' % e, xbmc.LOGWARNING)

    def onPlayBackStopped(self):
        self.handled.clear()
        self._replay_guard()
        try:
            save_continue_point(self._path, self._title,
                                self._position, self._total)
        except Exception:
            pass
        try:
            self._queue_resume()
        except Exception as e:
            log('resume queue error: %s' % e, xbmc.LOGWARNING)

    def onPlayBackEnded(self):
        self.handled.clear()
        # natural end: remember when, so a same-file restart is catchable
        self._ended_at = time.time()
        self.pending_resume = None
        clear_continue_point()

    def onPlayBackError(self):
        self.handled.clear()
        try:
            self._queue_resume()
        except Exception as e:
            log('resume queue error: %s' % e, xbmc.LOGWARNING)

    # -- poll fallback (called from main loop every 2 s) --------------------
    def poll(self):
        try:
            if not self.isPlayingVideo():
                self._poll_key = None
                return
            f = self.getPlayingFile()
            if f != self._poll_key:
                self._poll_key = f
                self._continue_checked = False
                self.sample_position()
                self._maybe_autoload()
            else:
                self.sample_position()
            self._replay_guard()
        except Exception:
            pass

    def present_continue(self):
        """Offer the saved position of this release, once per playback.

        Runs from the main loop, never from a player callback. The point is
        only offered when it is older than this playback, about the same
        release, and still inside the usable range - so a video that is
        simply playing does not ask about itself.
        """
        if self._continue_checked:
            return
        # The same guards as offer_resume(): never open a yesno over AutoPlay's
        # progress window (nested modals froze the box on 2026-10-05), and
        # never ask about a video AutoPlay chose by itself.
        if _autoplay_owns_playback() or _autoplay_recently_active():
            return
        if _modal_dialog_open():
            return
        try:
            if not self.isPlayingVideo():
                return
            if float(self.getTime() or 0.0) < 3:
                return  # let the stream start before asking
        except Exception:
            return
        point = load_continue_point()
        if not point:
            self._continue_checked = True
            return
        path = self.getPlayingFile() or ''
        try:
            title = self.getVideoInfoTag().getTitle() or ''
        except Exception:
            title = ''
        if not _continue_matches(point, path, title):
            self._continue_checked = True
            return
        if not _continue_is_usable(point):
            self._continue_checked = True
            return
        self._continue_checked = True
        elapsed = float(point.get('elapsed') or 0)
        total = float(point.get('total') or 0)
        log('continue point: %s stopped at %s of %s'
            % (title or os.path.basename(path), _hhmmss(elapsed), _hhmmss(total)))
        try:
            answer = xbmcgui.Dialog().yesno(
                'Continue watching?',
                '%s\nYou stopped at %s of %s. Continue from there?'
                % (title or os.path.basename(path),
                   _hhmmss(elapsed), _hhmmss(total)),
                nolabel='No', yeslabel='Yes',
                autoclose=CONTINUE_PROMPT_TIMEOUT * 1000)
        except Exception as e:
            log('continue dialog failed: %s' % e, xbmc.LOGWARNING)
            return
        clear_continue_point()
        if not answer:
            log('continue declined - starting from the beginning')
            return
        try:
            self.seekTime(elapsed)
            log('continue: %s from %s'
                % (os.path.basename(path), _hhmmss(elapsed)))
        except Exception as e:
            log('continue seek failed: %s' % e, xbmc.LOGWARNING)

    def present_resume(self):
        """Show a queued resume prompt from the main loop (not a callback)."""
        item = self.pending_resume
        if not item:
            return
        self.pending_resume = None
        path, elapsed = item[0], item[1]

        def already_asked(other):
            try:
                return (other[0], int(other[1] / 30)) in self._asked
            except Exception:
                return True

        try:
            if offer_resume(item, already_asked):
                return
        except Exception as e:
            log('resume prompt error: %s' % e, xbmc.LOGWARNING)
        try:
            self._asked.add((path, int(elapsed / 30)))
            if len(self._asked) > 50:
                self._asked = set(list(self._asked)[-25:])
        except Exception:
            pass



def _adopt_running_playback(player):
    """The service was (re)started while a video is already playing.

    Kodi restarts an add-on's service the moment that add-on is updated, and
    a fresh RBBPlayer would treat the running video as a new start: search
    and switch subtitles mid-video and pop a notification. Mark what is
    playing as already handled, so the video simply carries on.
    """
    try:
        if not player.isPlayingVideo():
            return
        f = player.getPlayingFile() or ''
        key = ''
        try:
            key = player.getVideoInfoTag().getURL() or ''
        except Exception:
            pass
        for k in (key, f):
            if k:
                player.handled.add(k)
        player._poll_key = f
        player._continue_checked = True   # do not ask about the video already on
        player.sample_position()
        log('started during playback - carrying on with %s, subtitles untouched'
            % (os.path.basename(f.split('?')[0]) or 'the current video'))
    except Exception as e:
        log('adopt playback failed: %s' % e, xbmc.LOGWARNING)

def _carry_over_profile():
    """Copy the pre-rename add-on's settings/state in (see control.py).

    Runs before this process reads any setting, so the first invocation
    after the rename sees the user's real configuration, not defaults.
    """
    try:
        from resources.lib.modules import control
        control.migrate_legacy_profile()
    except Exception as e:
        log('profile carry-over failed: %s' % e, xbmc.LOGWARNING)


def main():
    _carry_over_profile()
    _clear_stale_autoplay_marker()
    _ensure_keymap()
    log('service started (auto-subs: %s)' % (ADDON.getSetting('subtitle.auto') or 'true'))
    log('end-of-playback: stop-not-replay=%s, resume-prompt=%s'
        % (ADDON.getSetting('replay.guard') or 'true',
           ADDON.getSetting('resume.prompt') or 'true'))
    cleanup_subtitles_cache()
    try:
        from resources.lib.modules import backuprar
        backuprar.cleanup_cache(os.path.join(DATA_PATH, 'backup-cache'))
    except Exception:
        pass
    monitor = xbmc.Monitor()
    player = RBBPlayer()
    _adopt_running_playback(player)
    updater = None
    try:
        from resources.lib.modules import autoupdate
        updater = autoupdate.Updater(_box_is_idle, _updates_enabled)
    except Exception as e:
        log('auto-update unavailable: %s' % e, xbmc.LOGWARNING)
    last_cleanup = time.time()
    while not monitor.waitForAbort(2):
        _note_autoplay_sighting()
        try:
            player.poll()
        except Exception as e:
            log('poll error: %s' % e, xbmc.LOGWARNING)
        try:
            player.present_continue()
        except Exception as e:
            log('present_continue error: %s' % e, xbmc.LOGWARNING)
        try:
            player.present_resume()
        except Exception as e:
            log('present_resume error: %s' % e, xbmc.LOGWARNING)
        if time.time() - last_cleanup > CLEANUP_INTERVAL_S:
            cleanup_subtitles_cache()
            try:
                from resources.lib.modules import backuprar
                backuprar.cleanup_cache(os.path.join(DATA_PATH, 'backup-cache'))
            except Exception:
                pass
            last_cleanup = time.time()
        if updater is not None:
            try:
                updater.tick()
            except Exception as e:
                log('auto-update error: %s' % e, xbmc.LOGWARNING)
    log('service stopped')


if __name__ == '__main__':
    main()
