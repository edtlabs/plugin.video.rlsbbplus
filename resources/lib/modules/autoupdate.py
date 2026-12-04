# -*- coding: utf-8 -*-
"""Keep RLSBB+ updating from its own repository, without touching playback.

Called from the background service's main loop (service.py). It only ever
acts while the box is idle - nothing playing, no AutoPlay run, no dialog
open, not in the fullscreen video window - and only after playback has been
stopped for a while, so an update can never land in the middle of a video.

Why each step exists (all verified against Kodi 21 "Omega" source):

1. Kodi checks repositories once a day on its own timer. That timer only
   waits while the fullscreen video WINDOW is active (RepositoryUpdater.cpp,
   OnTimeout), so it can still fire while a video plays behind a menu.
   Running the check ourselves while idle, every CHECK_EVERY_S, keeps every
   repository's "last checked" time fresh, so Kodi's own daily check stays
   in the future and updates install while nothing is playing.

2. An add-on installed from a zip gets an EMPTY origin, and Kodi only looks
   for updates to empty-origin add-ons in Kodi's OFFICIAL repositories
   (AddonRepos.cpp, DoAddonUpdateCheck). A zip-installed RLSBB+ therefore
   never updates from repository.rlsbbplus, even with the repo installed.
   fix_origin() records repository.rlsbbplus as the origin, exactly what
   Kodi itself writes when the add-on is installed from that repository,
   and drops the "installed from zip" pin (AddonUpdateRule::PIN_ZIP_INSTALL).
   A pin the user set on purpose ("Auto-update: off", rule 1) is left alone.

3. A device without repository.rlsbbplus gets it installed (from the feed,
   https only, the zip checked before anything is written), then enabled.

4. Updates must be set to install automatically ("general.addonupdates" =
   0); "notify only" or "never" means RLSBB+ never updates on its own.

Steps 3 and 4 can be turned off in Settings > TOOLS ("Keep RLSBB+ updating
automatically"); with it off this module does nothing at all.
"""

import io
import json
import os
import re
import shutil
import threading
import time
import zipfile

import xbmc
import xbmcvfs

REPO_ID = 'repository.rlsbbplus'
FEED_URL = 'https://git.edt-labs.xyz/cybertr0n/plugin.video.rlsbbplus/raw/branch/feed/'
OWN_ADDONS = ('plugin.video.rlsbbplus', 'script.rbbtrigger')

PIN_ZIP_INSTALL = 3          # AddonUpdateRule::PIN_ZIP_INSTALL (AddonInfo.h)
AUTO_UPDATES_ON = 0          # general.addonupdates: 0 = install automatically

CHECK_EVERY_S = 4 * 3600     # idle repository check interval
STARTUP_GRACE_S = 90         # let Kodi finish starting (and our own restart settle)
IDLE_AFTER_PLAYBACK_S = 120  # playback must have been stopped this long
MAX_ZIP_BYTES = 5 * 1024 * 1024
HTTP_TIMEOUT_S = 30


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log('RLSBB+ [autoupdate]: %s' % msg, level)


def _rpc(method, **params):
    """Kodi JSON-RPC call; returns the 'result' value, or None on error."""
    try:
        raw = xbmc.executeJSONRPC(json.dumps(
            {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}))
        reply = json.loads(raw)
    except Exception as e:
        _log('%s failed: %s' % (method, e), xbmc.LOGWARNING)
        return None
    if 'error' in reply:
        return None
    return reply.get('result')


def _http_get(url):
    """GET from our own feed only, over https, size-capped."""
    if not url.startswith(FEED_URL):
        raise ValueError('refusing to fetch outside the RLSBB+ feed: %s' % url)
    from urllib.request import Request, urlopen
    req = Request(url, headers={'User-Agent': 'RLSBB+ autoupdate'})
    with urlopen(req, timeout=HTTP_TIMEOUT_S) as r:
        data = r.read(MAX_ZIP_BYTES + 1)
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError('download too large: %s' % url)
    return data


# --------------------------------------------------------------------------
# 4. Kodi's global update mode
# --------------------------------------------------------------------------

def ensure_auto_updates():
    res = _rpc('Settings.GetSettingValue', setting='general.addonupdates')
    if not isinstance(res, dict) or 'value' not in res:
        return False
    if res['value'] == AUTO_UPDATES_ON:
        return False
    _rpc('Settings.SetSettingValue', setting='general.addonupdates', value=AUTO_UPDATES_ON)
    _log('add-on updates were set to %r; set to "install automatically"' % res['value'],
         xbmc.LOGWARNING)
    return True


# --------------------------------------------------------------------------
# 3. repository.rlsbbplus present and enabled
# --------------------------------------------------------------------------

def repo_state():
    """None when the repository add-on is not installed, else its details."""
    res = _rpc('Addons.GetAddonDetails', addonid=REPO_ID, properties=['enabled', 'version'])
    if not isinstance(res, dict):
        return None
    return res.get('addon')


def _repo_zip_ok(data):
    """The zip must be exactly the repository add-on, pointing at our feed."""
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    if not names:
        return None
    for n in names:
        if (not n.startswith(REPO_ID + '/') or '..' in n.split('/')
                or n.startswith('/') or '\\' in n):
            return None
    try:
        xml = z.read(REPO_ID + '/addon.xml').decode('utf-8', 'replace')
    except KeyError:
        return None
    if ('id="%s"' % REPO_ID) not in xml or (FEED_URL + 'addons.xml') not in xml:
        return None
    return z


def install_repo(addons_dir):
    """Fetch repository.rlsbbplus from the feed and unpack it into addons_dir."""
    feed = _http_get(FEED_URL + 'addons.xml').decode('utf-8', 'replace')
    m = re.search(r'<addon\s+id="%s"[^>]*?\sversion="([^"]+)"' % re.escape(REPO_ID), feed)
    if not m:
        raise ValueError('repository add-on not listed in the feed')
    ver = m.group(1)
    if not re.match(r'^[0-9][0-9A-Za-z.+~-]*$', ver):
        raise ValueError('odd repository version %r' % ver)
    data = _http_get('%s%s/%s-%s.zip' % (FEED_URL, REPO_ID, REPO_ID, ver))
    z = _repo_zip_ok(data)
    if z is None:
        raise ValueError('repository zip failed the safety check')
    dest = os.path.join(addons_dir, REPO_ID)
    if os.path.exists(dest):
        return ver  # files already there, Kodi just has to pick them up
    tmp = os.path.join(addons_dir, '.%s.tmp' % REPO_ID)
    shutil.rmtree(tmp, ignore_errors=True)
    z.extractall(tmp)
    os.rename(os.path.join(tmp, REPO_ID), dest)
    shutil.rmtree(tmp, ignore_errors=True)
    return ver


def ensure_repo(addons_dir):
    """Returns True when the repository add-on is installed and enabled."""
    st = repo_state()
    if st is None:
        ver = install_repo(addons_dir)
        xbmc.executebuiltin('UpdateLocalAddons', True)
        xbmc.sleep(2000)
        st = repo_state()
        if st is None:
            _log('repository %s unpacked but Kodi has not registered it yet' % ver,
                 xbmc.LOGWARNING)
            return False
        _log('installed %s %s' % (REPO_ID, ver))
    if not st.get('enabled', True):
        _rpc('Addons.SetAddonEnabled', addonid=REPO_ID, enabled=True)
        st = repo_state() or {}
        if not st.get('enabled'):
            _log('could not enable %s' % REPO_ID, xbmc.LOGWARNING)
            return False
        _log('enabled %s' % REPO_ID)
    return True


# --------------------------------------------------------------------------
# 2. origin of zip-installed add-ons
# --------------------------------------------------------------------------

def addons_db(db_dir):
    """Path of Kodi's newest Addons<NN>.db, or None."""
    best, best_n = None, -1
    try:
        for name in os.listdir(db_dir):
            m = re.match(r'^Addons(\d+)\.db$', name)
            if m and int(m.group(1)) > best_n:
                best, best_n = os.path.join(db_dir, name), int(m.group(1))
    except OSError:
        return None
    return best


def fix_origin(db_path, addon_ids=OWN_ADDONS):
    """Point empty-origin (zip-installed) RLSBB+ add-ons at our repository.

    Returns the ids that were changed. Kodi re-reads origins from this table
    on UpdateLocalAddons, so the caller refreshes after a change.
    """
    import sqlite3
    changed = []
    con = sqlite3.connect(db_path, timeout=10)
    try:
        cur = con.cursor()
        for aid in addon_ids:
            cur.execute("UPDATE installed SET origin=? WHERE addonID=? AND origin=''",
                        (REPO_ID, aid))
            moved = cur.rowcount > 0
            cur.execute("DELETE FROM update_rules WHERE addonID=? AND updateRule=?",
                        (aid, PIN_ZIP_INSTALL))
            if moved or cur.rowcount > 0:
                changed.append(aid)
        con.commit()
    finally:
        con.close()
    return changed


# --------------------------------------------------------------------------
# scheduler
# --------------------------------------------------------------------------

class Updater(object):
    """Call tick() from the service loop; it decides when to act."""

    def __init__(self, is_idle, enabled, addons_dir=None, db_dir=None, now=time.time):
        self._is_idle = is_idle          # () -> bool
        self._enabled = enabled          # () -> bool  (the add-on setting)
        self._now = now
        self._addons_dir = addons_dir or xbmcvfs.translatePath('special://home/addons/')
        self._db_dir = db_dir or xbmcvfs.translatePath('special://database/')
        self._started = now()
        self._last_busy = now()
        self._last_run = 0.0
        self._thread = None

    def due(self):
        now = self._now()
        if not self._is_idle():
            self._last_busy = now
            return False
        if now - self._started < STARTUP_GRACE_S:
            return False
        if now - self._last_busy < IDLE_AFTER_PLAYBACK_S:
            return False
        if self._last_run and now - self._last_run < CHECK_EVERY_S:
            return False
        if self._thread is not None and self._thread.is_alive():
            return False
        return True

    def tick(self):
        try:
            if not self._enabled():
                return False
            if not self.due():
                return False
        except Exception as e:
            _log('tick error: %s' % e, xbmc.LOGWARNING)
            return False
        self._last_run = self._now()
        self._thread = threading.Thread(target=self.run_once, name='rlsbbplus-autoupdate')
        self._thread.daemon = True
        self._thread.start()
        return True

    def run_once(self):
        try:
            ensure_auto_updates()
        except Exception as e:
            _log('update-mode check failed: %s' % e, xbmc.LOGWARNING)
        repo_ok = False
        try:
            repo_ok = ensure_repo(self._addons_dir)
        except Exception as e:
            _log('repository check failed: %s' % e, xbmc.LOGWARNING)
        if repo_ok:
            try:
                db = addons_db(self._db_dir)
                changed = fix_origin(db) if db else []
                if changed:
                    xbmc.executebuiltin('UpdateLocalAddons', True)
                    _log('now updating from %s: %s' % (REPO_ID, ', '.join(changed)))
            except Exception as e:
                _log('origin fix failed: %s' % e, xbmc.LOGWARNING)
        # last chance to back off: something may have started meanwhile
        if not self._is_idle():
            _log('playback started - repository check postponed')
            self._last_run = 0.0
            return
        xbmc.executebuiltin('UpdateAddonRepos')
        _log('repository check requested (idle)')
