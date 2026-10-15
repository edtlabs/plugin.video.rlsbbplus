# -*- coding: utf-8 -*-

'''
    Tulip routine libraries, based on lambda's lamlib
    Author Twilight0

        License summary below, for more details please read license.txt file

        This program is free software: you can redistribute it and/or modify
        it under the terms of the GNU General Public License as published by
        the Free Software Foundation, either version 2 of the License, or
        (at your option) any later version.
        This program is distributed in the hope that it will be useful,
        but WITHOUT ANY WARRANTY; without even the implied warranty of
        MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
        GNU General Public License for more details.
        You should have received a copy of the GNU General Public License
        along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''


import xbmc, xbmcaddon, xbmcplugin, xbmcgui, xbmcvfs
import os, json, six

integer = 1000
lang = xbmcaddon.Addon().getLocalizedString
setting = xbmcaddon.Addon().getSetting
setSetting = xbmcaddon.Addon().setSetting
addon = xbmcaddon.Addon
addonInfo = xbmcaddon.Addon().getAddonInfo

addItem = xbmcplugin.addDirectoryItem
addItems = xbmcplugin.addDirectoryItems
directory = xbmcplugin.endOfDirectory
content = xbmcplugin.setContent
property = xbmcplugin.setProperty
resolve = xbmcplugin.setResolvedUrl
sortmethod = xbmcplugin.addSortMethod

infoLabel = xbmc.getInfoLabel
condVisibility = xbmc.getCondVisibility
jsonrpc = xbmc.executeJSONRPC  # keeping this for compatibility
keyboard = xbmc.Keyboard
sleep = xbmc.sleep
execute = xbmc.executebuiltin
skin = xbmc.getSkinDir()
player = xbmc.Player()
playlist = xbmc.PlayList(xbmc.PLAYLIST_VIDEO)
monitor = xbmc.Monitor()
wait = monitor.waitForAbort
aborted = monitor.abortRequested

if six.PY2:
    translatePath = xbmc.translatePath
else:
    import xbmcvfs
    translatePath = xbmcvfs.translatePath

skinPath = translatePath('special://skin/')
addonPath = translatePath(addonInfo('path'))
dataPath = translatePath(addonInfo('profile'))


window = xbmcgui.Window(10000)
dialog = xbmcgui.Dialog()
progressDialog = xbmcgui.DialogProgress()
windowDialog = xbmcgui.WindowDialog()
button = xbmcgui.ControlButton
image = xbmcgui.ControlImage
alphanum_input = xbmcgui.INPUT_ALPHANUM
password_input = xbmcgui.INPUT_PASSWORD
hide_input = xbmcgui.ALPHANUM_HIDE_INPUT
verify = xbmcgui.PASSWORD_VERIFY
item = xbmcgui.ListItem

openFile = xbmcvfs.File
makeFile = xbmcvfs.mkdir
deleteFile = xbmcvfs.delete
deleteDir = xbmcvfs.rmdir
listDir = xbmcvfs.listdir
exists = xbmcvfs.exists
copy = xbmcvfs.copy

join = os.path.join
DatabasePath = translatePath("special://userdata/Database")
settingsFile = join(dataPath, 'settings.xml')
bookmarksFile = join(dataPath, 'bookmarks.db')
viewsFile = join(dataPath, 'views.db')
DBviewsFile = join(DatabasePath, 'ViewModes6.db')
searchFile = join(dataPath, 'search.db')
cacheFile = join(dataPath, 'cache.db')


def infoDialog(message, heading=addonInfo('name'), icon='', time=3000, sound=True):

    if icon == '':
        icon = addonInfo('icon')

    try:
        dialog.notification(heading, message, icon, time, sound=sound)
    except:
        execute("Notification(%s, %s, %s, %s)" % (heading, message, time, icon))


def okDialog(heading, line1):
    return dialog.ok(heading, line1)


def yesnoDialog(line1, line2='', line3='', heading=addonInfo('name'), nolabel=None, yeslabel=None):
    return dialog.yesno(heading, line1, line2, line3, nolabel, yeslabel)


def selectDialog(list, heading=addonInfo('name')):
    return dialog.select(heading, list)


def openSettings(query=None, id=addonInfo('id')):
    idle()
    execute('Addon.OpenSettings({0})'.format(id))

    if query is not None:

        try:

            c, f = query.split('.')
            if float(addon('xbmc.addon').getAddonInfo('version')[:4]) > 17.6:
                execute('SetFocus(-{0})'.format(100 - int(c)))
                if int(f):
                    execute('SetFocus(-{0})'.format(80 - int(f)))
            else:
                execute('SetFocus({0})'.format(100 + int(c)))
                if int(f):
                    execute('SetFocus({0})'.format(200 + int(f)))

        except Exception:
            pass



# Alternative method
def Settings(id=addonInfo('id')):

    try:
        idle()
        xbmcaddon.Addon(id).openSettings()
    except:
        return


def openPlaylist():

    return execute('ActivateWindow(VideoPlaylist)')


def refresh():
    return execute('Container.Refresh')


def idle():

    if float(addon('xbmc.addon').getAddonInfo('version')[:4]) > 17.6:
        execute('Dialog.Close(busydialognocancel)')
    else:
        execute('Dialog.Close(busydialog)')


def busy():

    if float(addon('xbmc.addon').getAddonInfo('version')[:4]) > 17.6:
        execute('ActivateWindow(busydialognocancel)')
    else:
        execute('ActivateWindow(busydialog)')


def set_view_mode(vmid):
    return execute('Container.SetViewMode({0})'.format(vmid))


def getKodiVersion():
    return xbmc.getInfoLabel("System.BuildVersion").split(".")[0]


def getCurrentViewId():
    win = xbmcgui.Window(xbmcgui.getCurrentWindowId())
    return str(win.getFocusId())


# for compartmentalized theme addons
def addonmedia(icon, addonid=addonInfo('id'), theme=None, media_subfolder=True):
    if not theme:
        return join(addon(addonid).getAddonInfo('path'), 'resources', 'media' if media_subfolder else '', icon)
    else:
        return join(addon(addonid).getAddonInfo('path'), 'resources', 'media' if media_subfolder else '', theme, icon)



def json_rpc(command):

    # This function was taken from tknorris's kodi.py

    if not isinstance(command, basestring):
        command = json.dumps(command)
    response = jsonrpc(command)

    return json.loads(response)


def addon_details(addon_id, fields=None):

    """
    :param addon_id: Any addon id as string
    :param fields: Possible fields as list [
      "name",
      "version",
      "summary",
      "description",
      "path",
      "author",
      "thumbnail",
      "disclaimer",
      "fanart",
      "dependencies",
      "broken",
      "extrainfo",
      "rating",
      "enabled",
      "installed"
    ]
    Default argument: ["enabled"]
    :return: Dictionary
    """

    if fields is None:
        fields = ["enabled"]

    command = {
        "jsonrpc": "2.0", "method": "Addons.GetAddonDetails", "id": 1, "params": {
            "addonid": addon_id, "properties": fields
        }
    }

    result = json_rpc(command)['result']['addon']

    return result


def enable_addon(addon_id, enable=True):

    command = {
        "jsonrpc":"2.0", "method": "Addons.SetAddonEnabled", "params": {"addonid": addon_id, "enabled": enable}, "id": 1
    }

    json_rpc(command)


def platform():
    if xbmc.getCondVisibility('system.platform.android'):
        return 'android'
    elif xbmc.getCondVisibility('system.platform.linux'):
        return 'linux'
    elif xbmc.getCondVisibility('system.platform.windows'):
        return 'windows'
    elif xbmc.getCondVisibility('system.platform.osx'):
        return 'osx'
    elif xbmc.getCondVisibility('system.platform.atv2'):
        return 'atv2'
    elif xbmc.getCondVisibility('system.platform.ios'):
        return 'ios'


def open_git(url=None):
    try:
        if not url:
            git_url = 'https://git.edt-labs.xyz/cybertr0n/plugin.video.rlsbbplus'
        else:
            git_url = url
        if platform() == 'android':  # Android
            return xbmc.executebuiltin('StartAndroidActivity(,android.intent.action.VIEW,,%s)' % git_url)
        else:
            import webbrowser
            return webbrowser.open(git_url)
    except BaseException:
        return




# ---------------------------------------------------------------------------
# The addon's keymap: 0 stops AutoPlay, and the stream it is playing.
#
# It lives here, not in a module of its own, for a practical reason: the box's
# add-on directories are app-owned and not group-writable, so a *new* file can
# only arrive with a zip install, never with a plain file copy over adb.
# control.py already exists on the box and both default.py and service.py can
# import it, so the mapping stays in one place instead of drifting between two.
#
# Two facts about Kodi keymaps, both of which cost us a working 0 key:
#
# 1. A window section beats <global>. Kodi's own remote.xml maps
#    <zero>Number0</zero> inside <FullscreenVideo>, and its keyboard.xml maps
#    <zero>Number0</zero> in <global> for the keyboard device. A
#    <global><remote><zero> of ours is therefore never consulted while a video
#    is on screen: pressing 0 ran Number0 (Kodi's seek-to-0%) and the stream
#    restarted from the beginning - which looks exactly like "it will not stop
#    and it rescans". The mapping is repeated in every window section Kodi
#    shadows; see KEYMAP_WINDOW_SECTIONS.
#
# 2. The files are read at startup. A rewritten keymap only takes effect after
#    a Kodi restart *unless* Kodi is asked to re-read them, which is what the
#    ReloadKeymaps builtin does - see ensure_keymap().

KEYMAP_FILE = 'rlsbbplus.xml'
# The 0-key file written by the pre-rename add-on (plugin.video.releaseBB).
# Kodi loads every userdata/keymaps/*.xml regardless of which add-on wrote it,
# so it has to be removed: two <zero> mappings in one window means Kodi honours
# whichever file it happened to read last.
LEGACY_KEYMAP_FILE = 'releasebb.xml'
# Where the mapping Kodi was last told to load is recorded, so "is the live
# keymap the one on disk?" can be answered without ever reloading needlessly.
KEYMAP_STATE_FILE = 'keymap_loaded'
KEYMAP_ADDON_ID = 'plugin.video.rlsbbplus'

# ---------------------------------------------------------------------------
# Carry-over from the pre-rename add-on.
#
# A renamed add-on id gets a brand-new profile, and silently losing the skip
# list, the source memory and every setting on the way over is a rude
# surprise. This copies the small state files once; the two caches are left
# behind on purpose (rebuilt on demand, ~15 MB).
LEGACY_ADDON_ID = 'plugin.video.releaseBB'
MIGRATE_FILES = ('settings.xml', 'skipped_sources.json', 'source_memory.json',
                 'cache.db', 'search.db', 'views.db')
MIGRATE_DIRS = ('autoplay_done',)
MIGRATE_MARKER = 'carried_over_from_releasebb'
KEYMAP_CANCEL = 'RunPlugin(plugin://%s/?mode=autoplay_cancel)' % KEYMAP_ADDON_ID
KEYMAP_SKIP = 'RunPlugin(plugin://%s/?mode=autoplay_skip&amp;act=current)' % KEYMAP_ADDON_ID

# Kodi lower-cases window names when it parses a keymap.
#   fullscreenvideo - the picture is on screen with no OSD up (0 = Number0 there)
#   fullscreeninfo  - the info pane over fullscreen video
#   videoosd        - the player OSD (0 with the OSD up types a digit to seek to)
#   videos          - the release listing itself, which is where the user sits
#                     while AutoPlay fetches and resolves sources, and where
#                     Kodi's own <Videos><remote><zero>Queue</zero> lives.
#                     A LONG press must stop too: it used to be left as Queue,
#                     and Queue on the highlighted AUTOPLAY entry (the top item
#                     of the listing) makes Kodi open that folder - which starts
#                     a brand-new AutoPlay run. Holding 0 to stop a scan was
#                     therefore exactly what restarted it (box log 2026-10-14
#                     23:50: run cancelled, 0 held, new run 5 s later).
KEYMAP_WINDOW_SECTIONS = ('fullscreenvideo', 'fullscreeninfo', 'videoosd', 'videos')

KEYMAP = u"""<keymap>
  <global>
    <keyboard>
      <key id="61488">%(cancel)s</key>
      <key id="88">%(skip)s</key>
    </keyboard>
    <remote>
      <zero>%(cancel)s</zero>
    </remote>
  </global>
  <fullscreenvideo>
    <keyboard>
      <zero>%(cancel)s</zero>
      <key id="61488">%(cancel)s</key>
    </keyboard>
    <remote>
      <zero>%(cancel)s</zero>
      <menu>%(skip)s</menu>
    </remote>
  </fullscreenvideo>
  <fullscreeninfo>
    <keyboard>
      <zero>%(cancel)s</zero>
      <key id="61488">%(cancel)s</key>
    </keyboard>
    <remote>
      <zero>%(cancel)s</zero>
    </remote>
  </fullscreeninfo>
  <videoosd>
    <keyboard>
      <zero>%(cancel)s</zero>
      <key id="61488">%(cancel)s</key>
    </keyboard>
    <remote>
      <zero>%(cancel)s</zero>
    </remote>
  </videoosd>
  <videos>
    <keyboard>
      <zero>%(cancel)s</zero>
      <key id="61488">%(cancel)s</key>
    </keyboard>
    <remote>
      <zero>%(cancel)s</zero>
      <zero mod="longpress">%(cancel)s</zero>
    </remote>
  </videos>
</keymap>""" % {'cancel': KEYMAP_CANCEL, 'skip': KEYMAP_SKIP}


def keymap_log(msg):
    try:
        xbmc.log('RLSBB+ [keymap]: %s' % msg, xbmc.LOGINFO)
    except Exception:
        pass


def keymap_path():
    return os.path.join(translatePath('special://profile/keymaps/'), KEYMAP_FILE)


def keymap_read():
    """The keymap file as text, or None when it is not there yet."""
    try:
        target = keymap_path()
        if not xbmcvfs.exists(target):
            return None
        handle = xbmcvfs.File(target)
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception as e:
        keymap_log('could not read %s: %s' % (KEYMAP_FILE, e))
        return None


def vfs_isdir(path):
    """True when a directory exists - the trailing slash is the whole point.

    Kodi's `xbmcvfs.exists()` answers **False** for a directory handed to it
    without a trailing slash, even for one that is plainly there; it treats
    only files as existing. That is not theoretical: it silently disabled the
    profile carry-over on the real box - the old add-on's directory "did not
    exist" while every file inside it did - and it did the same to the
    subtitle-cache sweep. Every directory test goes through here, and
    `os.path.isdir` is the fallback because it works on the translated local
    path whether or not Kodi is in the mood.
    """
    if not path:
        return False
    try:
        if xbmcvfs.exists(str(path).rstrip('/') + '/'):
            return True
    except Exception:
        pass
    try:
        return os.path.isdir(path)
    except Exception:
        return False


def write_keymap(content=None):
    content = KEYMAP if content is None else content
    folder = os.path.dirname(keymap_path())
    if not vfs_isdir(folder):
        xbmcvfs.mkdirs(folder)
    handle = xbmcvfs.File(keymap_path(), 'w')
    try:
        handle.write(content.encode('utf-8'))
    finally:
        handle.close()


def reload_keymaps():
    """Ask Kodi to re-read the keymap files (the ReloadKeymaps builtin).

    Kodi reads them once, at startup, so without this a fixed mapping sits on
    disk until the next restart - which is how the 0 key stayed broken while
    the file on the box looked correct. Kodi posts the builtin to its app
    thread, so calling it from a plugin invocation is safe.
    """
    try:
        execute('ReloadKeymaps')
        keymap_log('keymaps reloaded (ReloadKeymaps)')
        return True
    except Exception as e:
        keymap_log('keymap reload failed: %s - it applies after a Kodi restart' % e)
        return False


def keymap_up_to_date():
    return keymap_read() == KEYMAP


def _keymap_state_path():
    return os.path.join(dataPath, KEYMAP_STATE_FILE)


def _keymap_state():
    """The mapping we last made live, or None when we never recorded one."""
    try:
        target = _keymap_state_path()
        if not xbmcvfs.exists(target):
            return None
        handle = xbmcvfs.File(target)
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception:
        return None


def _save_keymap_state(content):
    try:
        handle = xbmcvfs.File(_keymap_state_path(), 'w')
        try:
            handle.write(content.encode('utf-8'))
        finally:
            handle.close()
    except Exception as e:
        keymap_log('could not record the loaded keymap: %s' % e)


def _drop_legacy_keymap():
    """Delete the pre-rename keymap file so only one add-on owns the 0 key."""
    try:
        folder = os.path.dirname(keymap_path())
        legacy = os.path.join(folder, LEGACY_KEYMAP_FILE)
        if not xbmcvfs.exists(legacy):
            return False
        xbmcvfs.delete(legacy)
        keymap_log('removed the pre-rename keymap %s' % LEGACY_KEYMAP_FILE)
        return True
    except Exception as e:
        keymap_log('could not remove %s: %s' % (LEGACY_KEYMAP_FILE, e))
        return False


def ensure_keymap():
    """Install/refresh the keymap and make it live. True when it was written.

    Called by the service on start and by default.py on every plugin open: the
    service only runs once per Kodi session, and the 0 key has to work for the
    video the user is about to start, not the next session.

    Two separate questions, because they answer differently:
      * is the file on disk the mapping we ship? (write it when it is not)
      * is the mapping Kodi is using the one on disk? Kodi reads keymaps once,
        at startup, so anything that changes the file while Kodi is running -
        our own write, a file pushed over adb, a zip install - stays invisible
        until Kodi is asked to re-read. The last mapping we made live is
        recorded in the profile dir, so this costs one small file read per
        call and reloads only when the answer really is no. If we just wrote
        the file, the live mapping is stale by definition.
    """
    _drop_legacy_keymap()
    on_disk = keymap_read()
    written = on_disk != KEYMAP
    if written:
        write_keymap()
        keymap_log('keymap %s (0 = stop AutoPlay and the stream it is playing)'
                   % ('installed' if on_disk is None else 'updated'))
    if not written and _keymap_state() == KEYMAP:
        return written
    if reload_keymaps():
        _save_keymap_state(KEYMAP)
    return written


def _legacy_profile_path():
    return os.path.join(translatePath('special://profile/addon_data/'),
                        LEGACY_ADDON_ID)


def _favourites_path():
    return os.path.join(translatePath('special://profile/'), 'favourites.xml')


def migrate_legacy_favourites():
    """Rewrite legacy plugin.video.releaseBB entries in Kodi's favourites.xml.

    When the old add-on is removed, any Kodi Favourites saved before the rename
    still point at the legacy plugin id and fail to open with 'Unable to find
    plugin'. Rewriting them in place to the new plugin id keeps every saved
    item working.

    Cheap and idempotent: one small file read, and a write only when the legacy
    id is actually present.
    """
    try:
        fav_path = _favourites_path()
        if not xbmcvfs.exists(fav_path):
            return False
        handle = xbmcvfs.File(fav_path)
        try:
            raw = handle.read()
        finally:
            handle.close()
        if not raw:
            return False
        if isinstance(raw, bytes):
            text = raw.decode('utf-8', 'ignore')
        else:
            text = raw
        old_prefix = 'plugin://%s/' % LEGACY_ADDON_ID
        new_prefix = 'plugin://%s/' % KEYMAP_ADDON_ID
        if old_prefix not in text and LEGACY_ADDON_ID not in text:
            return False
        updated = text.replace(old_prefix, new_prefix).replace(
            LEGACY_ADDON_ID, KEYMAP_ADDON_ID)
        if updated == text:
            return False
        count = text.count(LEGACY_ADDON_ID)
        out = xbmcvfs.File(fav_path, 'w')
        try:
            out.write(updated.encode('utf-8') if six.PY2 else updated)
        finally:
            out.close()
        keymap_log('migrated %d favourite(s) in favourites.xml from %s to %s'
                   % (count, LEGACY_ADDON_ID, KEYMAP_ADDON_ID))
        return True
    except Exception as e:
        keymap_log('favourites migration failed: %s' % e)
        return False


def migrate_legacy_profile():
    """Copy the pre-rename add-on's state in, once. True when it copied.

    Called first thing by the service and by default.py, so it happens before
    anything reads a setting. Kodi writes the new profile dir itself; the
    marker file means this never runs twice, and a missing legacy profile
    (a clean box) is simply nothing to do. Copying is deliberate, not moving:
    the old add-on stays intact as the rollback. Also rewrites any legacy
    entries in userdata/favourites.xml so saved Kodi favourites keep working.
    """
    fav_migrated = migrate_legacy_favourites()
    try:
        marker = os.path.join(dataPath, MIGRATE_MARKER)
        if xbmcvfs.exists(marker):
            return fav_migrated
        legacy = _legacy_profile_path()
        if not vfs_isdir(legacy):
            return fav_migrated
        if not vfs_isdir(dataPath):
            xbmcvfs.mkdirs(dataPath)
        copied = []
        for name in MIGRATE_FILES:
            src = os.path.join(legacy, name)
            dst = os.path.join(dataPath, name)
            if xbmcvfs.exists(src) and not xbmcvfs.exists(dst):
                if xbmcvfs.copy(src, dst):
                    copied.append(name)
        for name in MIGRATE_DIRS:
            src_dir = os.path.join(legacy, name)
            if not vfs_isdir(src_dir):
                continue
            dst_dir = os.path.join(dataPath, name)
            if not vfs_isdir(dst_dir):
                xbmcvfs.mkdirs(dst_dir)
            try:
                entries = xbmcvfs.listdir(src_dir.rstrip('/') + '/')[1]
            except Exception:
                entries = []
            for entry in entries:
                src = os.path.join(src_dir, entry)
                dst = os.path.join(dst_dir, entry)
                if not xbmcvfs.exists(dst) and xbmcvfs.copy(src, dst):
                    copied.append('%s/%s' % (name, entry))
        keymap_log('carried over %d item(s) from %s: %s'
                   % (len(copied), LEGACY_ADDON_ID, ', '.join(copied) or 'none'))
        handle = xbmcvfs.File(marker, 'w')
        try:
            handle.write(LEGACY_ADDON_ID)
        finally:
            handle.close()
        return bool(copied) or fav_migrated
    except Exception as e:
        keymap_log('profile carry-over failed: %s' % e)
        return fav_migrated
