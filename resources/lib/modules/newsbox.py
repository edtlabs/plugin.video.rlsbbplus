# -*- coding: utf-8 -*-

import pyxbmct
from resources.lib.modules import control, qr

ADDON = control.addon()
FANART = ADDON.getAddonInfo('fanart')
ICON = ADDON.getAddonInfo('icon')
NAME = ADDON.getAddonInfo('name')

# Everything this window shows is RLSBB+'s own: the fork's sites, its feed and
# its release notes. The release notes are read from this add-on's own
# addon.xml <news> (what Kodi shows in the Add-on information), so the popup
# cannot drift from the shipped changelog, and nothing is fetched from the
# network. The donation address is drawn as a QR code by resources.lib.modules
# .qr - a text dialog cannot show one, and asking a QR website for the image
# would need the box online and would hand the wallet address to a third
# party.

WEBSITE = 'https://edt-labs.xyz'
DEBRID = 'https://real-debrid.com'
FEED = 'https://edt-labs.xyz/kodi/'
BUG_URL = 'https://git.edt-labs.xyz/cybertr0n/plugin.video.rlsbbplus/issues/new'
SOURCE_URL = 'https://git.edt-labs.xyz/cybertr0n/plugin.video.rlsbbplus'
DONATE_ETH = '0xf2B6EE92d96E4596511F2C77384B89e592c3dbCD'
DONATE_PNG = 'donate_eth.png'


def open_url(url):
    """Open one of the links above on the box.

    The buttons used to call a control.open_web_browser helper that this
    add-on never had: every click raised AttributeError and did nothing. On
    Android (where the box lives) an ACTION_VIEW intent opens the browser; on
    anything else the stdlib browser is used, and if that cannot open either,
    the URL is shown as text so the button is never a dead end.
    """
    import xbmc
    if xbmc.getCondVisibility('System.Platform.Android'):
        xbmc.executebuiltin(
            'StartAndroidActivity(,android.intent.action.VIEW,,%s)' % url)
        return
    try:
        import webbrowser
        if webbrowser.open(url):
            return
    except Exception:
        pass
    control.dialog.textviewer('Open this on a phone or computer', url)


class Prompt(pyxbmct.AddonDialogWindow):

    def __init__(self):

        # noinspection PyArgumentList
        super(Prompt, self).__init__('RLSBB+ News - Updates - Help')

        self.web_button = None
        self.debrid_button = None
        self.feed_button = None
        self.bug_button = None
        self.source_button = None
        self.donate_button = None
        self.close_button = None
        self.changelog_button = None
        self.disclaimer_button = None
        self.description = None
        self.setGeometry(854, 480, 9, 5)
        self.set_controls()
        self.connect(pyxbmct.ACTION_NAV_BACK, self.close)
        self.set_navigation()

    def set_controls(self):

        image = pyxbmct.Image(FANART, aspectRatio=2)
        self.placeControl(image, 0, 0, 5, 5)
        # Note
        self.description = pyxbmct.Label(
            'Developer: [COLOR gold]Cybertr0n[/COLOR]', alignment=2)
        self.placeControl(self.description, 5, 0, 1, 5)
        # Website
        self.web_button = pyxbmct.Button('[COLOR gold]Website[/COLOR]')
        self.placeControl(self.web_button, 6, 0, 1, 1)
        self.connect(self.web_button, lambda: open_url(WEBSITE))
        # Real-Debrid
        self.debrid_button = pyxbmct.Button('[COLOR gold]Real-Debrid[/COLOR]')
        self.placeControl(self.debrid_button, 6, 1, 1, 1)
        self.connect(self.debrid_button, lambda: open_url(DEBRID))
        # Update feed
        self.feed_button = pyxbmct.Button('[COLOR gold]Update feed[/COLOR]')
        self.placeControl(self.feed_button, 6, 2, 1, 1)
        self.connect(self.feed_button, lambda: open_url(FEED))
        # Bug tracker
        self.bug_button = pyxbmct.Button('[COLOR gold]Report a bug[/COLOR]')
        self.placeControl(self.bug_button, 6, 3, 1, 1)
        self.connect(self.bug_button, lambda: open_url(BUG_URL))
        # Source
        self.source_button = pyxbmct.Button('[COLOR gold]Source[/COLOR]')
        self.placeControl(self.source_button, 6, 4, 1, 1)
        self.connect(self.source_button, lambda: open_url(SOURCE_URL))
        # Donate - this fork's own ETH address, shown on the box
        self.donate_button = pyxbmct.Button('[COLOR gold]Donate (ETH)[/COLOR]')
        self.placeControl(self.donate_button, 7, 0, 1, 5)
        self.connect(self.donate_button, lambda: donate())
        # Close button
        self.close_button = pyxbmct.Button('[COLOR gold]CLOSE[/COLOR]')
        self.placeControl(self.close_button, 8, 2)
        self.connect(self.close_button, self.close)
        # Changelog button
        self.changelog_button = pyxbmct.Button('[COLOR gold]NEWS & UPDATES[/COLOR]')
        self.placeControl(self.changelog_button, 8, 0, 1, 2)
        self.connect(self.changelog_button, lambda: news())
        # Disclaimer button
        self.disclaimer_button = pyxbmct.Button('[COLOR gold]DISCLAIMER[/COLOR]')
        self.placeControl(self.disclaimer_button, 8, 3, 1, 2)
        self.connect(self.disclaimer_button, lambda: disclaimer())

    def set_navigation(self):
        self.web_button.controlRight(self.debrid_button)
        self.web_button.controlDown(self.donate_button)

        self.debrid_button.controlLeft(self.web_button)
        self.debrid_button.controlRight(self.feed_button)
        self.debrid_button.controlDown(self.donate_button)

        self.feed_button.controlLeft(self.debrid_button)
        self.feed_button.controlRight(self.bug_button)
        self.feed_button.controlDown(self.donate_button)

        self.bug_button.controlLeft(self.feed_button)
        self.bug_button.controlRight(self.source_button)
        self.bug_button.controlDown(self.donate_button)

        self.source_button.controlLeft(self.bug_button)
        self.source_button.controlDown(self.donate_button)

        self.donate_button.controlUp(self.feed_button)
        self.donate_button.controlDown(self.close_button)

        self.close_button.controlLeft(self.changelog_button)
        self.close_button.controlRight(self.disclaimer_button)
        self.close_button.controlUp(self.donate_button)

        self.changelog_button.controlRight(self.close_button)
        self.changelog_button.controlUp(self.donate_button)

        self.disclaimer_button.controlLeft(self.close_button)
        self.disclaimer_button.controlUp(self.donate_button)

        self.setFocus(self.close_button)


def welcome():

    window = Prompt()
    window.doModal()

    del window


class DonateWindow(pyxbmct.AddonDialogWindow):
    """The wallet address as a scannable code beside the address itself."""

    def __init__(self, texture):

        # noinspection PyArgumentList
        super(DonateWindow, self).__init__('RLSBB+ Donate')

        self.code = None
        self.close_button = None
        self.setGeometry(854, 480, 5, 5)
        self.code = pyxbmct.Image(texture, aspectRatio=1)
        self.placeControl(self.code, 0, 0, 5, 2)
        self.placeControl(
            pyxbmct.Label('ETH (Ethereum network)', alignment=2), 0, 2, 1, 3)
        self.placeControl(pyxbmct.Label(DONATE_ETH, alignment=2), 1, 2, 1, 3)
        self.placeControl(
            pyxbmct.Label('Scan the code, or send to the address above.',
                          alignment=2), 2, 2, 1, 3)
        self.close_button = pyxbmct.Button('[COLOR gold]CLOSE[/COLOR]')
        self.placeControl(self.close_button, 4, 2, 1, 3)
        self.connect(self.close_button, self.close)
        self.connect(pyxbmct.ACTION_NAV_BACK, self.close)
        self.setFocus(self.close_button)


def _qr_png():
    """Write the address's QR code into the profile; return its path.

    Kodi cannot draw a QR code in a dialog, so the code is written as a small
    PNG (a few hundred bytes) next to the settings and shown as an image. An
    empty path means the profile was not writable - donate() then falls back
    to the old text dialog rather than doing nothing.
    """
    import os
    try:
        if not os.path.isdir(control.dataPath):
            os.makedirs(control.dataPath)
        path = os.path.join(control.dataPath, DONATE_PNG)
        with open(path, 'wb') as handle:
            handle.write(qr.png(DONATE_ETH))
        return path
    except Exception as error:
        import xbmc
        xbmc.log('RLSBB+: could not draw the donate QR code: %s' % error,
                 xbmc.LOGWARNING)
        return ''


def donate():
    """This fork's own wallet: the address, and a code a phone can scan."""
    path = _qr_png()
    if not path:
        text = ('ETH (Ethereum network)\n\n%s\n\n'
                'Send ETH on the Ethereum network only. Thank you!'
                % DONATE_ETH)
        control.dialog.textviewer(
            control.addonInfo('name') + ' ' + 'Donate', text)
        return

    window = DonateWindow(path)
    window.doModal()
    del window


def disclaimer():

    try:
        text = control.addonInfo('disclaimer').decode('utf-8')
    except (UnicodeEncodeError, UnicodeDecodeError, AttributeError):
        text = control.addonInfo('disclaimer')

    control.dialog.textviewer(control.addonInfo('name') + ' ' + 'Disclaimer', text)


def _local_news():
    """The same <news> text, read straight from the installed addon.xml.

    addonInfo('news') is the first choice; this is the fallback for a Kodi
    build that does not expose it, so the window can never come up empty.
    """
    import os
    import re
    path = os.path.join(control.addonPath, 'addon.xml')
    try:
        import xbmcvfs
        handle = xbmcvfs.File(path)
        data = handle.read() or ''
        handle.close()
    except Exception:
        return ''
    match = re.search(r'<news>(.*?)</news>', data, re.S)
    if not match:
        return ''
    text = match.group(1)
    for entity, char in (('&quot;', '"'), ('&amp;', '&'),
                         ('&lt;', '<'), ('&gt;', '>')):
        text = text.replace(entity, char)
    return text.strip()


def news():
    """This add-on's own release notes, from its own addon.xml.

    It used to download a pastebin that belongs to the add-on this one forked,
    so the popup showed another project's news - and an empty box whenever the
    pastebin was gone or the box was offline.
    """
    try:
        text = control.addonInfo('news') or ''
    except Exception:
        text = ''

    if not text.strip():
        text = _local_news()

    if not text.strip():
        text = ('RLSBB+ %s\n\nNo release notes in this build - see the '
                'changelog on %s' % (control.addonInfo('version'), SOURCE_URL))

    control.dialog.textviewer(control.addonInfo('name') + ' ' + 'News & Updates', text)
