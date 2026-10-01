# -*- coding: utf-8 -*-
# ReleaseBB background service (rewritten 2026-10-01):
#  1. Auto-subtitles: when playback starts, search OpenSubtitles (hash for
#     local files, title/season/episode fallback for http streams) and load
#     the best match automatically via Player.setSubtitles(). Uses anonymous
#     login first, then the credentials stored in the
#     service.subtitles.opensubtitles addon settings.
#  2. Keymap self-install: maps the '0' key to RunPlugin(autoplay_cancel) so
#     AutoPlay can always be cancelled, even before anything starts playing.
#  3. AutoPlay cancel: the autoplay_cancel plugin route writes a flag file
#     that the running AutoPlay loop polls every 0.5 s.

import os
import re
import time
import base64
import gzip
import threading

import xbmc
import xbmcvfs
import xbmcaddon
import xbmcgui

ADDON = xbmcaddon.Addon('plugin.video.releaseBB')
ADDON_ID = ADDON.getAddonInfo('id')
DATA_PATH = xbmcvfs.translatePath(ADDON.getAddonInfo('profile'))
NAME = 'ReleaseBB'

KEYMAP_CONTENT = u"""<keymap>
  <global>
    <keyboard>
      <key id="61488">RunPlugin(plugin://%s/?mode=autoplay_cancel)</key>
    </keyboard>
    <remote>
      <zero>RunPlugin(plugin://%s/?mode=autoplay_cancel)</zero>
    </remote>
  </global>
</keymap>""" % (ADDON_ID, ADDON_ID)


def log(msg, level=xbmc.LOGINFO):
    xbmc.log('%s [service]: %s' % (NAME, msg), level)


def _ensure_keymap():
    """Install our keymap on first run (or after it was deleted)."""
    try:
        km_dir = xbmcvfs.translatePath('special://profile/keymaps/')
        km_file = os.path.join(km_dir, 'releasebb.xml')
        if not xbmcvfs.exists(km_file):
            if not xbmcvfs.exists(km_dir):
                xbmcvfs.mkdir(km_dir)
            f = xbmcvfs.File(km_file, 'w')
            f.write(KEYMAP_CONTENT.encode('utf-8'))
            f.close()
            log('keymap installed (0 = cancel AutoPlay); takes effect after Kodi restart')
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
    if not xbmcvfs.exists(d):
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
        if not xbmcvfs.exists(d):
            return 0
        now = time.time()
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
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
            from resources.lib.modules import sitesubs
            fname = url.split('?')[0].rstrip('/').split('/')[-1]
            pick = sitesubs.auto_attach(
                url, fname, cache_dir=os.path.join(DATA_PATH, 'release-cache'))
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
            self._maybe_autoload()
        except Exception as e:
            log('onAVStarted error: %s' % e, xbmc.LOGWARNING)

    def onPlayBackStarted(self):
        # some builds never deliver onAVStarted for http streams
        try:
            self._maybe_autoload()
        except Exception as e:
            log('onPlayBackStarted error: %s' % e, xbmc.LOGWARNING)

    def onPlayBackStopped(self):
        self.handled.clear()

    def onPlayBackEnded(self):
        self.handled.clear()

    # -- poll fallback (called from main loop every 2 s) --------------------
    def poll(self):
        try:
            if not self.isPlayingVideo():
                self._poll_key = None
                return
            f = self.getPlayingFile()
            if f != self._poll_key:
                self._poll_key = f
                self._maybe_autoload()
        except Exception:
            pass



def main():
    _ensure_keymap()
    log('service started (auto-subs: %s)' % (ADDON.getSetting('subtitle.auto') or 'true'))
    cleanup_subtitles_cache()
    monitor = xbmc.Monitor()
    player = RBBPlayer()
    last_cleanup = time.time()
    while not monitor.waitForAbort(2):
        try:
            player.poll()
        except Exception as e:
            log('poll error: %s' % e, xbmc.LOGWARNING)
        if time.time() - last_cleanup > CLEANUP_INTERVAL_S:
            cleanup_subtitles_cache()
            last_cleanup = time.time()
    log('service stopped')


if __name__ == '__main__':
    main()
