# -*- coding: utf-8 -*-
import sys
import time
# When Kodi started this invocation, taken before the imports below: on the box
# a re-entry has stalled on an import for minutes, and _autoplay_reopened()
# must still date it from when Kodi opened the route, not from when it ran.
_INVOKED_AT = time.time()
import xbmc
import xbmcplugin


# Never be killed while loading.
#
# Kodi runs every Python add-on in one process, and Python 3.11's import lock
# (_imp.acquire_lock) is shared by all of them. When Kodi gives up on a slow
# listing ("script didn't stop in 5 seconds - let's kill it") it throws
# SystemExit into the script; if that lands between importlib taking the lock
# and the try: that releases it, the lock is held forever and EVERY later
# add-on run in this Kodi hangs on its first import, until Kodi restarts. Box
# 2026-10-15 08:14:05: "SystemExit ... _bootstrap line 199, in cb" (the line
# right after acquire_lock), then nothing from RLSBB+ until the restart; again
# 2026-10-16 04:25:30 -> frozen until the 05:01 restart.
# Both times the run Kodi killed was the same thing: Kodi re-listing the
# AUTOPLAY folder (back to the menu during playback, or after a stop) while
# this file was still importing requests & co. That case is answered here,
# before any of those imports, in a few milliseconds - nothing for Kodi to
# kill. _autoplay_reopened() still does the full check for anything this
# cheap string test lets through.
def _early_relist_exit():
    try:
        query = sys.argv[2] if len(sys.argv) > 2 else ''
        if 'mode=autoplay' not in query.lstrip('?').split('&'):
            return False
        here = xbmc.getInfoLabel('Container.FolderPath')

        def _n(p):
            return str(p or '').strip().rstrip('/').lower()
        if not here or _n(here) != _n('plugin://plugin.video.rlsbbplus/' + query):
            return False
        xbmcplugin.endOfDirectory(int(sys.argv[1]), True, False, False)
        xbmc.log('RLSBB+: AUTOPLAY: Kodi re-listed the AUTOPLAY folder - '
                 'refused before loading anything', xbmc.LOGINFO)
        return True
    except BaseException:
        return False


if _early_relist_exit():
    sys.exit()
xbmc.log('RLSBB+: start %s' % (sys.argv[2][:160] if len(sys.argv) > 2 else ''), xbmc.LOGINFO)
import requests

import xbmcgui
import xbmcaddon
import re
import json
import traceback
import os
import threading
import random
from resources.lib.modules import client
from resources.lib.modules import control
from resources.lib.modules import mirrors
from resources.lib.modules import cache
from resources.lib.modules import search
from resources.lib.modules import view
from resources.lib.modules import dom_parser as dom
from resources.lib.modules.user_agents import USER_AGENTS
from t0mm0.common.addon import Addon
from t0mm0.common.net import Net

import six
# from six.moves import urllib, urllib_parse
from six.moves.urllib_parse import urlparse, parse_qsl, quote_plus, unquote_plus, urljoin

addon_id = 'plugin.video.rlsbbplus'
plugin = xbmcaddon.Addon(id=addon_id)
DB = os.path.join(control.DatabasePath, 'cache.db')
net = Net()
addon = Addon('plugin.video.rlsbbplus', sys.argv)

if six.PY2:
    import imp
    imp.reload(sys)
    sys.setdefaultencoding("utf-8")
else:
    import importlib
    importlib.reload(sys)


def _oops_log(where):
    # Log the real exception before showing the generic "Ooops" toast, so
    # failures are diagnosable from kodi.log (v2.2.1's Next Page crash was
    # invisible because these handlers swallowed the traceback silently).
    try:
        xbmc.log('%s: ERROR: %s' % (NAME, traceback.format_exc().replace('\n', ' | ')), xbmc.LOGERROR)
    except BaseException:
        pass


def _oops_toast(where=''):
    _oops_log(where)
    try:
        control.infoDialog(control.lang(32011).encode('utf-8'), NAME, ICON, 5000)
    except BaseException:
        pass

##### Queries ##########
# Kodi's Addons.ExecuteAddon (object params form) rewrites the target to
# ?path=<query>&<query>, and t0mm0 defaults mode='main' — so unwrap the nested
# 'path' key and let it override the default, or remote invocations hit MainMenu.
try:
    if 'path' in addon.queries:
        _extra = dict(parse_qsl(str(addon.queries['path']).lstrip('?')))
        if _extra:
            addon.queries.update(_extra)
except BaseException:
    pass

mode = addon.queries['mode']
url = addon.queries.get('url', None)
content = addon.queries.get('content', None)
query = addon.queries.get('query', None)
startPage = addon.queries.get('startPage', None)
numOfPages = addon.queries.get('numOfPages', None)
listitem = addon.queries.get('listitem', None)
urlList = addon.queries.get('urlList', None)
section = addon.queries.get('section', None)
title = addon.queries.get('title', None)
img = addon.queries.get('img', None)
text = addon.queries.get('text', None)
plot = addon.queries.get('plot', None)

# First run after the rename to RLSBB+: copy the old add-on's settings, skip
# list and source memory in BEFORE anything reads a setting (see
# control.migrate_legacy_profile).
try:
    control.migrate_legacy_profile()
except BaseException:
    pass

# Keep the on-box keymap current, and make it live. Kodi reads keymaps once,
# at startup, so a mapping the service wrote earlier (or an older build wrote)
# would otherwise sit on disk unused until the next restart - which is how the
# 0 key stayed broken while the file on the box looked right. Cheap: one small
# file read, and a write + ReloadKeymaps only when the content really differs.
try:
    control.ensure_keymap()
except BaseException:
    pass

##### paths ##########
ADDON = control.addon()
FANART = ADDON.getAddonInfo('fanart')
ICON = ADDON.getAddonInfo('icon')

NAME = ADDON.getAddonInfo('name')
version = ADDON.getAddonInfo('version')
IconPath = control.addonPath + "/resources/art/v6/"
BANNER = IconPath + "banner.png"


def site():
    """The rlsbb origin to build links with: whichever domain answers.

    Resolved once here instead of reading the setting at every call site, so
    the main menu, categories, listings and release pages all follow the
    domain mirrors.get() last got an answer from.
    """
    return mirrors.origin()

tested_links = []
allfun = [
    (control.lang(32007).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)',),
    (control.lang(32008).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)',),
    (control.lang(32009).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=setviews)',)
]


BUG_URL = 'https://github.com/edtlabs/plugin.video.rlsbbplus/issues/new'


def report_bug():
    """Show where to report a bug. Kodi boxes rarely have a browser, so the
    fixed tracker URL is shown as text to open on a phone or computer."""
    xbmcgui.Dialog().textviewer(
        'Report a bug',
        'Open GitHub Issues on a phone or computer to report a bug:\n\n'
        '[B]%s[/B]\n\n'
        '(a free GitHub account is needed). Say which device and add-on version '
        'you have (version %s), what you did, and what happened.\n\n'
        'Keep serial numbers, account names and IP addresses out of the issue - '
        'GitHub issues are public.' % (BUG_URL, version))


def MainMenu():  # homescreen
    addon.add_directory({'mode': 'open_news'},
                        {'title': '[COLOR lime][B]News - Updates[/COLOR][/B]'},
                        allfun, img=ICON, fanart=FANART, is_folder=False)

    addon.add_directory({'mode': 'Categories', 'section': 'movies'},
                        {'title': control.lang(32000).encode('utf-8')},
                        allfun, img=IconPath + 'movies.png', fanart=FANART)
    addon.add_directory({'mode': 'Categories', 'section': 'tv-shows'},
                        {'title': control.lang(32001).encode('utf-8')},
                        allfun, img=IconPath + 'tv_shows.png', fanart=FANART)
    addon.add_directory({'mode': 'search_menu'},
                        {'title': control.lang(32002).encode('utf-8')},
                        allfun, img=IconPath + 'search.png', fanart=FANART)

    downloads = True if control.setting('downloads') == 'true' and (
            len(control.listDir(control.setting('movie.download.path'))[0]) > 0 or
            len(control.listDir(control.setting('tv.download.path'))[0]) > 0) else False
    if downloads:
        addon.add_directory({'mode': 'downloadlist'}, {'title': control.lang(32003).encode('utf-8')},
                            allfun, img=IconPath + 'downloads.png', fanart=FANART)

    if control.setting('eztv_menu') == 'true':
        addon.add_directory({'mode': 'eztv'}, {'title': 'EZTV TV Shows'}, allfun,
                            img=IconPath + 'eztv.png', fanart=FANART)

    addon.add_directory({'mode': 'settings'}, {'title': control.lang(32004).encode('utf-8')},
                        allfun, img=IconPath + 'tools.png', fanart=FANART, is_folder=False)
    addon.add_directory({'mode': 'setviews'}, {'title': control.lang(32005).encode('utf-8')},
                        allfun, img=IconPath + 'set_view.png', fanart=FANART)

    # addon.add_directory({'mode': 'help'}, {'title': control.lang(32006).encode('utf-8')},
    #                     [(control.lang(32008).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)')],
    #                     img=IconPath + 'github.png', fanart=FANART, is_folder=False)
    addon.add_directory({'mode': 'report_bug'}, {'title': 'Report a bug'},
                        allfun, img=IconPath + 'github.png', fanart=FANART, is_folder=False)
    addon.add_directory({'mode': 'forceupdate'},
                        {'title': '[COLOR gold][B]Version: [COLOR lime]%s[/COLOR][/B]' % version},
                        allfun, img=ICON, fanart=FANART, is_folder=False)

    control.content(int(sys.argv[1]), 'addons')
    control.directory(int(sys.argv[1]))
    view.setView('addons', {'skin.estuary': 55, 'skin.confluence': 500})


def downloads_root():
    movie_downloads = control.setting('movie.download.path')
    tv_downloads = control.setting('tv.download.path')
    cm = [(control.lang(32007).encode('utf-8'),
           'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)'),
          (control.lang(32008).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)')]
    if len(control.listDir(movie_downloads)[0]) > 0:
        item = control.item(label='Movies')
        item.addContextMenuItems(cm)
        item.setArt({'icon': IconPath + 'movies.png', 'fanart': FANART})
        xbmcplugin.addDirectoryItem(int(sys.argv[1]), movie_downloads, item, True)

    if len(control.listDir(tv_downloads)[0]) > 0:
        item = control.item(label='Tv Shows')
        item.addContextMenuItems(cm)
        item.setArt({'icon': IconPath + 'tv_shows.png', 'fanart': FANART})
        xbmcplugin.addDirectoryItem(int(sys.argv[1]), tv_downloads, item, True)

    control.content(int(sys.argv[1]), 'videos')
    control.directory(int(sys.argv[1]))
    view.setView('addons', {'skin.estuary': 55, 'skin.confluence': 500})


def Categories(section):  # categories
    sec = r'/category/%s' % section
    #html = response_html(site(), '96')
    html = cloudflare_mode(site())
    match = []
    if html:
        try:
            match = client.parseDOM(html, 'aside', attrs={'id': 'categories-2'})
        except BaseException:
            match = []
    if not match:
        # site unreachable or layout changed: show a clear message, not a crash
        control.infoDialog('[COLOR red]rlsbb.in unreachable - check connection and retry[/COLOR]', NAME, ICON, 5000)
    else:
        match = match[0]
    # xbmc.log('HTML: %s' % html)
    items = zip(client.parseDOM(match, 'a'), client.parseDOM(match, 'a', ret='href'))
    items = [(i[0], i[1]) for i in items if sec in i[1] and not 'RSS' in i[0]]
    img = IconPath + 'movies.png' if 'movies' in section else IconPath + 'tv_shows.png'
    if 'movie' in section:
        addon.add_directory({'mode': 'recom', 'url': site()}, {'title': control.lang(32038).encode('utf-8')},
                            allfun, img=img, fanart=FANART)
        addon.add_directory({'mode': 'foreign', 'url': site()}, {'title': '[B][COLORgold]Foreign Movies[/COLOR][/B]'},
                            allfun, img=img, fanart=FANART)
    for title, link in items:
        title = '[B][COLORgold]{0}[/COLOR][/B]'.format(title)
        link = client.replaceHTMLCodes(link)
        addon.add_directory({'mode': 'GetTitles', 'section': section, 'url': link, 'startPage': '1', 'numOfPages': '2'},
                            {'title': title}, allfun, img=img, fanart=FANART)

    control.content(int(sys.argv[1]), 'addons')
    control.directory(int(sys.argv[1]))
    view.setView('addons', {'skin.estuary': 55, 'skin.confluence': 500})


def foreign_movies(url):
    items = [('Bluray-1080p', '/category/foreign-movies/f-bluray-1080p/'),
             ('Bluray-720p', '/category/foreign-movies/f-bluray-720p/'),
             ('DVDRIP-BDRIP', '/category/foreign-movies/f-dvdrip-bdrip/'),
             ('WEBRIP-WEBDL', '/category/foreign-movies/f-webrip-web-dl/'),
             ('OLD', 'category/foreign-movies/f-old-foreign-movies/')]
    for title, link in items:
        title = '[B][COLORgold]{0}[/COLOR][/B]'.format(title)
        addon.add_directory({'mode': 'GetTitles', 'section': section, 'url': site() + link,
                             'startPage': '1', 'numOfPages': '2'}, {'title': title}, allfun,
                            img=IconPath + 'movies.png', fanart=FANART)
    control.content(int(sys.argv[1]), 'addons')
    control.directory(int(sys.argv[1]))
    view.setView('addons', {'skin.estuary': 55, 'skin.confluence': 500})


def recommended_movies(url):
    try:
        # r = response_html(url, '8')
        r = cloudflare_mode(url)
        r = client.parseDOM(r, 'div', attrs={'class': 'textwidget'})[-1]
        pattern = r'<a href="(https?://[^"]+?)/">\s*<img[^>]+?src="([^"]+)"[^>]*?/>\s*</a>'
        items = re.findall(pattern, r, re.DOTALL)

        for item in items:
            movieUrl = urljoin(site(), item[0]) if not item[0].startswith('http') else item[0]
            # Extract title from URL (last part before trailing slash)
            name = movieUrl.rstrip('/').split('/')[-1]
            # Clean up title (replace hyphens with spaces, etc.)
            name = name.replace('-', ' ').title()

            if 'search' in movieUrl and '?s=' in movieUrl:
                query = name.split('?s=')[1]
                query = query.replace('.', '+')
                action = {'mode': 'search_bb', 'url': query}
            else:
                action = {'mode': 'GetLinks', 'section': section, 'url': movieUrl, 'img': item[1], 'plot': 'N/A'}

            name = six.ensure_str(name, 'utf-8')
            name = '[B][COLORgold]{0}[/COLOR][/B]'.format(name)
            addon.add_directory(action, {'title': name, 'plot': 'N/A'}, allfun, img=item[1], fanart=FANART)

    except BaseException:
        _oops_toast('Categories')

    control.content(int(sys.argv[1]), 'movies')
    control.directory(int(sys.argv[1]))
    view.setView('movies', {'skin.estuary': 55, 'skin.confluence': 500})



def GetTitles(section, url, startPage='1', numOfPages='1'):  # Get Movie Titles
    try:
        if int(startPage) > 1:
            pageUrl = urljoin(url, 'page/%d' % int(startPage))
        else:
            pageUrl = url

        # html = response_html(pageUrl, '3')
        html = cloudflare_mode(pageUrl)
        # xbmc.log('RESULTOOOO: {}'.format(html))
        start = int(startPage)
        end = start + int(numOfPages)
        for page in range(start, end):
            if page != start:
                pageUrl = urljoin(url, 'page/%s' % page)
                # html = response_html(pageUrl, '3')
                html = cloudflare_mode(pageUrl)
            # match = client.parseDOM(html, 'div', attrs={'class': 'post'})
            match = client.parseDOM(html, 'article')
            for item in match:
                movieUrl = client.parseDOM(item, 'a', ret='href')[0]
                name = client.parseDOM(item, 'a')[0]
                try:
                    img = client.parseDOM(item, 'img', ret='src')[1]
                    img = img.replace('.ru', '.to')
                except:
                    img = ICON
                try:
                    desc = client.parseDOM(item, 'div', attrs={'class': 'entry-summary'})[0]
                except:
                    desc = 'N/A'

                # match = [(client.parseDOM(i, 'a', ret='href')[0],
                #           client.parseDOM(i, 'a')[0],
                #           client.parseDOM(i, 'img', ret='src')[1],
                #           client.parseDOM(i, 'div', attrs={'class': 'postContent'})[0]) for i in match if i]
                # match = re.compile('postHeader.+?href="(.+?)".+?>(.+?)<.+?src=.+? src="(.+?).+?(Plot:.+?)</p>"', re.DOTALL).findall(html)
                # for movieUrl, name, img, desc in match:
                desc = Sinopsis(desc)
                raw_name = name
                name = '[B][COLORgold]{0}[/COLOR][/B]'.format(name)
                # GetPack is gone (scraper and dispatcher entry removed); its
                # listings came out as entries that did nothing when clicked.
                mode = 'GetLinks'
                # section may be absent on the Next-Page call (older dirs never passed it)
                kind = 'tv' if ('tv' in str(section) or 'tv-packs' in str(url)) else 'movie'
                cm = [_trailer_cm(raw_name, kind, None, movieUrl)] + allfun
                addon.add_directory({'mode': mode, 'section': section, 'url': movieUrl, 'img': img, 'plot': desc},
                                    {'title': name, 'plot': desc}, cm, img=img, fanart=FANART)
            if 'next page-numbers' not in html:
                break
        # keep iterating until the last page is reached
        if 'next page-numbers' in html:
            addon.add_directory({'mode': 'GetTitles', 'section': section, 'url': url, 'startPage': str(end), 'numOfPages': numOfPages},
                                {'title': control.lang(32010).encode('utf-8')},
                                img=IconPath + 'next_page.png', fanart=FANART)
    except BaseException:
        _oops_toast('GetTitles')

    control.content(int(sys.argv[1]), 'movies')
    control.directory(int(sys.argv[1]))
    view.setView('movies', {'skin.estuary': 55, 'skin.confluence': 500})


# def GetPack(section, url, img, plot):  # TV packs links
#     # try:
#         # html = response_html(url, '3')
#         html = six.ensure_str(cloudflare_mode(url))
#         main = client.parseDOM(html, 'div', {'class': 'content'})
#
#         # title = client.parseDOM(html, 'h1', {'class': 'entry-title'})[0]
#         # title = clear_Title(title)
#         # title = '[B][COLORgold]{0}[/COLOR][/B]'.format(title.encode('utf-8'))
#         for item in main:
#             xbmc.log('ITEM: {}'.format(str(item)))
#             # title = re.findall(r'">(.+?)<br /', item, re.DOTALL)[0]
#             # title = clear_Title(title)
#             # title = six.python_2_unicode_compatible(six.ensure_str(title.encode('utf-8')))
#             # title = '[B][COLORgold]{0}[/COLOR][/B]'.format(title)
#             data = client.parseDOM(item, 'p')
#             data = [i for i in data if 'href' in i]
#             # xbmc.log('DATA: {}'.format(str(data)))
#
#             frames = dom.parse_dom(str(data), 'a', req='href')
#             urls = [i.attrs['href'] for i in frames if not 'uploadgig' in i.content.lower()]
#             xbmc.log('URLS: {}'.format(str(urls)))
#             fframes = []
#
#             for u in urls:
#                 xbmc.log('UUUUUUU: {}'.format(str(u)))
#                 # html = response_html(u, '72')
#                 # html = cloudflare_mode(u)
#                 # data = client.parseDOM(html, 'ol')[0]
#
#                 try:
#                     check = re.findall(r'.(S\d+E\d+).', u, re.I)[0]
#                     if check:
#                         check = True
#                         hdlr = re.compile(r'.(S\d+E\d+).', re.I)
#                         fframes += u
#                     else:
#                         check = re.findall(r'\.(part\d+)\.', u, re.DOTALL)[0]
#                         if check:
#                             check = True
#                             hdlr = re.compile(r'\.(part\d+)\.')
#                             fframes += u
#
#                 except IndexError:
#                     check = False
#             xbmc.log('FRAMES: {}'.format(str(fframes)))
#             if check:
#                 frames = sorted(fframes, key=lambda x: hdlr.search(x).group(1))
#             else:
#                 frames = fframes
#
#             for frame in frames:
#                 title = frame.split('/')[-1]
#                 host = GetDomain(frame)
#                 host = '[B][COLORcyan]{0}[/COLOR][/B]'.format(host.encode('utf-8'))
#                 title = '{0}-[B][COLORgold]{1}[/COLOR][/B]'.format(host, title.encode('utf-8'))
#                 cm = [
#                     (control.lang(32007).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)',),
#                     (control.lang(32008).encode('utf-8'),
#                      'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)',),
#                     (control.lang(32009).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=setviews)',)]
#                 downloads = True if control.setting('downloads') == 'true' and not (control.setting(
#                     'movie.download.path') == '' or control.setting('tv.download.path') == '') else False
#                 if downloads:
#                     cm.append((control.lang(32013).encode('utf-8'),
#                                'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=download&title=%s&img=%s&url=%s)' %
#                                (title.split('-')[1], img, frame))
#                               )
#                 addon.add_directory(
#                     {'mode': 'PlayVideo', 'url': frame, 'listitem': listitem, 'img': img, 'title': title, 'plot': plot},
#                     {'title': title, 'plot': plot}, cm, img=img, fanart=FANART, is_folder=False)
#         # frames = [i for i in frames if 'nfo1.' in i]
#         #     addon.add_directory({'mode': 'GetLinksPack', 'section': section, 'url': frames, 'img': img, 'plot': plot},
#         #                         {'title': title, 'plot': plot},
#         #                         [(control.lang(32007).encode('utf-8'),
#         #                           'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)',),
#         #                          (control.lang(32008).encode('utf-8'),
#         #                           'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)',),
#         #                          (control.lang(32009).encode('utf-8'),
#         #                           'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=setviews)',)],
#         #                         img=img, fanart=FANART)
#
#     # except BaseException:
#     #     control.infoDialog(
#     #         control.lang(32012).encode('utf-8'),
#     #         NAME, ICON, 5000)
#         control.content(int(sys.argv[1]), 'videos')
#         control.directory(int(sys.argv[1]))
#         view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


# def GetLinksPack(section, url, img, plot):
#     # try:
#         urls = eval(url)
#         xbmc.log('URLS: {}'.format(str(urls)))
#         frames = []
#         for u in urls:
#             # html = response_html(u, '72')
#             html = cloudflare_mode(u)
#             data = client.parseDOM(html, 'ol')[0]
#
#             try:
#                 check = re.findall(r'.(S\d+E\d+).', data, re.I)[0]
#                 if check:
#                     check = True
#                     hdlr = re.compile(r'.(S\d+E\d+).', re.I)
#                     frames += client.parseDOM(data, 'div')
#                 else:
#                     check = re.findall(r'\.(part\d+)\.', data, re.DOTALL)[0]
#                     if check:
#                         check = True
#                         hdlr = re.compile(r'\.(part\d+)\.')
#                         frames += client.parseDOM(data, 'div')
#
#             except IndexError:
#                 check = False
#
#         if check:
#             frames = sorted(frames, key=lambda x: hdlr.search(x).group(1))
#         else:
#             frames = frames
#
#         for frame in frames:
#             title = frame.split('/')[-1]
#             host = GetDomain(frame)
#             host = '[B][COLORcyan]{0}[/COLOR][/B]'.format(host.encode('utf-8'))
#             title = '{0}-[B][COLORgold]{1}[/COLOR][/B]'.format(host, title.encode('utf-8'))
#             cm = [(control.lang(32007).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)',),
#                   (control.lang(32008).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)',),
#                   (control.lang(32009).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=setviews)',)]
#             downloads = True if control.setting('downloads') == 'true' and not (control.setting(
#                 'movie.download.path') == '' or control.setting('tv.download.path') == '') else False
#             if downloads:
#                 cm.append((control.lang(32013).encode('utf-8'),
#                            'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=download&title=%s&img=%s&url=%s)' %
#                            (title.split('-')[1], img, frame))
#                           )
#             addon.add_directory(
#                 {'mode': 'PlayVideo', 'url': frame, 'listitem': listitem, 'img': img, 'title': title, 'plot': plot},
#                 {'title': title, 'plot': plot}, cm, img=img, fanart=FANART, is_folder=False)
#
#     # except BaseException:
#     #     control.infoDialog(
#     #         control.lang(32012).encode('utf-8'),
#     #         NAME, ICON, 5000)
#
#         control.content(int(sys.argv[1]), 'videos')
#         control.directory(int(sys.argv[1]))
#         view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


RELEASE_CACHE_DIR = os.path.join(control.dataPath, 'release-cache')
RELEASE_CACHE_HOURS = 48


def _release_cache_path(url):
    # slug identifies the release on every mirror/redirect of the site
    slug = _slug_from_url(url) or re.sub(r'[^a-zA-Z0-9_-]', '_', str(url))[-100:]
    # the slug often ends in the extension already; without this the key
    # doubled up ("<slug>.html.html") and the same release got two cache files
    slug = re.sub(r'\.html?$', '', str(slug), flags=re.I)
    return os.path.join(RELEASE_CACHE_DIR, slug + '.html')


# Words that appear in nearly every release name and so say nothing about which
# release a source link belongs to.
_RELEASE_STOPWORDS = ('web', 'webdl', 'webrip', 'webhd', 'hdtv', 'dvdrip', 'dvd',
                      'bluray', 'bdrip', 'brrip', 'remux', 'h264', 'h265', 'x264',
                      'x265', 'hevc', 'avc', 'aac', 'ac3', 'eac3', 'dts', 'ddp',
                      'proper', 'repack', 'internal', 'limited', 'extended',
                      'unrated', 'multi', 'subs', 'dubbed')


def _release_tokens(url):
    """Distinctive words of a release name, taken from its slug."""
    slug = _slug_from_url(url) or ''
    slug = re.sub(r'\.html?$', '', str(slug), flags=re.I)
    tokens = [t for t in re.split(r'[^a-z0-9]+', slug.lower())
              if len(t) >= 3 and re.search('[a-z]', t) and t not in _RELEASE_STOPWORDS]
    return tokens


def _sources_belong_to(url, sources):
    """Do these links look like they belong to the release we asked for?

    Guards the cache against the site's habit of answering a dead release URL
    with its homepage: that page is full of host links, just for OTHER
    releases, and caching it made AutoPlay play the wrong thing.
    """
    try:
        tokens = _release_tokens(url)
        if not tokens or not sources:
            return bool(sources)
        needed = max(2, int(len(tokens) * 0.6))
        hits = 0
        for link, _host in sources:
            name = re.sub(r'[^a-z0-9]+', '', link.rsplit('/', 1)[-1].lower())
            if sum(1 for t in tokens if t in name) >= needed:
                hits += 1
        matched = hits >= max(1, len(sources) // 2)
        if not matched:
            addon.log('RLSBB+: fetched page does not look like %s (%d/%d links match)'
                      % (url, hits, len(sources)))
        return matched
    except BaseException:
        return True


# A release page's real article is 100-900 KB because the comment thread holds
# most of the mirrors. Anything much smaller is a stub - the RSS excerpt, an
# error page, a partial response - and caching one silently replaced the full
# page with a handful of links.
MIN_USABLE_PAGE_BYTES = 40000


def _is_thin_excerpt(html):
    """True when this HTML is too small to be a real release article page."""
    try:
        return len(str(html or '')) < MIN_USABLE_PAGE_BYTES
    except BaseException:
        return True


def _is_site_page(body):
    """True when this is a page the scrapers can actually use.

    A dead domain does not have to fail: releasebb.net answers 200 on every
    path with a 5.6 KB "Redirecting..." shell, which used to look like a
    working site and leave the category empty. Every page this add-on scrapes
    is either an article (<article>, ~130 KB) or a front/category listing
    (categories-2, ~180 KB); neither marker and under the article-size floor
    means it is not the site.
    """
    body = str(body or '')
    if len(body) >= MIN_USABLE_PAGE_BYTES:
        return True
    return '<article' in body or 'categories-2' in body


def read_release_cache(url):
    """Cached article HTML for this release, or None when missing/expired.

    A cached page that yields no sources is deleted and treated as a miss: that
    is how a bad fetch used to stick around and make a release look empty
    forever.
    """
    try:
        path = _release_cache_path(url)
        if not os.path.isfile(path):
            return None
        if time.time() - os.path.getmtime(path) > RELEASE_CACHE_HOURS * 3600:
            os.remove(path)
            return None
        with open(path, 'rb') as fh:
            html = fh.read()
        html = six.ensure_text(html, encoding='utf-8', errors='ignore')
        # Heal the box: drop any cache entry written by an older build that
        # stored an RSS excerpt instead of the article page. Keeping it would
        # keep serving a release with a fraction of its links.
        if _is_thin_excerpt(html):
            addon.log('RLSBB+: cached page for %s is only %d bytes (an old '
                      'RSS excerpt) - dropping it and refetching' % (url, len(html)))
            try:
                os.remove(path)
            except OSError:
                pass
            return None
        if not collect_sources(html):
            addon.log('RLSBB+: cached page for %s has no sources - dropping it' % url)
            try:
                os.remove(path)
            except OSError:
                pass
            return None
        addon.log('RLSBB+: cache hit for %s (%s, %d bytes)'
                  % (url, os.path.basename(path), len(html)))
        return html
    except BaseException:
        return None


def _is_gone_page(html, release_url):
    """True when the site answered with its front page instead of the article.

    A deleted post does not 404: rlsbb redirects it to the homepage, which
    arrives as a normal 200 with ~96 KB of HTML, so nothing downstream noticed.
    The deleted Tupac E01-E04 pack (2026-12-04) opened a folder listing two
    links off the front page (archive.org, scenerules.org) as if they were its
    sources. An article page always carries its own slug - in the canonical
    link and in the title - and an <article> element; the front page has none
    of the three.
    """
    try:
        if not html:
            return False
        # only the path segment counts: a bare site root is not a release
        parts = re.sub(r'^[a-z]+://', '', release_url.split('?')[0].split('#')[0])
        parts = parts.rstrip('/').split('/')
        if len(parts) < 2:
            return False
        slug = parts[-1]
        if slug.endswith('.html'):
            slug = slug[:-5]
        slug = slug.lower()
        if not slug:
            return False
        low = str(html).lower()
        if slug in low or '<article' in low:
            return False
        if re.search(r'rel=["\']canonical', low):
            return False
        return True
    except BaseException:
        return False


def write_release_cache(url, html):
    """Persist fetched article HTML so re-opening is instant and still works
    while the site is down (with a plain, minimal comment).

    Nothing is cached unless the page really is this release and really has
    sources: the site answers dead URLs with its homepage, and caching that
    left every later open of the release empty (or worse, playing a different
    release entirely).
    """
    try:
        if not html or not str(html).strip():
            return
        # Never cache a stub. The RSS excerpt is ~5 KB for a release whose real
        # page is ~171 KB, and caching it replaced the full page with a handful
        # of links - which is exactly how listings ended up showing 8-12 links.
        if _is_thin_excerpt(html):
            addon.log('RLSBB+: not caching %s - response is only %d bytes, '
                      'too small to be the article page'
                      % (url, len(str(html))))
            return
        sources = collect_sources(html)
        if not sources:
            addon.log('RLSBB+: not caching %s - page has no sources' % url)
            return
        if not _sources_belong_to(url, sources):
            addon.log('RLSBB+: not caching %s - page looks like a different release' % url)
            return
        if not os.path.isdir(RELEASE_CACHE_DIR):
            os.makedirs(RELEASE_CACHE_DIR)
        path = _release_cache_path(url)
        tmp = path + '.tmp'
        with open(tmp, 'wb') as fh:
            fh.write(six.ensure_binary(str(html), encoding='utf-8', errors='ignore'))
        os.rename(tmp, path)  # atomic-ish swap: no partial cache entries
    except BaseException:
        pass


def clear_release_cache():
    try:
        if os.path.isdir(RELEASE_CACHE_DIR):
            for f in os.listdir(RELEASE_CACHE_DIR):
                if f.endswith('.html'):
                    os.remove(os.path.join(RELEASE_CACHE_DIR, f))
    except BaseException:
        pass


def _slug_from_url(url):
    try:
        path = urlparse(url).path.strip('/')
        return path.split('/')[-1]
    except BaseException:
        return ''


def links_from_feed(url, section=None):
    """KEPT ONLY AS A LAST-RESORT FALLBACK - do not use this to fetch sources.

    History, because it is a trap: the RSS feed's <content:encoded> carries
    only the post's own summary markup, NOT the whole article page. For
    "Diners.Drive.Ins.And.Dives.S57E01" the feed excerpt is 5,461 bytes and
    yields 12 sources, while the real article page is 171,353 bytes and yields
    33 - the excerpt is missing every mirror the site's bot reposts in the
    comment thread, which is where most of the links live.

    Worse, that excerpt was being written to the release cache, so every later
    open of the release was served the 5 KB stub instead of the full page. That
    is why listings shrank to a handful of links no matter what the scraper
    was fixed to do. Sources now come from the article page only; this stays
    reachable purely so a release can still be opened if the article host is
    down, and write_release_cache() refuses to cache anything this thin.
    """
    slug = _slug_from_url(url)
    if not slug:
        return None
    base = site().rstrip('/')
    feeds = ['%s/feed/' % base]
    if section in ('movies', 'tv-shows'):
        feeds.insert(0, '%s/category/%s/feed/' % (base, section))
    headers = {'User-Agent': client.randomagent()}
    for feed in feeds:
        raw = client.request(feed, headers=headers, timeout='30')
        if not raw:
            continue
        raw = six.ensure_text(raw, encoding='utf-8', errors='ignore')
        for item in re.findall(r'<item>(.*?)</item>', raw, re.DOTALL):
            link = re.search(r'<link>(.*?)</link>', item, re.DOTALL)
            if not link or slug not in link.group(1):
                continue
            body = re.search(r'<content:encoded><!\[CDATA\[(.*?)\]\]></content:encoded>', item, re.DOTALL)
            if body and body.group(1):
                excerpt = '<div class="postContent">%s</div>' % body.group(1)
                if _is_thin_excerpt(excerpt):
                    addon.log('RLSBB+: RSS excerpt for %s is too thin to use '
                              '(%d bytes, %d sources) - need the article page'
                              % (slug, len(excerpt), len(collect_sources(excerpt))))
                    return None
                addon.log('RLSBB+: post found in RSS feed (%s)' % feed)
                return excerpt
    return None


# Listing-time replacement for resolveurl's HostedMediaFile(...).valid_url().
# Importing resolveurl parses 200+ resolver modules and costs ~8s on this box
# on every directory call, so it is only imported when a link is actually
# clicked (PlayVideo, AutoPlay, download, settings all import it themselves).
# This mirrors what valid_url() accepted for the site's posts: a hoster
# resolveurl can actually resolve, or a direct video-file URL on any host.
#
# Two very different kinds of hoster show up on the redesigned site:
#   * page-style hosts  (usersdrive.com/xxxx.html, frdl.io/xxxx/Film.mkv,
#     fileq.net/xxxx.html, clicknupload.click/...) - these need a resolver
#     plugin, so they are only playable if one is installed.
#   * direct-file hosts (nitroflare.com/view/ID/Film.mvk, turbobit.net/...mkv)
#     - the URL itself ends in a video extension, which resolveurl's universal
#     resolver plays even when no dedicated plugin exists.
# The list below is only the fallback for when resolveurl cannot be imported;
# when it can, _resolver_knows() asks the real thing which is far more truthful.
PLAYABLE_HOSTS = (
    # resolveurl ships a plugin for these
    'rapidgator.net', 'rg.to', 'uploady.io', 'dailyuploads.net', 'gofile.io',
    'filelions.to', 'filemoon.sx', 'voe.sx', 'vidmoly.me', 'savefiles.com',
    'streamtape.com', 'streamwish.to', 'doodstream.com', 'youtube.com',
    'youtu.be', 'filespayouts.com', 'filespayout.com',
    # no plugin, but the site posts direct .mkv/.mp4 URLs for them
    'nitroflare.com', 'turbobit.net', 'frdl.io', 'frdl.my', 'frdl.by',
    'fileq.net', 'clicknupload.click', 'clicknupload.red', 'down.mdiaload.com',
    'uploadao.com', 'mega4upload.net', 'down.fast-down.com', 'multiup.io',
    'vikingfile.com', 'hexload.com', 'ddownload.com',
)
PLAYABLE_EXTS = ('.mkv', '.mp4', '.m4v', '.avi', '.mov', '.ts', '.webm',
                 '.flv', '.wmv', '.mpg', '.mpeg')
# Upper bound on how many sources one release may contribute. Release pages
# really do post 300-500 links and most of them are distinct mirrors, so this
# is a safety net against a runaway page rather than a real limit; AutoPlay
# stops at the first source that plays, so a long list costs it nothing.
# It was 400, which quietly cut the busiest releases short - raised in
# 2.2.23, and clipping is now logged instead of silent.
SOURCE_LIMIT = 1000

# Hosts that appear in a release post but never host the video: the NFO and
# screenshot hosts the site uploads its notes and images to, the torrent search
# engine, and reference/metadata sites the summary links to. They pass the
# "does resolveurl know this host" test either because a debrid resolver claims
# them or because they host a direct file, so they need naming here.
#
# protected.to itself is NOT junk any more: its apex /f-... links are GATE
# links that hide the real hoster behind a challenge. They are kept (see
# GATE_HOSTS) and unwrapped at resolve time. Only the NFO and image subdomains
# stay here - those are metadata, never the video.
JUNK_HOSTS = (
    'nfo.protected.to',       # NFO / subtitle gate pages
    'img.protected.to',       # screenshots
    'limetorrents.info', 'limetorrents.lol',
    'imdb.com', 'thetvdb.com', 'tmdb.org', 'tvmaze.com', 'trakt.tv',
    'rlsdl.com', 'rarbg.to', '1337x.', 'torrent',
    # the broadcaster's own "watch this episode" page, linked for reference.
    # Not a source, and it has no file behind it.
    'foodnetwork.com',
)


# Hosts whose links are a wrapper, not a file: the page behind the link has to
# be opened (and its challenge solved) before the real hoster URL appears.
# They are resolved through unwrap_gate() before resolveurl sees the link.
GATE_HOSTS = (
    'protected.to',           # protected.to/f-<id> -> hoster page
)


def _is_gate(url):
    """True when this URL is a GATE link, not something resolveurl can play.

    The NFO/image subdomains are metadata and stay in JUNK_HOSTS; only the
    apex /f-... links are the gate.
    """
    try:
        h = (urlparse(url).netloc or '').lower().split(':')[0]
        if h.startswith('www.'):
            h = h[4:]
        if h.startswith(('nfo.', 'img.')):
            return False
        return any(h == d or h.endswith('.' + d) for d in GATE_HOSTS)
    except BaseException:
        return False


def _junk_host(url, host=''):
    """Is this link on a metadata host? Checks the FULL host, not GetDomain().

    GetDomain() returns the registered domain, so `nfo.protected.to` and
    `img.protected.to` both arrive as `protected.to` - which is now a GATE
    host, not junk. The exact subdomain is what separates an NFO/screenshot
    link from a gate link, so it has to be matched here.
    """
    try:
        full = (urlparse(url).netloc or '').lower().split(':')[0]
        for h in ((host or '').lower(), full):
            if h.startswith('www.'):
                h = h[4:]
            if h and any(h == d or h.endswith('.' + d) or d in h
                         for d in JUNK_HOSTS):
                return True
    except BaseException:
        pass
    return False


# host -> can resolveurl resolve it?  None means "not asked yet".
_RESOLVER_HOST_CACHE = {}


def _resolver_knows(host):
    """Ask the installed resolveurl which hosts it can resolve.

    Much more truthful than guessing: usersdrive/frdl/fileq/mdiaload style
    page links only play if a plugin is installed for them, and the box's
    plugin set changes when the user updates the resolver. Returns None when
    resolveurl cannot be imported (sandbox, resolver disabled), so the caller
    can fall back to the static list.
    """
    h = (host or '').lower()
    if h.startswith('www.'):
        h = h[4:]
    if not h:
        return False
    if h in _RESOLVER_HOST_CACHE:
        return _RESOLVER_HOST_CACHE[h]
    try:
        import resolveurl
        # relevant_resolvers loads every plugin module on first call, which is
        # slow; do it once and reuse the resulting class list afterwards.
        if not getattr(_resolver_knows, '_loaded', False):
            resolveurl.relevant_resolvers('x', include_universal=False,
                                          include_popups=True,
                                          include_disabled=True)
            _resolver_knows._loaded = True
            _resolver_knows._domains = set()
            from resolveurl.resolver import ResolveUrl, ResolveGeneric
            classes = (ResolveUrl.__subclasses__() +
                       ResolveGeneric.__subclasses__())
            for cls in classes:
                for d in (getattr(cls, 'domains', None) or []):
                    d = str(d).lower()
                    # A debrid resolver (Real-Debrid, AllDebrid, Torbox...)
                    # declares domains = ['*'], meaning "I only take my own
                    # cached links". Treating that as "everything resolves"
                    # would let every link on the page through.
                    if d == '*':
                        continue
                    _resolver_knows._domains.add(d)
        doms = _resolver_knows._domains
        answer = any(h == d or h.endswith('.' + d)
                     for d in doms)
    except BaseException:
        answer = None
    _RESOLVER_HOST_CACHE[h] = answer
    return answer


def _reachable(host):
    """Sort key: 0 when something on the box can actually resolve this host.

    Used to order the AutoPlay attempt list, NOT to decide what the user gets
    to see. resolveurl says None when it cannot be imported at all (sandbox,
    resolver disabled) - treat that as reachable so the sort degrades to plain
    quality order instead of burying everything.
    """
    h = (host or '').lower()
    if h.startswith('www.'):
        h = h[4:]
    try:
        return 0 if _resolver_knows(h) is not False else 1
    except Exception:
        return 0


def _is_playable(url, host):
    """Would resolveurl have accepted this link? Ask resolveurl when we can."""
    try:
        # a gate link is playable once it is unwrapped, even though resolveurl
        # knows nothing about the gate host itself
        if _is_gate(url):
            return True
        h = (host or '').lower()
        if h.startswith('www.'):
            h = h[4:]
        # NFO/image/torrent/reference hosts are never the video
        if _junk_host(url, h):
            return False
        # universal-resolver behaviour: a direct video file on any host plays
        # even with no dedicated plugin, and that is how most of the site's
        # nitroflare/frdl/mdiaload links work.
        if urlparse(url).path.lower().endswith(PLAYABLE_EXTS):
            return True
        known = _resolver_knows(h)
        if known is None:
            # resolveurl unavailable: fall back to the static host list
            return any(h == d or h.endswith('.' + d) for d in PLAYABLE_HOSTS)
        return bool(known)
    except BaseException:
        return False


def _source_cm(url):
    """Per-source context-menu entries: refuse this mirror, and reach the
    skip list. 'Skip this source' is the manual answer to AutoPlay handing
    back a file the user has already rejected."""
    q = quote_plus(str(url))
    return [('[COLOR red]Skip this source (never offer it again)[/COLOR]',
             'RunPlugin(plugin://%s/?mode=autoplay_skip&act=toggle&url=%s)'
             % (addon_id, q)),
            ('[COLOR gold]Skipped sources (un-skip one)[/COLOR]',
             'RunPlugin(plugin://%s/?mode=show_skipped)' % addon_id)]


def GetLinks(section, url, img, plot):  # Get Links
    try:
        from resources.lib.modules import init
        # html = response_html(url, '3')
        # Cache first: re-opening a release is instant and still works while
        # the site is down. Then the ARTICLE PAGE - the only place the full
        # link list lives. The RSS feed is deliberately not used here: it
        # returns just the post summary, which is why listings showed a dozen
        # links instead of the page full the site actually has.
        html = read_release_cache(url) or cloudflare_mode(url)
        if html and _is_gone_page(html, url):
            # The site answers a deleted post with its front page: say so
            # plainly instead of listing that page's links as this release's
            # sources (and instead of caching it - write_release_cache below
            # is never reached).
            addon.log('RLSBB+: %s is gone - the site answered with its homepage' % url)
            try:
                path = _release_cache_path(url)
                if os.path.isfile(path):
                    os.remove(path)
            except BaseException:
                pass
            control.infoDialog('[COLOR red]This release is gone from the site[/COLOR]  '
                               '[COLOR gold](pick another upload)[/COLOR]',
                               NAME, ICON, 6000)
            control.content(int(sys.argv[1]), 'videos')
            control.directory(int(sys.argv[1]))
            return
        if html:
            write_release_cache(url, html)
        # keep the release page URL: the loop below shadows 'url' with each
        # source link, and the Trailer context menu needs the page (its own
        # heading carries the exact youtube trailer link).
        release_url = url
        # listings sometimes arrive with plot 'N/A' (recommended row, RSS,
        # stale cache) - the article heading always has the real synopsis.
        if plot in (None, '', 'N/A') and html:
            plot = _release_plot(html) or plot

# AutoPlay entry: try each source until one plays.
        # is_folder MUST be True, and the container MUST be finalized below.
        # IsPlayable must stay unset, otherwise Kodi tries to PLAY the plugin
        # url and pops "Playback failed" before our code runs.
        # NOTE: do NOT flip this to is_folder=False to avoid the container
        # refresh. Without endDirectory Kodi holds its blue busy dialog open
        # for the whole invocation - and because the loop keeps running until
        # playback ends, the spinner stays up and input is dead for the entire
        # video. Finalizing the container immediately is what closes it.
        addon.add_directory(
            {'mode': 'autoplay', 'url': url, 'img': img, 'plot': plot},
            {'title': '[COLOR lime][B]> AUTOPLAY - try each source until one plays[/B][/COLOR]  [COLOR gold](Back/0 = stop all, menu button or X = skip this one)[/COLOR]'},
            allfun + [('[COLOR gold]Skipped sources (un-skip one)[/COLOR]',
                       'RunPlugin(plugin://%s/?mode=show_skipped)' % addon_id)],
            img=img, fanart=FANART, is_folder=True)
        if not html:
            # neither the feed nor the article page returned anything: say so
            # instead of silently showing an empty list
            addon.log('RLSBB+: no content for %s (article host down, post not in feed)' % url)
            control.infoDialog('[COLOR red]Release not reachable right now - try again shortly[/COLOR]',
                               NAME, ICON, 5000)
        metadata = GetMediaInfo(html)
        imdb_id = ExtractIMDB(html)
        if imdb_id:
            metadata['imdb_id'] = imdb_id

        # Format display name
        if metadata.get('year'):
            name = '%s (%s)' % (metadata['title'], metadata['year'])
        elif metadata.get('season'):
            name = '%s S%02dE%02d' % (metadata['title'], metadata['season'], metadata['episode'])
        else:
            name = metadata['title']
        # One scraper for both this listing and AutoPlay. They used to filter
        # differently, which is how the listing and the auto-play list drifted
        # apart and why one of them could show far fewer sources than the other.
        sources = collect_sources(html) if html else []
        addon.log('RLSBB+: GetLinks listing %d sources' % len(sources))
        links = []
        for url, host in sources:
            addon.log('******* %s : %s' % (host, url))
            title = url.rpartition('/')
            title = title[2].replace('.html', '')
            title = title.replace('.htm', '')
            # (archives never get this far - collect_sources drops .rar/.zip -
            # and a bare 'rar' replace used to mangle names like 'Library')
            title = title.replace('www.', '')
            title = title.replace('-', ' ')
            title = title.replace('_', ' ')
            title = title.replace('.', ' ')
            title = title.replace('480p', '[COLOR coral][B][I]480p[/B][/I][/COLOR]')
            title = title.replace('540p', '[COLOR coral][B][I]540p[/B][/I][/COLOR]')
            title = title.replace('720p', '[COLOR gold][B][I]720p[/B][/I][/COLOR]')
            title = title.replace('1080p', '[COLOR orange][B][I]1080p[/B][/I][/COLOR]')
            title = title.replace('1080i', '[COLOR orange][B][I]1080i[/B][/I][/COLOR]')
            title = title.replace('2160p', '[COLOR cyan][B][I]4K[/B][/I][/COLOR]')
            title = title.replace('.4K.', '[COLOR cyan][B][I]4K[/B][/I][/COLOR]')
            title = title.replace('mkv', '[COLOR gold][B][I]MKV[/B][/I][/COLOR] ')
            title = title.replace('avi', '[COLOR pink][B][I]AVI[/B][/I][/COLOR] ')
            title = title.replace('mp4', '[COLOR purple][B][I]MP4[/B][/I][/COLOR]')
            host = host.replace('youtube.com', '[COLOR red][B][I]Movie Trailer[/B][/I][/COLOR]')
            if 'railer' in host:
                title = host + ' : ' + title
                metadata_json = json.dumps(metadata) if metadata else None
                addon.add_directory(
                    {'mode': 'PlayVideo', 'url': url, 'metadata': metadata_json, 'img': img, 'title': name,
                     'plot': plot},
                    {'title': title, 'plot': plot},
                    [(control.lang(32007).encode('utf-8'),
                      'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)',),
                     (control.lang(32008).encode('utf-8'),
                      'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)',),
                     (control.lang(32009).encode('utf-8'),
                      'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=setviews)',)]
                    + _source_cm(url),
                    img=img, fanart=FANART, is_folder=False)
            else:
                links.append((host, title, url, name))

        if control.setting('test.links') == 'true':
            for item in _run_link_tests(links):
                link, title, name = item[0], item[1], item[2]
                cm = [
                    (control.lang(32007).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)',),
                    (control.lang(32008).encode('utf-8'),
                     'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)',),
                    (control.lang(32009).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=setviews)',)]
                cm = cm + _source_cm(link)
                downloads = True if control.setting('downloads') == 'true' and not (control.setting(
                    'movie.download.path') == '' or control.setting('tv.download.path') == '') else False
                if downloads:
                    # frame = resolveurl.resolve(link)
                    cm.append((control.lang(32013).encode('utf-8'),
                               'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=download&title=%s&img=%s&url=%s)' %
                               (name, img, link))
                              )
                metadata_json = json.dumps(metadata) if metadata else None
                t_kind = 'tv' if (metadata or {}).get('season') else 'movie'
                cm = [_trailer_cm(name, t_kind, (metadata or {}).get('year'), release_url)] + cm
                addon.add_directory(
                    {'mode': 'PlayVideo', 'url': link, 'metadata': metadata_json, 'img': img, 'title': name, 'plot': plot},
                    {'title': title, 'plot': plot}, cm, img=img, fanart=FANART, is_folder=False)

        else:
            for item in links:
                host, title, link, name = item[0], item[1], item[2], item[3]
                title = '%s - %s' % (host, title)
                cm = [
                    (control.lang(32007).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)',),
                    (control.lang(32008).encode('utf-8'),
                     'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)',),
                    (control.lang(32009).encode('utf-8'), 'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=setviews)',)]
                cm = cm + _source_cm(link)
                downloads = True if control.setting('downloads') == 'true' and not (control.setting(
                    'movie.download.path') == '' or control.setting('tv.download.path') == '') else False
                if downloads:
                    cm.append((control.lang(32013).encode('utf-8'),
                               'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=download&title=%s&img=%s&url=%s)' %
                               (name, img, link))
                              )
                metadata_json = json.dumps(metadata) if metadata else None
                t_kind = 'tv' if (metadata or {}).get('season') else 'movie'
                cm = [_trailer_cm(name, t_kind, (metadata or {}).get('year'), release_url)] + cm
                addon.add_directory(
                    {'mode': 'PlayVideo', 'url': link, 'metadata': metadata_json, 'img': img, 'title': name, 'plot': plot},
                    {'title': title, 'plot': plot}, cm, img=img, fanart=FANART, is_folder=False)

    except BaseException:
        control.infoDialog(control.lang(32012).encode('utf-8'), NAME, ICON, 5000)

    control.content(int(sys.argv[1]), 'videos')
    control.directory(int(sys.argv[1]))
    view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


def cloudflare_mode(url, timeout='60', attempts=2):
    """Fetch a page with a tolerant timeout and a couple of retries.

    The article host (post.rlsbb.in) regularly takes 20-60s to answer and
    intermittently returns 502; both look like "no response" to the client.
    The default client timeout is 20s, which is shorter than the site's own
    latency, so a slow-but-working page used to fail every time.

    The domain is not this function's problem: mirrors.get() asks the domain
    that last answered and, when that one stops answering, the site's other
    domains - so a site URL built on a dead domain still loads. A URL that is
    not the site's (a hoster probe) is fetched as it is. `_is_site_page` is what
    makes a parked "Redirecting..." domain count as down instead of empty.
    """
    headers = {'User-Agent': client.randomagent()}
    result = mirrors.get(url, headers=headers, timeout=timeout, attempts=attempts,
                         accept=_is_site_page)
    if not result:
        # still unreachable: degrade gracefully instead of crashing the listing
        addon.log('RLSBB+: site unreachable (no answer for %s)' % url)
        return ''
    result = six.ensure_text(result, encoding='utf-8', errors='ignore')

    return result


##########################
######## TRAILER #########
##########################
# Long-press context menu: resolve a movie/show trailer via TMDB (key-free) and
# play it through the YouTube addon (HD/DASH where available).
TMDB_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
           '(KHTML, like Gecko) Chrome/126.0 Safari/537.36')


def _parse_release_name(name):
    # "The.Matrix.1999.1080p.BluRay..." / "Breaking.Bad.S01E01.720p" -> ("The Matrix", "1999")
    n = re.sub(r'\[[^\]]*\]|\{[^\}]*\}', '', str(name))  # strip color/bb tags
    n = re.sub(r'[._]+', ' ', n)
    if ' ' not in n:
        n = n.replace('-', ' ')  # rlsbb slug style: dark-hollow-2026-1080p-...
    n = re.sub(r'\s+', ' ', n).strip()
    # year first (lazy title + 19xx/20xx token + optional tail)
    m = re.match(r'^(.*?)[\s\(\[]((?:19|20)\d{2})(?:[\s\)\]].*)?$', n)
    if m and m.group(1).strip():
        return m.group(1).strip(' -_'), m.group(2)
    # no year: cut quality / source / episode junk from the end
    n = re.split(r'\s+(?:1080p|1080i|720p|720i|2160p|480p|540p)\b', n, flags=re.I)[0]
    n = re.split(r'\s+(?:BluRay|Blu-Ray|WEB-DL|WEBRip|WEB|HDTV|REMUX|HDRip|BRRip|BDRip|DVDRip)\b', n, flags=re.I)[0]
    n = re.split(r'\s+[sS]\d{1,2}[eE]\d{1,2}\b', n)[0]
    return n.strip(' -_'), None


def _is_tv_release(name):
    return bool(re.search(r'[\.\s][sS]\d{1,2}[eE]\d{1,2}([\.\s]|$)', str(name)))


def _tmdb_trailer_id(title, year, kind):
    q = quote_plus(title.strip())
    surl = 'https://www.themoviedb.org/search/%s?query=%s' % (kind, q)
    html = client.request(surl, headers={'User-Agent': TMDB_UA})
    addon.log('TRAILER: search %s -> %s bytes' % (surl, len(html) if html else 'None'))
    if not html:
        return None
    html = six.ensure_text(html, encoding='utf-8', errors='ignore')
    ids = re.findall(r'href="/%s/(\d+)[^"]*"' % kind, html)
    if not ids:
        return None
    # prefer a result whose release year matches (window check around each link)
    tmdb_id = ids[0]
    if year:
        for i, tm in enumerate(re.finditer(r'href="/%s/(\d+)[^"]*"' % kind, html)):
            window = html[tm.start():tm.start() + 600]
            if str(year) in window:
                tmdb_id = tm.group(1)
                break
    vurl = 'https://www.themoviedb.org/%s/%s/videos' % (kind, tmdb_id)
    addon.log('TRAILER: tmdb_id=%s videos url=%s' % (tmdb_id, vurl))
    vhtml = client.request(vurl, headers={'User-Agent': TMDB_UA})
    addon.log('TRAILER: videos page -> %s bytes' % (len(vhtml) if vhtml else 'None'))
    if not vhtml:
        return None
    vhtml = six.ensure_text(vhtml, encoding='utf-8', errors='ignore')
    vids = re.findall(r'/(?:video|watch\?v=|embed/)([A-Za-z0-9_-]{11})', vhtml) or \
           re.findall(r'data-id="([A-Za-z0-9_-]{11})"', vhtml)
    if not vids:
        return None
    # rank candidates: official > trailer > 4K/1080 labels
    def _score(mo):
        window = vhtml[mo.start():mo.start() + 400].lower()
        s = 0
        if 'official' in window:
            s += 4
        if 'trailer' in window:
            s += 3
        if '4k' in window or '2160' in window:
            s += 2
        if '1080' in window:
            s += 1
        return s
    best, best_s = vids[0], -1
    for vid in dict.fromkeys(vids):
        mo = re.search(vid, vhtml)
        s = _score(mo) if mo else 0
        if s > best_s:
            best, best_s = vid, s
    return best


def _site_trailer_id(url):
    """Direct YouTube trailer link from the release page itself.

    The article heading carries '<a href="https://www.youtube.com/watch?v=..."
    >Trailer</a>' (and the per-variant 'Links:' rows often repeat it). This is
    the ground truth for THIS release - unlike the TMDB lookup, which needs a
    reachable themoviedb.org and a correct title/year guess.
    """
    try:
        html = read_release_cache(url) or cloudflare_mode(url, timeout='30')
        if not html:
            return None
        if isinstance(html, bytes):
            html = html.decode('utf-8', 'ignore')
        vids = []
        # anchors whose visible text says Trailer (heading or variant Links row)
        for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>\s*Trailer\s*</a>', html, re.I):
            v = re.search(r'(?:youtube\.com/watch\?(?:[^#]*&)?v=|youtu\.be/)([A-Za-z0-9_-]{11})', m.group(1))
            if v and v.group(1) not in vids:
                vids.append(v.group(1))
        if not vids:
            # any other youtube link sitting in the heading area
            head = re.search(r'<div class="entry-content">(.+?)(?:<p[^>]*>\s*<strong>Links:|</article>)', html, re.DOTALL)
            if head:
                for v in re.finditer(r'youtube\.com/watch\?(?:[^#]*&)?v=([A-Za-z0-9_-]{11})', head.group(1)):
                    if v.group(1) not in vids:
                        vids.append(v.group(1))
        addon.log('TRAILER: site links for %s -> %s' % (url, vids))
        return vids[0] if vids else None
    except BaseException:
        return None


# SmartTube app ids, most specific first: the SmartTube-Tech fork, then the
# stock SmartTube channels (current org.smarttube.* ids and the older
# com.liskovsoft.* ones). Kodi's StartAndroidActivity needs the exact id of an
# installed app; the wrong one fails with "ExceptionOccurred launching <id>".
SMARTTUBE_PACKAGES = ('org.smarttube.tech', 'org.smarttube.stable', 'org.smarttube.beta',
                      'com.liskovsoft.smarttubetv', 'com.liskovsoft.smarttubetv.beta')


def _android_packages():
    """Ids of the apps installed on this Android device (empty set elsewhere).

    Kodi lists them as files under androidapp://sources/apps/
    (AndroidAppDirectory.cpp); xbmcvfs.listdir() returns the package ids.
    """
    try:
        import xbmcvfs
        _dirs, files = xbmcvfs.listdir('androidapp://sources/apps/')
        return set(f.strip('/') for f in files if f)
    except Exception:
        return set()


def _smarttube_package():
    """The installed SmartTube app to hand trailers to, or None."""
    custom = (control.setting('trailer_smarttube_pkg') or '').strip()
    if custom and custom.lower() != 'auto':
        return custom
    apps = _android_packages()
    for pkg in SMARTTUBE_PACKAGES:
        if pkg in apps:
            return pkg
    for pkg in sorted(apps):
        if 'smarttube' in pkg.lower():
            return pkg
    return None


def resolve_trailer(name, year=None, kind=None, show_dialog=True, url=None):
    try:
        if not kind:
            kind = 'tv' if _is_tv_release(name) else 'movie'
        if not year:
            _, year = _parse_release_name(name)
        title, _ = _parse_release_name(name)
        addon.log('TRAILER: name=%r -> title=%r year=%r kind=%s' % (name, title, year, kind))
        # 1) the release page's own Trailer link: exact video for this release
        vid = _site_trailer_id(url) if url else None
        addon.log('TRAILER: site lookup -> %s' % vid)
        # 2) TMDB fallback (needs themoviedb.org reachable + title guess)
        if not vid:
            vid = _tmdb_trailer_id(title, year, kind)
            addon.log('TRAILER: tmdb lookup -> %s' % vid)
        if not vid:
            if show_dialog:
                control.infoDialog('No trailer found for "' + title + '"', NAME, ICON, 4000)
            return
        if show_dialog:
            control.infoDialog('Playing trailer: ' + title, NAME, ICON, 2500)
        player = (control.setting('trailer_player') or 'SmartTube').strip().lower()
        addon.log('TRAILER: playing %s via player-setting=%r' % (vid, player))
        sm_pkg = None if 'youtube' in player else _smarttube_package()
        if 'youtube' not in player and not sm_pkg:
            addon.log('TRAILER: no SmartTube app installed - playing through the YouTube addon')
        if sm_pkg:
            # SmartTube (Android app): ad-free, up to 4K; launches over Kodi,
            # return to Kodi with the home/back button on the remote. The app
            # id is detected, so SmartTube-Tech (org.smarttube.tech) works too
            addon.log('TRAILER: launching %s' % sm_pkg)
            xbmc.executebuiltin('Dialog.Close(all,true)')
            xbmc.executebuiltin('StartAndroidActivity("%s","android.intent.action.VIEW","","https://www.youtube.com/watch?v=%s")' % (sm_pkg, vid))
        else:
            # in-Kodi playback through the official YouTube addon
            xbmc.executebuiltin('PlayMedia(plugin://plugin.video.youtube/play/?video_id=%s)' % vid)
    except BaseException:
        if show_dialog:
            control.infoDialog('Trailer lookup failed', NAME, ICON, 4000)


def _trailer_cm(name, kind=None, year=None, url=None):
    # context-menu item that replaces "Play next" position (addon items render on top)
    return ('[COLOR lime]Trailer[/COLOR]',
            'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=play_trailer&t_title=%s&t_year=%s&t_kind=%s&t_url=%s)'
            % (quote_plus(str(name)), quote_plus(str(year or '')), quote_plus(str(kind or '')),
               quote_plus(str(url or ''))))


##########################
###### EZTV TV ###########
##########################
eztv_base = control.setting('eztv.domain')
eztv_base = 'https://%s' % eztv_base.lower()


def eztv_menu():
    addon.add_directory({'mode': 'eztv_latest'}, {'title': 'Latest Releases'}, allfun,
                        img=IconPath + 'eztv.png', fanart=FANART)
    addon.add_directory({'mode': 'eztv_calendar', 'url': urljoin(eztv_base, '/calendar')},
                        {'title': 'Calendar'}, allfun, img=IconPath + 'eztv.png', fanart=FANART)
    addon.add_directory({'mode': 'eztv_search'}, {'title': 'Search'}, allfun,
                        img=IconPath + 'eztv.png', fanart=FANART)
    control.content(int(sys.argv[1]), 'addons')
    control.directory(int(sys.argv[1]))
    view.setView('addons', {'skin.estuary': 55, 'skin.confluence': 500})


def eztv_latest(url):
    html = client.request(eztv_base)
    posts = client.parseDOM(html, 'tr', attrs={'class': 'forum_header_border'})
    for post in posts:
        infos = dom.parse_dom(post, 'a')[1]
        title = infos.attrs['title'].encode('utf-8')
        page_link = infos.attrs['href']
        page_link = urljoin(eztv_base, page_link) if page_link.startswith('/') else page_link
        magnet = re.findall(r'href="(magnet:.+?)"', post, re.DOTALL)[0]
        addon.add_directory({'mode': 'open_page', 'url': page_link, 'img': img, 'plot': 'N/A'},
                            {'title': title}, allfun, img=img, fanart=FANART)

    try:
        np = dom.parse_dom(html, 'a', req='href')
        np = [i.attrs['href'] for i in np if 'next page' in i.content][0]
        np = urljoin(eztv_base, np)
        addon.add_directory({'mode': 'eztv_latest', 'url': np},
                            {'title': control.lang(32010).encode('utf-8')},
                            img=IconPath + 'eztv.png', fanart=FANART)
    except BaseException:
        pass

    control.content(int(sys.argv[1]), 'videos')
    control.directory(int(sys.argv[1]))
    view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


def eztv_calendar(url):
    html = client.request(url)
    tables = client.parseDOM(html, 'table', attrs={'class': 'forum_header_border'})[1:]
    for table in tables:
        day = client.parseDOM(table, 'td', attrs={'class': 'forum_thread_header'})[0]
        day = '[B][COLORgold]{}[/B][/COLOR]'.format(day.strip().upper())
        addon.add_item({}, {'title': day}, allfun, img=IconPath + 'eztv.png', fanart=FANART)

        items = client.parseDOM(table, 'tr', attrs={'name': 'hover'})
        items = [i for i in items if 'alt="' in i]
        items = [(client.parseDOM(i, 'a', ret='href')[0],
                  client.parseDOM(i, 'img', ret='src')[0],
                  client.parseDOM(i, 'img', ret='alt')[0]) for i in items if i]
        for page_link, poster, name in items:
            poster = urljoin(eztv_base, poster) if poster.startswith('/') else poster
            page_link = urljoin(eztv_base, page_link) if page_link.startswith('/') else page_link
            addon.add_directory({'mode': 'open_show', 'url': page_link, 'img': poster, 'plot': 'N/A'},
                                {'title': name.encode('utf-8')}, allfun, img=poster, fanart=FANART)

    control.content(int(sys.argv[1]), 'videos')
    control.directory(int(sys.argv[1]))
    view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


def open_show(url):
    # xbmc.log('URLLLLL: {}'.format(url))
    html = client.request(url)
    try:
        alts = client.parseDOM(html, 'tr', attrs={'class': 'forum_header_border'})
        alts = [dom.parse_dom(str(i), 'a', req=['href', 'title'])[1] for i in alts if alts]

        for alt in alts:
            link, title = alt.attrs['href'], alt.attrs['title']
            link = urljoin(eztv_base, link) if link.startswith('/') else link
            title = '[COLORgold]' + title + '[/COLOR]'
            addon.add_directory({'mode': 'open_page', 'url': link, 'img': img, 'plot': 'N/A'},
                                {'title': title}, allfun, img=img, fanart=FANART)
    except IndexError:
        pass

    control.content(int(sys.argv[1]), 'videos')
    control.directory(int(sys.argv[1]))
    view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


def open_episode_page(url):
    html = client.request(url)
    try:
        poster = client.parseDOM(html, 'td', attrs={'align': 'center'})
        poster = [i for i in poster if 'img src=' in i][0]
        poster = client.parseDOM(poster, 'img', ret='src')[0]
        poster = urljoin(eztv_base, poster) if poster.startswith('/') else poster
    except IndexError:
        poster = IconPath + 'eztv.png'
    try:
        img = client.parseDOM(html, 'a', attrs={'class': 'pirobox'}, ret='href')[0]
        img = 'https:' + img if img.startswith('//') else img
        img = img.replace('large', 'small')
    except IndexError:
        img = FANART
    try:

        magnet = re.findall(r'href="(magnet:.+?)"', html, re.DOTALL)[0]
        title = client.parseDOM(html, 'title')[0].split(' EZTV')[0]
        addon.add_video_item({'mode': 'PlayVideo', 'url': magnet, 'img': img},
                             {'title': title}, allfun, img=poster, fanart=img)
    except IndexError:
        control.infoDialog(
            '[COLOR red][B]No Magnet Link available![/B][/COLOR]\n'
            '[COLOR lime][B]Please try other title!![/B][/COLOR]', NAME, ICON, 5000)
        return

    try:
        alts = client.parseDOM(html, 'tr', attrs={'class': 'forum_header_border'})
        alts = [dom.parse_dom(str(i), 'a', req=['href', 'title'])[0] for i in alts if alts]

        for alt in alts:
            link, title = alt.attrs['href'], alt.attrs['title']
            link = urljoin(eztv_base, link) if link.startswith('/') else link
            title = '[COLORgold]' + title + '[/COLOR]'
            addon.add_directory({'mode': 'open_page', 'url': link, 'img': img, 'plot': 'N/A'},
                                {'title': title}, allfun, img=img, fanart=FANART)
    except IndexError:
        pass

    control.content(int(sys.argv[1]), 'videos')
    control.directory(int(sys.argv[1]))
    view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


def eztv_search():
    url = '{}/search/?q1={}&q2=&search=Search'
    search_url = '{}/search/{}'
    keyboard = xbmc.Keyboard()
    keyboard.setHeading(control.lang(32002).encode('utf-8'))
    keyboard.doModal()
    if keyboard.isConfirmed():
        _query = keyboard.getText()
        query = six.ensure_text(_query)
        # xbmc.log('QUERY-URL: {}'.format(query))
        query = query.replace(' ', '-')
        # get_link = client.request(url.format(query), output='location')
        search_url = search_url.format(eztv_base, query)
        # xbmc.log('SEARCH-URL: {}'.format(search_url))
        data = six.ensure_text(client.request(search_url))
        try:

            alts = client.parseDOM(data, 'tr', attrs={'class': 'forum_header_border'})
            alts = [dom.parse_dom(str(i), 'a', req=['href', 'title'])[1] for i in alts if alts]
            # xbmc.log('SEARCH-ALTSL: {}'.format(alts))
            for alt in alts:
                link, title = alt.attrs['href'], alt.attrs['title']
                link = urljoin(eztv_base, link) if link.startswith('/') else link
                title = '[COLORgold]' + title + '[/COLOR]'
                addon.add_directory({'mode': 'open_page', 'url': link, 'img': img, 'plot': 'N/A'},
                                    {'title': title}, allfun, img=img, fanart=FANART)
        except IndexError:
            pass
    else:
        return
    control.content(int(sys.argv[1]), 'videos')
    control.directory(int(sys.argv[1]))
    view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


def download(title, img, url):
    from resources.lib.modules import control
    control.busy()
    import json

    if url is None:
        return

    if _is_gate(url):
        solved, gate_err = unwrap_gate(url)
        if not solved:
            control.idle()
            xbmcgui.Dialog().ok(NAME, 'Download failed', 'The link is behind a challenge',
                                gate_err or 'Try it again')
            return
        url = solved

    try:
        import resolveurl
        url = resolveurl.resolve(url)
    except Exception:
        control.idle()
        xbmcgui.Dialog().ok(NAME, 'Download failed', 'Your service can\'t resolve this hoster', 'or Link is down')
        return
    try:
        headers = dict(parse_qsl(url.rsplit('|', 1)[1]))
    except:
        headers = dict('')

    content = re.compile(r'(.+?)\s+[\.|\(|\[]S(\d+)E\d+[\.|\)|\]]', re.I).findall(title)
    transname = title.translate(None, r'\/:*?"<>|').strip('.')
    transname = re.sub(r'\[.+?\]', '', transname)
    levels = ['../../../..', '../../..', '../..', '..']

    if len(content) == 0:
        dest = control.setting('movie.download.path')
        dest = control.transPath(dest)
        for level in levels:
            try:
                control.makeFile(os.path.abspath(os.path.join(dest, level)))
            except:
                pass
        control.makeFile(dest)
        dest = os.path.join(dest, transname)
        control.makeFile(dest)
    else:
        dest = control.setting('tv.download.path')
        dest = control.transPath(dest)
        for level in levels:
            try:
                control.makeFile(os.path.abspath(os.path.join(dest, level)))
            except:
                pass
        control.makeFile(dest)
        tvtitle = re.sub(r'\[.+?\]', '', content[0])
        transtvshowtitle = tvtitle.translate(None, r'\/:*?"<>|').strip('.')
        dest = os.path.join(dest, transtvshowtitle)
        control.makeFile(dest)
        dest = os.path.join(dest, 'Season %01d' % int(content[0][1]))
        control.makeFile(dest)

    ext = os.path.splitext(urlparse(url).path)[1][1:]
    if ext not in ['mp4', 'mkv', 'flv', 'avi', 'mpg']: ext = 'mp4'
    dest = os.path.join(dest, transname + '.' + ext)
    headers = quote_plus(json.dumps(headers))

    from resources.lib.modules import downloader
    control.idle()
    downloader.doDownload(url, dest, title, img, headers)


def response_html(url, cachetime):
    try:
        resulto = client.request(url)
        if resulto is None:
            html = cache.get(cloudflare_mode, int(cachetime), url)
        else:
            html = cache.get(client.request, int(cachetime), url)

        if html is None:
            xbmc.log('%s: response_html: fetch returned None for %s (site unreachable?)' % (NAME, url), xbmc.LOGERROR)
            control.infoDialog(control.lang(32011).encode('utf-8'), NAME, ICON, 5000)

        else:
            return html
    except BaseException:
        _oops_toast('response_html')


# Link tester ("test.links" setting): probes each release link so dead ones can
# be hidden. Bounded: at most LINK_TEST_WORKERS probes run at once, each probe
# gets LINK_PROBE_TIMEOUT seconds and a single attempt, and the whole pass gives
# up after LINK_TEST_TIMEOUT seconds - the listing waits for this pass, so the
# deadline IS how long opening a release can take. On the box 6 workers checked
# ~90 links in ~37 s; a release page posts 100-650 distinct uploads, so the
# probes are I/O-bound and run 12 wide, and anything unchecked at the deadline
# is listed anyway (size N/A) rather than hidden.
LINK_TEST_WORKERS = 12
LINK_TEST_TIMEOUT = 20
LINK_PROBE_TIMEOUT = '12'


def _run_link_tests(links):
    """Probe every release link and return the entries to list.

    This used to start one thread per link and join them all with no timeout,
    so the listing waited for the slowest dead host (up to two minutes each,
    all of them at once). Links still unchecked when the deadline passes are
    kept as unverified (size N/A) instead of disappearing from the listing.
    """
    pending = list(links)
    done = set()
    lock = threading.Lock()

    def _worker():
        while True:
            with lock:
                if not pending:
                    return
                item = pending.pop(0)
            try:
                link_tester(item)
            except BaseException as e:
                addon.log('LINK TEST: probe crashed for %r: %s' % (item, e))
            finally:
                with lock:
                    try:
                        done.add(item[2])
                    except (IndexError, TypeError):
                        pass

    workers = []
    for _ in range(min(LINK_TEST_WORKERS, len(links))):
        w = threading.Thread(target=_worker)
        w.daemon = True
        w.start()
        workers.append(w)
    deadline = time.time() + LINK_TEST_TIMEOUT
    for w in workers:
        w.join(max(0.0, deadline - time.time()))

    with lock:
        # past the deadline: hand out no more work, so the workers finish
        # their current probe and exit instead of keeping the plugin
        # invocation alive in the background
        del pending[:]
        shown = list(tested_links)
        checked = set(done)
    shown_links = set(entry[0] for entry in shown)
    for entry in links:
        if not isinstance(entry, (tuple, list)) or len(entry) != 4:
            continue                    # logged by the worker that got it
        host, title, link, name = entry
        if link in checked or link in shown_links:
            continue
        addon.log('LINK TEST: no answer before the deadline, kept unverified: %s' % link)
        shown.append((link, '%s|[COLORlime][B]N/A[/COLOR][/B]| - %s' % (host, title), name))
    return shown


def link_tester(item):
    try:
        host, title, link, name = item[0], item[1], item[2], item[3]
    except (IndexError, TypeError):
        addon.log('URL ERROR: malformed link entry: %r' % (item,))
        return
    try:
        # addon.log('URL Tested: [%s]: URL: %s ' % (host.upper(), link))
        na = ['has been deleted', 'file not found', 'file removed', 'sorry', 'step 1: select your plan']
        r = cloudflare_mode(link, timeout=LINK_PROBE_TIMEOUT, attempts=1)
        if not r:
            # no answer within the probe timeout: keep the link, unverified,
            # rather than hiding what the site posted
            addon.log('NO result (kept unverified): [%s]: URL: %s ' % (host.upper(), link))
            tested_links.append((link, '%s|[COLORlime][B]N/A[/COLOR][/B]| - %s' % (host, title), name))
        else:
            if any(i in r.lower() for i in na):
                addon.log('URL Removed: [%s]: URL: %s ' % (host.upper(), link))
                valid, size = False, 'N/A'
            else:
                if 'nitroflare' in host:
                    r = client.parseDOM(r, 'legend')[0]
                    # addon.log('@#@RESULT:%s' % r)
                elif 'rapidgator' in host:
                    r = re.findall('''(File size:.+?)MD5''', r, re.I | re.DOTALL)[0]
                    # addon.log('@#@RESULT:%s' % r)
                elif 'turbobit' in host:
                    r = client.parseDOM(r, 'title')[0]
                    r = r.replace('Мб', 'MB')
                    # addon.log('@#@RESULT:%s' % r)
                elif any(i in host.lower() for i in ['rockfile', 'clicknupload']):
                    r = 'N/A'
                elif 'openload' in host or 'oload' in host:
                    r = re.findall('''(File size:.+?)</div>''', r, re.I | re.DOTALL)[0]
                    # addon.log('@#@RESULT:%s' % r)
                else:
                    r = r
                try:
                    size = get_size(r)
                except:
                    size = 'N/A'
                valid, size = True, str(size)

            if valid:
                addon.log('URL PASSED: [%s]: URL: %s : SIZE: %s' % (host.upper(), link, size))
                title = '%s|[COLORlime][B]%s[/COLOR][/B]| - %s' % (host, size, title)
                tested_links.append((link, title, name))

    except BaseException:
        addon.log('URL ERROR: [%s]: URL: %s ' % (host.upper(), link))


def PlayVideo(url, title, img, plot, metadata=None):
    """
    Enhanced PlayVideo with full metadata support for subtitle addons
    """
    try:
        if _is_gate(url):
            solved, gate_err = unwrap_gate(url)
            if not solved:
                xbmcgui.Dialog().ok(NAME, 'Playback failed', 'The link is behind a challenge',
                                    gate_err or 'Try it again')
                return
            url = solved
        import resolveurl
        hmf = resolveurl.HostedMediaFile(url)
        resolved = hmf.resolve()

        # Create ListItem
        liz = xbmcgui.ListItem(title)
        liz.setArt({"icon": "DefaultVideo.png", "thumbnail": img, "poster": img})

        # Prepare infoLabels
        infoLabels = {
            "Title": title,
            "Plot": plot
        }

        # Add metadata if provided
        if metadata:
            # metadata = json.loads(metadata)
            # Clean title (without year/tags)
            if metadata.get('title'):
                infoLabels['Title'] = metadata['title']
                infoLabels['OriginalTitle'] = metadata['title']

            # Year (for movies)
            if metadata.get('year'):
                infoLabels['Year'] = metadata['year']

            # Season & Episode (for TV shows)
            if metadata.get('season'):
                infoLabels['Season'] = metadata['season']

            if metadata.get('episode'):
                infoLabels['Episode'] = metadata['episode']

            # IMDB ID (critical for subtitle matching)
            if metadata.get('imdb_id'):
                infoLabels['IMDBNumber'] = metadata['imdb_id']
                # Also set as unique ID (Kodi 17+)
                try:
                    liz.setUniqueIDs({'imdb': metadata['imdb_id']}, 'imdb')
                except:
                    pass  # Kodi 16 or earlier

            # Media type
            if metadata.get('content_type') == 'tvshow':
                infoLabels['MediaType'] = 'episode'
            else:
                infoLabels['MediaType'] = 'movie'

        # Set all info
        liz.setInfo(type="Video", infoLabels=infoLabels)
        liz.setProperty("IsPlayable", "true")
        liz.setPath(str(resolved))

        # Resolve the URL
        xbmcplugin.setResolvedUrl(int(sys.argv[1]), True, liz)

    except BaseException:
        control.infoDialog(
            '[COLOR red][B]Probably your service doesn\'t support this provider![/B][/COLOR]\n'
            '[COLOR lime][B]Please try a different link!![/B][/COLOR]', NAME, ICON, 5000)


##################################
########## AUTOPLAY #############
##################################


def _quality_tier(text):
    """Sort tier: 1080p and 720p first, then unknown, then low res, 4K last."""
    t = text.lower()
    if re.search(r'2160p|[\.\- ]4k[\.\- ]|uhd', t):
        return 4
    if re.search(r'1080[pi]', t):
        return 0
    if re.search(r'720[pi]', t):
        return 1
    if re.search(r'(540|480)[pi]', t) or 'dvdrip' in t or 'hdtv' in t:
        return 3
    return 2


def _looks_like_source(link):
    """Could this link be a stream source? One predicate, used both to pick the
    right container and (via collect_sources/GetLinks) to filter the result."""
    try:
        low = link.lower()
        if 'rlsbb.' in low or '/post.' in low:
            return False
        if any(x in low for x in ['.rar.', '.zip.', '.iso.', 'sample', 'zippyshare',
                                  'youtube', 'youtu.be']):
            return False
        if any(low.endswith(x) for x in ['.rar', '.zip', '.iso']):
            return False
        return _is_playable(link, GetDomain(link))
    except BaseException:
        return False


def _candidate_source_link(link):
    """Could this href be a stream mirror AT ALL? Shape only - no resolver.

    This deliberately does not ask resolveurl. The container gate used to
    call _looks_like_source(), which asks resolveurl whether the box can
    play a host - and the box has no plugin for usersdrive / frdl / fileq /
    mdiaload / clicknupload. A comment box full of those mirrors therefore
    failed the gate and the WHOLE BOX was discarded, taking every real link
    inside it with it (24 links on a real page). Whether a host is playable
    is an ORDERING question (see _reachable); it must never decide what the
    user can see.
    """
    try:
        low = str(link or '').strip().lower()
        if not low.startswith(('http://', 'https://')):
            return False
        # the site's own navigation, and the post's own page
        if 'rlsbb.' in low or '/post.' in low:
            return False
        # images the post body links to
        if re.search(r'\.(?:jpe?g|png|gif|webp|bmp|svg)(?:\?|$)', low):
            return False
        # trailers, samples and archives are never the episode
        if any(x in low for x in ['.rar.', '.zip.', '.iso.', 'sample',
                                  'zippyshare', 'youtube', 'youtu.be']):
            return False
        if any(low.split('?')[0].endswith(x) for x in ['.rar', '.zip', '.iso']):
            return False
        # metadata / NFO / reference hosts (imdb, tvdb, nfo.protected.to...)
        # A gate link (apex protected.to/f-...) is NOT junk and must survive.
        h = (GetDomain(low) or '').lower()
        if h.startswith('www.'):
            h = h[4:]
        if _junk_host(low, h):
            return False
        return True
    except BaseException:
        return False


def _fragments_with_sources(fragments):
    """Keep only fragments that really contain a source link.

    Counting *any* link is not good enough: the sidebar comment boxes are
    div.content blocks full of author/profile links, so they always looked
    like "the release container" and then yielded zero sources. But the test
    must be about the SHAPE of the links, not about whether this box can
    resolve them - see _candidate_source_link for why asking resolveurl here
    silently deleted real mirrors.
    """
    good = []
    for frag in fragments:
        try:
            hrefs = client.parseDOM(frag, 'a', ret='href')
        except Exception:
            hrefs = []
        if any(_candidate_source_link(h) for h in hrefs):
            good.append(frag)
    return good


def _release_containers(html):
    """HTML fragments that hold a release's source links, best first.

    The site keeps moving its markup, and on a current release page the links
    are spread over TWO places:

      1. the post body (div.entry-content / div.postContent) - the links the
         site posts itself, marked class="host-<name>";
      2. the comment thread - the site's own bot reposts every mirror there as
         plain "host: <url>" lines, which is where most of the extra links
         live (a typical page has ~25 in the body and several hundred in the
         comments).

    v2.2.16 scraped ONLY the anchors the site marks (class="host-<name>").
    That was the regression: a page carries hundreds of links and the site
    marks about a dozen, so ~90% of the real sources were thrown away and
    AutoPlay saw ~20 links instead of the hundreds it used to.

    So we return both regions, body first, and let the ordering in
    collect_sources() prefer the site's own links over comment reposts. If the
    theme changes again and neither region matches, fall back to the whole
    page: the per-link filters and _is_playable() still drop navigation, NFO,
    image and profile links, so a whole-page scan is safe, just less precise.
    """
    body, extra = [], []
    # 1. the post body across the themes the site has used
    for cls in ('entry-content', 'postContent', 'post-content'):
        try:
            body += [i.content for i in
                     dom.parse_dom(html, 'div', {'class': cls}) if i.content]
        except Exception:
            pass
    # 2. the comment boxes: div.content holds each comment body
    try:
        extra += [i.content for i in
                  dom.parse_dom(html, 'div', {'class': re.compile('content')}) if i]
    except Exception:
        pass
    # keep only fragments that really contain a playable source: the sidebar
    # comment boxes are full of author/profile links and would otherwise look
    # like "the release container" and then yield nothing
    good_body = _fragments_with_sources(body)
    good_extra = _fragments_with_sources(extra)
    if good_body or good_extra:
        return good_body + good_extra
    # 3. nothing recognisable: the whole page
    addon.log('RLSBB+: no release container matched, scanning the whole page')
    return [html]


def collect_sources(html):
    """Scrape all streamable host links from a release page (no trailers/rars)."""
    main = _release_containers(html)
    sources = []
    seen = set()
    # counters per filter stage: the site changes shape now and then, and
    # "no sources found" with no explanation is impossible to debug from a log
    stats = {'hrefs': 0, 'unknown_host': 0, 'internal': 0, 'archive': 0,
             'junk': 0, 'dupe': 0, 'no_resolver': 0, 'not_a_url': 0,
             'body': 0}
    for rank, item in enumerate(main):
        for link in client.parseDOM(item, 'a', ret='href'):
            stats['hrefs'] += 1
            host = GetDomain(link)
            # the post body and the comment thread carry form actions and
            # in-page anchors ("#respond") that used to be scraped as if they
            # were source links - they resolve to nothing
            if not link.startswith(('http://', 'https://')):
                stats['not_a_url'] = stats.get('not_a_url', 0) + 1
                continue
            if 'Unknown' in host:
                stats['unknown_host'] += 1
                continue
            low = link.lower()
            # internal site links are not sources (they caused 100+ junk
            # "no resolver" attempts per release in the autoplay loop)
            if 'rlsbb.' in low or '/post.' in low:
                stats['internal'] += 1
                continue
            if any(x in low for x in ['.rar.', '.zip.', '.iso.', 'sample', 'zippyshare',
                                      'youtube', 'youtu.be']):
                stats['archive'] += 1
                continue
            if any(low.endswith(x) for x in ['.rar', '.zip', '.iso']):
                stats['archive'] += 1
                continue
            # images and other static assets the post body links to
            if re.search(r'\.(?:jpe?g|png|gif|webp|bmp|svg)(?:\?|$)', low):
                stats['junk'] += 1
                continue
            # the same upload posted twice as /ID/Name.mkv and /ID/Name.mkv.html
            clean = low.split('?')[0].split('#')[0].rstrip('/')
            if clean.endswith('.html'):
                clean = clean[:-5]
            # Dedupe on the FULL host, not GetDomain(). GetDomain() returns the
            # registered domain only, so s3.fileq.net and down.mdiaload.com
            # both collapse onto fileq.net / mdiaload.com - and two genuinely
            # different files that merely share a filename were thrown away as
            # "the same one". The site's bot reposts the identical URL over and
            # over, which an exact key still collapses.
            #
            # The key is the whole PATH, file id included - not just the file
            # name. The site posts the same episode to one host several times
            # (rapidgator /file/<id-1>/Name.mkv, /file/<id-2>/Name.mkv, ...):
            # those are separate uploads, any of which may be the one still
            # alive, and keying on the name alone threw away 30 of the 110
            # mirrors on a real page (Bobby Flay's The Line S01E06).
            _p = urlparse(clean)
            _netloc = _p.netloc.lower()
            if _netloc.startswith('www.'):
                _netloc = _netloc[4:]
            key = (_netloc, _p.path)
            if link in seen or key in seen:
                stats['dupe'] += 1
                continue
            # DO NOT drop a link just because no resolver plugin is installed
            # for its host. That filter is what cut this release from the 238
            # links the page really has down to 26 - frdl/usersdrive/fileq/
            # mdiaload/clicknupload are most of a release's mirrors, and the
            # box simply has no plugin for them today. The user's own list
            # must show what the site posted. Whether a host is reachable is
            # an AutoPlay ORDERING question (see _reachable), not a
            # visibility one.
            # Gate links (protected.to/f-...) are deliberately NOT junk: the
            # (netloc, path) key above keeps each distinct upload, and the gate
            # wrapper has to survive to resolve time so unwrap_gate() can open
            # it. Only the NFO/image subdomains are dropped here.
            h = (host or '').lower()
            if h.startswith('www.'):
                h = h[4:]
            if _junk_host(link, h):
                stats['junk'] += 1
                continue
            stats['no_resolver'] = stats.get('no_resolver', 0) + \
                (0 if _resolver_knows(h) else 1)
            seen.add(link)
            seen.add(key)
            sources.append((link, host, rank))
    addon.log('RLSBB+: link filter %s -> %d sources' % (stats, len(sources)))
    # Order matters as much as the count: the links the site posts itself
    # (rank 0, the post body) are tried before the mirrors the bot reposts in
    # the comments, then 1080p/720p before lower qualities. The cap is
    # deliberately generous - a release page really does post hundreds of
    # links and AutoPlay walks them in this order, stopping at the first one
    # that plays, so a long list costs it nothing.
    sources = sorted(sources, key=lambda s: (_quality_tier(s[0]), s[2]))
    if len(sources) > SOURCE_LIMIT:
        addon.log('RLSBB+: %d mirrors found, listing the first %d'
                  % (len(sources), SOURCE_LIMIT))
    return [(link, host) for link, host, _rank in sources[:SOURCE_LIMIT]]


AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'

FSP_PATTERN = r'(?://|\.)(filespayouts?\.com)/(?:[a-z0-9]{2}/)?([0-9a-zA-Z]+)'


def filespayouts_resolve(page_url):
    """Resolve a filespayouts.com page URL to a direct stream URL.

    Proven free flow (no click, countdown is client-side only):
      1) POST op=download1 + method_free -> countdown page (op=download2 form)
      2) POST op=download2 (no wait, no cookies) -> 302 Location = direct stream
    Returns the playable URL or None. Used directly by AutoPlay and by the
    registered resolver class below.
    """
    from resolveurl import common as _ruc
    from resolveurl.lib import helpers as _ruh

    m = re.search(FSP_PATTERN, page_url, re.I)
    if not m:
        return None
    host, media_id = m.group(1), m.group(2)
    web_url = 'https://%s/%s' % (host, media_id)
    net = _ruc.Net()
    headers = {'User-Agent': AGENT, 'Referer': web_url}

    form1 = {'op': 'download1', 'usr_login': '', 'id': media_id,
             'fname': '', 'referer': '', 'method_free': '1'}
    try:
        html = net.http_POST(web_url, form1, headers=headers).content
    except Exception:
        html = ''

    form2 = {'op': 'download2', 'id': media_id, 'rand': '',
             'referer': web_url, 'method_free': '1',
             'method_premium': '', 'adblock_detected': '0'}
    m = re.search(r'name="rand"\s+value="([^"]*)"', html or '', re.I)
    if m:
        form2['rand'] = m.group(1)
    m = re.search(r'name="hash"\s+value="([^"]*)"', html or '', re.I)
    if m:
        form2['hash'] = m.group(1)

    r = net.http_POST(web_url, form2, headers=headers, redirect=False)
    direct = r.get_redirect_url()
    if direct and ('freefilehub' in direct or '/d/' in direct):
        headers.update({'verifypeer': 'false'})
        return direct + _ruh.append_headers(headers)

    html2 = ''
    try:
        html2 = r.content
    except Exception:
        pass
    m = re.search(r'href="(https?://[^"]+/d/[^"]+)"', html2 or '')
    if m:
        headers.update({'verifypeer': 'false'})
        return m.group(1) + _ruh.append_headers(headers)
    return None


def register_filespayouts_resolver():
    """Register a runtime ResolveURL resolver for filespayouts.com.

    Android scoped storage denies creating new files inside the resolveurl
    addon dir, so instead of shipping a plugin file we create the resolver
    class dynamically; resolveurl discovers resolvers via __subclasses__.
    """
    import resolveurl
    from resolveurl.resolver import ResolveUrl, ResolverError
    from resolveurl.lib import helpers

    for cls in ResolveUrl.__subclasses__():
        if getattr(cls, 'name', '') == 'FileSpayouts':
            return  # already registered this session

    class FileSpayoutsResolver(ResolveUrl):
        name = 'FileSpayouts'
        domains = ['filespayouts.com', 'filespayout.com']
        pattern = r'(?://|\.)(filespayouts?\.com)/(?:[a-z0-9]{2}/)?([0-9a-zA-Z]+)'

        def get_media_url(self, host, media_id):
            direct = filespayouts_resolve(self.get_url(host, media_id))
            if direct:
                return direct
            from resolveurl.resolver import ResolverError
            raise ResolverError('Video Link Not Found')

        def get_url(self, host, media_id):
            return self._default_get_url(host, media_id, 'https://{host}/{media_id}')

        @classmethod
        def _is_enabled(cls):
            # Kodi ignores Addon.setSetting for ids absent from settings.xml,
            # which would leave this resolver permanently "disabled"; self-enable.
            return True

        @classmethod
        def _get_priority(cls):
            return 100

    # (no settings pre-seed needed: the class self-enables via _is_enabled)


AUTOPLAY_CANCEL_FILE = os.path.join(control.dataPath, 'autoplay_cancel')
# A new AutoPlay run is refused while the last 0/STOP press is younger than
# this - see the check at the top of AutoPlay().
AUTOPLAY_RESTART_GUARD_S = 10


def _cancel_flag_age():
    """Seconds since the cancel flag was written, or None when unknown.

    The flag holds the time.time() it was written at (see
    _write_autoplay_cancel); the file's mtime is the fallback."""
    try:
        with open(AUTOPLAY_CANCEL_FILE, 'r') as fh:
            return max(0.0, time.time() - float(fh.read().strip()))
    except (OSError, ValueError):
        pass
    try:
        return max(0.0, time.time() - os.path.getmtime(AUTOPLAY_CANCEL_FILE))
    except OSError:
        return None
# touched while AutoPlay drives playback, so the service can stay out of it
AUTOPLAY_ACTIVE_FILE = os.path.join(control.dataPath, 'autoplay_active')
# per-release "this one is finished" markers. See _finish_release().
AUTOPLAY_DONE_DIR = os.path.join(control.dataPath, 'autoplay_done')
# How long a finished release refuses to start again. Kodi can re-enter the
# AUTOPLAY entry within a second or two of the video ending (see
# _clear_playlist_on_exit), so this only has to outlast that - but it is kept
# generous so a double-tap on the listing cannot restart it either.
AUTOPLAY_DONE_TTL = 180
# per-release "the user just stopped this" markers. See _autoplay_reopened().
AUTOPLAY_STOPPED_DIR = os.path.join(control.dataPath, 'autoplay_stopped')
# An AUTOPLAY route Kodi opens this soon after the user stopped the same
# release is Kodi re-listing the folder, not the user choosing it. One-shot.
AUTOPLAY_STOP_GUARD_S = 20

# --------------------------------------------------------------------------
# Skip list: "not this one, ever again".
#
# The user got the exact same file a second time and had no way to refuse it.
# AutoPlay always starts at the TOP of its list, so a file the user had
# already rejected came back as attempt #1 every single time - the skip list
# is what stops that. A skip is remembered on disk, keyed by a normalised
# URL, and can always be taken back (see mode=show_skipped).
SKIPPED_SOURCES_FILE = os.path.join(control.dataPath, 'skipped_sources.json')
SKIP_TTL = 14 * 24 * 3600        # a forgotten skip must not last forever
SKIP_MAX = 800                   # most-recent skips kept
# touched by the skip action while AutoPlay drives playback, so the loop can
# drop the source that is on screen and move to the next one.
AUTOPLAY_SKIP_FILE = os.path.join(control.dataPath, 'autoplay_skip')
# which source link the loop is on right now - the skip key (act=current) has
# no URL of its own, it skips whatever is on screen.
AUTOPLAY_CURRENT_FILE = os.path.join(control.dataPath, 'autoplay_current')
# the release page this AutoPlay run is walking - the service's auto-subtitles
# reads it, because the site's page slugs cannot reliably be rebuilt from a
# stream file name (long titles get abbreviated) and a wrong slug means the
# Subtitles link is never found at all
AUTOPLAY_RELEASE_FILE = os.path.join(control.dataPath, 'autoplay_release')


def _current_autoplay_source():
    """The source link AutoPlay is playing right now, or ''."""
    try:
        if not os.path.isfile(AUTOPLAY_CURRENT_FILE):
            return ''
        with open(AUTOPLAY_CURRENT_FILE, 'r') as fh:
            return fh.read().strip()
    except BaseException:
        return ''


def _note_autoplay_current(link):
    try:
        with open(AUTOPLAY_CURRENT_FILE, 'w') as fh:
            fh.write(link)
    except BaseException:
        pass


def _norm_source_url(url):
    """Comparable form of a source link.

    Lowercased, no query string, no fragment, no trailing slash and no
    '.html' wrapper - so /Name.mkv and /Name.mkv.html?token=1 are ONE skip,
    and a mirror cannot smuggle the same file back in with a query string.
    """
    try:
        u = str(url or '').strip().lower()
        if not u:
            return ''
        u = re.sub(r'[?#].*$', '', u).rstrip('/')
        if u.endswith('.html'):
            u = u[:-5]
        # the site reposts the same mirror under http and https; one skip
        # must cover both spellings
        for scheme in ('https://', 'http://'):
            if u.startswith(scheme):
                u = u[len(scheme):]
                break
        return u
    except BaseException:
        return str(url or '')


def load_skipped_sources():
    """{normalised url: expiry} of skipped sources, expired entries dropped."""
    try:
        with open(SKIPPED_SOURCES_FILE, 'r') as fh:
            data = json.loads(fh.read())
        if not isinstance(data, dict):
            return {}
        now = time.time()
        return dict((k, v) for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, (int, float))
                    and v > now)
    except BaseException:
        # A corrupt file must never break the plugin - an empty skip list is
        # the safe answer, and the next skip rewrites it.
        return {}


def save_skipped_sources(data):
    """Persist the skip list atomically (tmp + rename), newest first."""
    try:
        folder = os.path.dirname(SKIPPED_SOURCES_FILE)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        if len(data) > SKIP_MAX:
            data = dict(sorted(data.items(), key=lambda kv: kv[1],
                               reverse=True)[:SKIP_MAX])
        tmp = SKIPPED_SOURCES_FILE + '.tmp'
        with open(tmp, 'w') as fh:
            fh.write(json.dumps(data))
        os.rename(tmp, SKIPPED_SOURCES_FILE)
    except BaseException as e:
        addon.log('RLSBB+: skip list save failed: %s' % e)


def is_source_skipped(url):
    """Has the user refused this source before? True/False, never raises."""
    key = _norm_source_url(url)
    if not key:
        return False
    try:
        return key in load_skipped_sources()
    except BaseException:
        return False


def skip_source(url):
    key = _norm_source_url(url)
    if not key:
        return False
    data = load_skipped_sources()
    data[key] = time.time() + SKIP_TTL
    save_skipped_sources(data)
    addon.log('RLSBB+: source skipped: %s' % key)
    return True


def unskip_source(url):
    key = _norm_source_url(url)
    data = load_skipped_sources()
    if key in data:
        del data[key]
        save_skipped_sources(data)
        addon.log('RLSBB+: source un-skipped: %s' % key)
        return True
    return False


def toggle_source_skip(url):
    """Skip it, or take the skip back. True when it ends up skipped."""
    if is_source_skipped(url):
        unskip_source(url)
        return False
    skip_source(url)
    return True


def clear_skipped_sources():
    """Forget every skip (mode=autoplay_skip&act=clear)."""
    try:
        if os.path.isfile(SKIPPED_SOURCES_FILE):
            os.remove(SKIPPED_SOURCES_FILE)
        addon.log('RLSBB+: skip list cleared')
    except BaseException:
        pass


def _write_autoplay_skip(url):
    """Tell a running AutoPlay loop to drop this source and carry on.

    Same trick as the cancel flag: the loop polls the file, so the action
    works without the loop and the user sharing a process.
    """
    try:
        import codecs
        with codecs.open(AUTOPLAY_SKIP_FILE, 'w', 'utf-8') as f:
            f.write(_norm_source_url(url))
    except Exception as e:
        addon.log('RLSBB+: skip flag write failed: %s' % e)


def _autoplay_skip_check(link):
    """True when the user skipped THIS source during the current run.

    Deliberately not latched (unlike cancel): a skip means "not that one",
    never "stop everything". The flag is read and removed together so two
    skips in a row both land.
    """
    try:
        if not os.path.isfile(AUTOPLAY_SKIP_FILE):
            return False
        import codecs
        with codecs.open(AUTOPLAY_SKIP_FILE, 'r', 'utf-8') as f:
            wanted = f.read().strip()
        try:
            os.remove(AUTOPLAY_SKIP_FILE)
        except OSError:
            pass
    except BaseException:
        return False
    return bool(wanted) and wanted == _norm_source_url(link)

# A finished release must stay finished.
#
# This is the actual cause of "the video replays when it ends". An AutoPlay run
# builds a playlist that holds exactly ONE entry - the AUTOPLAY directory item
# itself. When the video ends, Kodi advances that playlist to the next item,
# finds the same AUTOPLAY entry, and runs it again from source 1, which starts
# the same release over. Stopping playback by hand did not help either: Kodi
# still had the entry queued and would advance into it again.
#
# Two defences, because either alone leaves a gap:
#   1. _clear_playlist_on_exit() empties the playlist when AutoPlay finishes,
#      so there is nothing left for Kodi to advance into.
#   2. the done-marker makes a re-entry within AUTOPLAY_DONE_TTL refuse to
#      play, which also covers the case where Kodi re-enters faster than we
#      can clear the playlist.


def _autoplay_done_path(url):
    slug = _slug_from_url(url) or re.sub(r'[^a-zA-Z0-9_-]', '_', str(url))[-100:]
    return os.path.join(AUTOPLAY_DONE_DIR, str(slug)[:120] + '.done')


def _autoplay_recently_finished(url):
    """True when this release just finished and must not start again."""
    try:
        path = _autoplay_done_path(url)
        if not os.path.isfile(path):
            return False
        age = time.time() - os.path.getmtime(path)
        return age < AUTOPLAY_DONE_TTL
    except Exception:
        return False


def _mark_release_finished(url):
    """Record that this release is done, so it cannot immediately replay."""
    try:
        if not os.path.isdir(AUTOPLAY_DONE_DIR):
            os.makedirs(AUTOPLAY_DONE_DIR)
        with open(_autoplay_done_path(url), 'w') as fh:
            fh.write(str(time.time()))
    except Exception as e:
        addon.log('AUTOPLAY: could not write done-marker: %s' % e)


# A stopped release must stay stopped, too.
#
# AUTOPLAY is a FOLDER (see GetLinks): choosing it opens the folder, the run
# finalises the empty listing at once and plays from inside it. So while the
# video plays, Kodi's Videos window is sitting INSIDE the AUTOPLAY folder, and
# when playback stops (or ends) Kodi re-lists the folder it returns to - which
# runs AutoPlay again from source 1, for the same release. Box log 2026-10-15
# 08:11: STOP, "stopped by user", and with no key pressed "AUTOPLAY: 539
# sources ... trying (1/539)" - the episode started over; same on the next
# STOP. A video that ENDED was already refused by the done-marker; a stopped
# one is deliberately not marked finished, so it started over.
#
# Two checks, either one is enough:
#   1. Container.FolderPath. While a folder is being listed, Kodi still shows
#      the one it is leaving: choosing AUTOPLAY from the release list -> the
#      release list's path; Kodi re-listing the AUTOPLAY folder -> this very
#      route. Read BEFORE endOfDirectory: after it Kodi switches the path.
#   2. a one-shot per-release stop marker, for when the infolabel is empty or
#      the re-entry comes some other way: a route Kodi opened within
#      AUTOPLAY_STOP_GUARD_S of the stop is refused.
# The marker is consumed either way, so choosing AUTOPLAY again plays normally.


def _autoplay_route_url(path):
    """The release url when `path` is this add-on's AUTOPLAY route, else None."""
    try:
        p = urlparse(str(path or ''))
        if p.scheme != 'plugin' or p.netloc.lower() != addon_id.lower():
            return None
        q = dict(parse_qsl(p.query))
        if q.get('mode') != 'autoplay':
            return None
        return q.get('url') or None
    except Exception:
        return None


def _same_release(a, b):
    def _n(u):
        return unquote_plus(str(u or '')).strip().rstrip('/').lower()
    return bool(a) and bool(b) and _n(a) == _n(b)


def _autoplay_stopped_path(url):
    slug = _slug_from_url(url) or re.sub(r'[^a-zA-Z0-9_-]', '_', str(url))[-100:]
    return os.path.join(AUTOPLAY_STOPPED_DIR, str(slug)[:120] + '.stopped')


def _mark_release_stopped(url):
    """Record when the user stopped this release (see _autoplay_reopened)."""
    try:
        if not os.path.isdir(AUTOPLAY_STOPPED_DIR):
            os.makedirs(AUTOPLAY_STOPPED_DIR)
        with open(_autoplay_stopped_path(url), 'w') as fh:
            fh.write(str(time.time()))
    except Exception as e:
        addon.log('AUTOPLAY: could not write stop-marker: %s' % e)


def _take_release_stopped(url):
    """When this release was last stopped (time.time()), or None. The marker
    is removed: it answers once."""
    path = _autoplay_stopped_path(url)
    try:
        if not os.path.isfile(path):
            return None
        try:
            with open(path, 'r') as fh:
                when = float(fh.read().strip())
        except (OSError, ValueError):
            when = os.path.getmtime(path)
        os.remove(path)
        return when
    except Exception:
        return None


def _autoplay_reopened(url, folder_path, invoked_at):
    """Why this AUTOPLAY run is Kodi re-opening the folder after a stop or
    end rather than the user choosing it, or '' when it is a real start."""
    stopped_at = _take_release_stopped(url)
    if _same_release(_autoplay_route_url(folder_path), url):
        return 'Kodi re-listed the AUTOPLAY folder it was showing'
    if stopped_at is not None and 0 <= invoked_at - stopped_at < AUTOPLAY_STOP_GUARD_S:
        return 'opened %.1fs after this release was stopped' % (invoked_at - stopped_at)
    return ''


def _clear_playlist_on_exit(why=''):
    """Empty the playlist so Kodi cannot advance back into the AUTOPLAY entry.

    Without this, ending a video during an AutoPlay run replays the release:
    the playlist holds only the AUTOPLAY item, so "next" is the same item.
    Best effort - it must never raise, because it runs on the exit path.

    The JSON-RPC round-trips run on a helper thread on purpose. This is
    called while the app thread is still tearing playback down (a user STOP
    lands here), and a synchronous executeJSONRPC from the plugin thread at
    exactly that moment can deadlock against it: the plugin thread waits for
    the app thread, the app thread waits on Python callbacks that need the
    GIL the plugin thread is holding - screen frozen, remote dead. That was
    the 2026-10-05 13:23 freeze (STOP during AutoPlay, no exit log line at
    all). Fire-and-forget keeps the plugin invocation free to finish.
    """
    addon.log('AUTOPLAY: stopping playback and clearing playlist (no replay)%s'
              % (': ' + why if why else ''))

    def _clear():
        for method, params in (
                ('Player.Stop', {}),
                ('Playlist.Clear', {'playlistid': 1}),
                ('Playlist.Clear', {'playlistid': 0})):
            try:
                xbmc.executeJSONRPC(json.dumps({
                    'jsonrpc': '2.0', 'id': 1, 'method': method,
                    'params': params}))
            except Exception:
                pass
        addon.log('AUTOPLAY: playlist cleared')

    try:
        threading.Thread(target=_clear, name='rbb-playlist-clear',
                         daemon=True).start()
    except BaseException as e:
        # no thread available: a slow inline clear still beats no clear at
        # all, so fall back rather than skip it
        addon.log('AUTOPLAY: playlist clear thread failed: %s - clearing inline' % e)
        _clear()


def _handle_source_skip(url, act='toggle'):
    """mode=autoplay_skip - refuse a source, or take the refusal back.

    act: 'toggle' (default), 'skip' or 'clear'. While AutoPlay is running the
    skip is handed to the loop AND the player is stopped, so the source on
    screen is dropped and the loop carries on with the next mirror instead of
    sitting on a video the user does not want.
    """
    try:
        if act == 'current':
            # the skip key / remote menu button: refuse whatever AutoPlay is
            # playing right now. Only meaningful while AutoPlay owns playback
            # - the same remote button must keep opening the player OSD for
            # ordinary videos, so anything else is deliberately ignored
            # (no dialog, no fall-through: this key does nothing outside
            # AutoPlay by design).
            if not os.path.exists(AUTOPLAY_ACTIVE_FILE):
                addon.log('AUTOPLAY: skip-current ignored - AutoPlay is not running')
                return
            url = _current_autoplay_source()
            if not url:
                control.infoDialog(
                    '[COLOR gold]Nothing is playing to skip[/COLOR]',
                    NAME, ICON, 3000)
                return
        if act == 'clear':
            clear_skipped_sources()
            control.infoDialog('[COLOR gold]Skip list cleared[/COLOR]'
                               ' - every source is offered again',
                               NAME, ICON, 3500)
        else:
            # the menu button and the X key mean "not this one" - never
            # "put it back" - so they force a skip even if the source was
            # already on the list; un-skipping is a listing action only
            now_skipped = (skip_source(url) if act in ('skip', 'current')
                           else toggle_source_skip(url))
            if now_skipped:
                _write_autoplay_skip(url)
            # take it off the air if this is the source that is playing
            try:
                p = xbmc.Player()
                if p.isPlaying():
                    p.stop()
            except Exception:
                pass
            label = str(url or '').rstrip('/').split('/')[-1][:55]
            word = '[COLOR red]Skipped[/COLOR]' if now_skipped else \
                   '[COLOR lime]Restored[/COLOR]'
            tail = ('\nAutoPlay will not offer it again.'
                    if now_skipped else '\nAutoPlay can offer it again.')
            control.infoDialog('%s: %s%s' % (word, label, tail), NAME, ICON, 4000)
        try:
            control.refresh()
        except Exception:
            pass
    except BaseException as e:
        try:
            addon.log('skip action failed: %s' % e)
        except Exception:
            pass
        control.infoDialog('[COLOR red]Skip failed[/COLOR]', NAME, ICON, 3000)


def show_skipped_sources():
    """Everything the user has skipped, each with an Un-skip action.

    Without this a skip is a one-way door; with it, "put that one back" is
    always two long-presses away and needs no settings screen.
    """
    try:
        data = load_skipped_sources()
        if not data:
            control.infoDialog('[COLOR gold]Nothing is skipped[/COLOR]', NAME, ICON, 3000)
            return
        clear_cm = ('[COLOR red]Clear the whole skip list[/COLOR]',
                    'RunPlugin(plugin://%s/?mode=autoplay_skip&act=clear)' % addon_id)
        addon.add_directory(
            {'mode': 'show_skipped', 'act': 'clear'}, {'title': 'Skipped sources'},
            [clear_cm], is_folder=False)
        for key in sorted(data, key=lambda k: data[k], reverse=True):
            host = GetDomain(key) or ''
            name = key.rstrip('/').split('/')[-1]
            q = quote_plus(key)
            cm = [('[COLOR lime]Un-skip (offer this source again)[/COLOR]',
                   'RunPlugin(plugin://%s/?mode=autoplay_skip&act=toggle&url=%s)'
                   % (addon_id, q)),
                  clear_cm]
            addon.add_directory(
                {'mode': 'autoplay_skip', 'act': 'toggle', 'url': key},
                {'title': '[COLOR red][B]SKIPPED[/B][/COLOR]  %s - %s' % (host, name[:80]),
                 'plot': key},
                cm, is_folder=False)
        control.content(int(sys.argv[1]), 'files')
        control.directory(int(sys.argv[1]))
    except BaseException as e:
        try:
            addon.log('show skipped failed: %s' % e)
        except Exception:
            pass
        control.infoDialog('[COLOR red]Could not read the skip list[/COLOR]',
                           NAME, ICON, 3000)


def _handle_autoplay_cancel():
    """The 0/STOP key: stop AutoPlay, and the stream it is playing.

    Until 2.2.28 this was never reached while a video was on screen: Kodi's
    own remote.xml maps <zero> to Number0 inside <FullscreenVideo>, and a
    window section beats <global>, so pressing 0 ran Kodi's seek-to-0% -
    the picture jumped back to the start and re-buffered, which is the "it
    will not stop and it rescans" report. The keymap now repeats the binding
    in every window Kodi shadows (see ensure_keymap() in control.py).

    It also has to survive being hammered: Kodi starts a RunPlugin invocation
    per keypress, and holding the button repeats, so every branch here stays
    cheap, never blocks, and never opens a modal dialog.
    """
    autoplay = os.path.exists(AUTOPLAY_ACTIVE_FILE)
    playing = False
    try:
        playing = xbmc.Player().isPlaying()
    except BaseException:
        pass
    # latch the loop first: a run that is still fetching or resolving sources
    # has to stop even when nothing is on screen yet
    _write_autoplay_cancel()
    if playing:
        try:
            xbmc.Player().stop()
        except BaseException:
            pass
    if autoplay:
        # An AutoPlay run builds a playlist holding its own directory entry and
        # Kodi advances back into it after a stop, so it has to be emptied here.
        # Outside AutoPlay that playlist belongs to the user - leave it alone.
        _clear_playlist_on_exit('0/STOP pressed')
        control.infoDialog('[COLOR gold]AutoPlay:[/COLOR] stopped', NAME, ICON, 2500)
    elif playing:
        addon.log('AUTOPLAY: 0/STOP stopped playback (no run active)')
    else:
        addon.log('AUTOPLAY: 0/STOP with nothing playing and no run active')


def _write_autoplay_cancel():
    """Create the cancel flag file; a running AutoPlay loop picks it up within
    ~0.5 s via _autoplay_cancel_check(). Called by the router and the service."""
    try:
        import codecs
        with codecs.open(AUTOPLAY_CANCEL_FILE, 'w', 'utf-8') as f:
            f.write(str(time.time()))
        addon.log('AUTOPLAY: cancel flag written')
    except Exception as e:
        addon.log('AUTOPLAY cancel flag write failed: %s' % e)


def _autoplay_cancel_check(self):
    """True if the user asked autoplay to stop (0/STOP key, flag file, or a
    dialog currently on screen).

    An explicit stop LATCHES for the rest of the run. It has to: the cancel
    flag file is deleted the first time it is seen, so without a latch the
    very next loop iteration read a missing file, decided "not cancelled",
    and started the next mirror of the very episode the user had just
    stopped. That was the "I press stop and it plays the same episode again,
    only not in HD" report - it was this loop marching on, not a replay.
    """
    if getattr(self, 'cancel_latched', False):
        return True
    if self.cancel_requested:
        self.cancel_latched = True
        return True
    try:
        if os.path.exists(AUTOPLAY_CANCEL_FILE):
            try:
                os.remove(AUTOPLAY_CANCEL_FILE)
            except OSError:
                pass
            self.cancel_latched = True
            addon.log('AUTOPLAY: stop requested - cancelling this run')
            return True
    except Exception:
        pass
    # A dialog on screen means the user is doing something else: treat it as a
    # cancel for THIS pass only. Deliberately not latched, or any stray dialog
    # would abandon the whole release.
    try:
        if xbmc.getCondVisibility('Window.IsModal(DialogConfirm.xml) | '
                                  'Window.IsModal(DialogSelect.xml) | '
                                  'Window.IsModal(DialogOK.xml) | '
                                  'Window.IsModal(DialogYesNo.xml)'):
            return True
    except Exception:
        pass
    return False


# Hard wall-clock cap on the source-list fetch, so a hung request can never
# leave the progress dialog up forever. Not a speed feature - just a hang
# guard, the same job RESOLVE_TIMEOUT does for a single resolver.
FETCH_TIMEOUT = 180

# Hard cap on a single resolver attempt, in seconds. A resolver that hangs
# without raising (observed with uploady.io: the loop sat on "7/12" for 20+
# minutes) used to block the main thread forever, so the cancel poll at the top
# of the AutoPlay loop never ran again, the progress dialog never closed, and
# the 0/STOP key did nothing.
RESOLVE_TIMEOUT = 25

# Consecutive *definitively* dead sources before we stop trying the rest. The
# scraped list cycles through the same 3-4 hosts, so once this trips the whole
# list is dead and grinding the remainder only wastes minutes.
#
# It was 4, which was right when a release only ever yielded a dozen links. A
# current release page yields 30-250 across ~10 hosts, so 4 in a row is a
# normal prefix, not proof the rest is dead - and giving up there is what made
# AutoPlay report "no playable source found" on releases that do have a
# working mirror further down the list.
DEAD_STREAK_LIMIT = 12

# --------------------------------------------------------------------------
# Source memory: which host actually delivered playback for a given release.
#
# Release pages list the same 10 links across ~4 hosts, always in the same
# order, but only one or two of them can play here (the rest are Real-Debrid
# 451 "not cached" or plain dead). Without memory every AutoPlay re-walks the
# same dead links from the top, burning a 25 s resolve timeout each - that is
# most of the wait the user perceives as "slow". So: the host that really
# played last time goes first, and hosts that keep failing sink to the back.
SOURCE_MEMORY_FILE = os.path.join(control.dataPath, 'source_memory.json')
SOURCE_MEMORY_MAX = 200          # releases tracked (oldest evicted first)
SOURCE_MEMORY_FAIL_LIMIT = 3     # failures before a host is considered dead


def _release_key(url):
    """Stable per-release key: 'http://rlsbb.in/some-release.html' ->
    'some-release', so the same release maps to the same memory regardless of
    http/https or a trailing slash."""
    try:
        path = urlparse(url).path.strip('/').split('?')[0]
        key = path.rsplit('/', 1)[-1].rsplit('.', 1)[0].strip().lower()
        return key or url
    except BaseException:
        return url


def load_source_memory():
    """All remembered release -> host data, or {} when absent/corrupt."""
    try:
        with open(SOURCE_MEMORY_FILE, 'r') as fh:
            data = json.loads(fh.read())
        return data if isinstance(data, dict) else {}
    except BaseException:
        return {}


def save_source_memory(memory):
    """Persist atomically (tmp + rename), evicting the least recently used."""
    try:
        folder = os.path.dirname(SOURCE_MEMORY_FILE)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        if len(memory) > SOURCE_MEMORY_MAX:
            memory = dict(sorted(memory.items(),
                                 key=lambda kv: kv[1].get('ts', 0),
                                 reverse=True)[:SOURCE_MEMORY_MAX])
        tmp = SOURCE_MEMORY_FILE + '.tmp'
        with open(tmp, 'w') as fh:
            fh.write(json.dumps(memory))
        os.rename(tmp, SOURCE_MEMORY_FILE)
    except BaseException as e:
        addon.log('AUTOPLAY: source memory save failed: %s' % e)


# Real-Debrid's 451 "infringing_file" is an answer about one file that no
# local code can change, so the only useful thing to do with it is remember it.
# It was the one failure that never stuck: the same source link was re-attempted
# at the top of every AutoPlay run on every start, for as long as it stayed on
# the page, and each attempt cost a real resolve round trip. Keyed by the same
# normalised URL as the skip list, with a TTL because RD does re-cache files.
REFUSED_SOURCES_FILE = os.path.join(control.dataPath, 'refused_sources.json')
REFUSED_TTL = 14 * 24 * 3600     # how long a 451 answer is trusted
REFUSED_MAX = 800                # most-recent refusals kept


def _memory_enabled():
    """Is the on-disk source memory switched on in the settings?"""
    try:
        return control.setting('autoplay.memory') != 'false'
    except BaseException:
        return True


def load_refused_sources():
    """{normalised url: expiry} of 451 links, expired entries dropped."""
    try:
        with open(REFUSED_SOURCES_FILE, 'r') as fh:
            data = json.loads(fh.read())
        if not isinstance(data, dict):
            return {}
        now = time.time()
        return dict((k, v) for k, v in data.items()
                    if isinstance(v, (int, float)) and v > now)
    except BaseException:
        return {}


def save_refused_sources(data):
    try:
        folder = os.path.dirname(REFUSED_SOURCES_FILE)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        if len(data) > REFUSED_MAX:
            data = dict(sorted(data.items(), key=lambda kv: kv[1],
                               reverse=True)[:REFUSED_MAX])
        tmp = REFUSED_SOURCES_FILE + '.tmp'
        with open(tmp, 'w') as fh:
            fh.write(json.dumps(data))
        os.rename(tmp, REFUSED_SOURCES_FILE)
    except BaseException as e:
        addon.log('AUTOPLAY: refused-source memory save failed: %s' % e)


def note_refused_source(link):
    """Remember that Real-Debrid answered 451 for this source link."""
    try:
        if not _memory_enabled():
            return
        key = _norm_source_url(link)
        if not key:
            return
        data = load_refused_sources()
        data[key] = time.time() + REFUSED_TTL
        save_refused_sources(data)
        addon.log('AUTOPLAY: Real-Debrid refused %s (451) - not retrying it for '
                  '%d days' % (key, REFUSED_TTL // 86400))
    except BaseException as e:
        addon.log('AUTOPLAY: refused-source memory failed: %s' % e)


def is_source_refused(link):
    """Has Real-Debrid already answered 451 for this source link?"""
    try:
        if not _memory_enabled():
            return False
        key = _norm_source_url(link)
        return bool(key) and key in load_refused_sources()
    except BaseException:
        return False


def forget_refused_source(link):
    """A link that just played is not refused any more: RD re-cached it (or
    the free route answered), so drop the memory instead of waiting out the
    TTL."""
    try:
        key = _norm_source_url(link)
        if not key:
            return
        data = load_refused_sources()
        if key in data:
            data.pop(key, None)
            save_refused_sources(data)
            addon.log('AUTOPLAY: %s played - its 451 memory is cleared' % key)
    except BaseException as e:
        addon.log('AUTOPLAY: refused-source clear failed: %s' % e)


# A source link that is gone is not a dead host: the host answers, but that one
# file was removed (404/410) or the debrid cache dropped it. Remembering the
# link stops AutoPlay re-resolving the same expired mirror at the top of the
# next run, while the host's other files stay available. 24 h, not the 14 days
# of a 451: a re-upload should be picked up again quickly.
STALE_SOURCES_FILE = os.path.join(control.dataPath, 'stale_sources.json')
STALE_TTL = 24 * 3600            # how long a "this link is gone" answer is kept
STALE_MAX = 800

# A host that does not answer at all: DNS gone, connection refused, no route.
# That is a property of the whole host, not of one link, so after
# DEAD_HOST_LIMIT such answers in one run the rest of its links are skipped for
# the run and the host is remembered for DEAD_HOST_TTL. Separate from the
# no-free-route memory: that host is alive but wants an account, this one is
# unreachable, and only this one justifies skipping every link from the host.
DEAD_HOSTS_FILE = os.path.join(control.dataPath, 'dead_hosts.json')
DEAD_HOST_TTL = 6 * 3600
DEAD_HOST_MAX = 200
DEAD_HOST_LIMIT = 3


def _load_expiry_map(path):
    """{key: expiry} from `path`, expired entries dropped, {} on any error."""
    try:
        with open(path, 'r') as fh:
            data = json.loads(fh.read())
        if not isinstance(data, dict):
            return {}
        now = time.time()
        return dict((k, v) for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, (int, float))
                    and v > now)
    except BaseException:
        return {}


def _save_expiry_map(path, data, limit):
    """Persist an expiry map atomically (tmp + rename), newest kept."""
    try:
        folder = os.path.dirname(path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        if len(data) > limit:
            data = dict(sorted(data.items(), key=lambda kv: kv[1],
                               reverse=True)[:limit])
        tmp = path + '.tmp'
        with open(tmp, 'w') as fh:
            fh.write(json.dumps(data))
        os.rename(tmp, path)
    except BaseException as e:
        addon.log('AUTOPLAY: %s save failed: %s'
                  % (os.path.basename(path), e))


def note_stale_source(link):
    """Remember that this exact link is gone, so it is not resolved again."""
    try:
        if not _memory_enabled():
            return
        key = _norm_source_url(link)
        if not key:
            return
        data = _load_expiry_map(STALE_SOURCES_FILE)
        data[key] = time.time() + STALE_TTL
        _save_expiry_map(STALE_SOURCES_FILE, data, STALE_MAX)
        addon.log('AUTOPLAY: %s is gone (404/removed) - not retrying it for '
                  '%d h' % (key, STALE_TTL // 3600))
    except BaseException as e:
        addon.log('AUTOPLAY: stale-source memory failed: %s' % e)


def is_source_stale(link):
    """Is this exact link remembered as gone?"""
    try:
        if not _memory_enabled():
            return False
        key = _norm_source_url(link)
        return bool(key) and key in _load_expiry_map(STALE_SOURCES_FILE)
    except BaseException:
        return False


def note_dead_host(host):
    """Remember that this host did not answer, so its links are skipped."""
    try:
        if not _memory_enabled():
            return
        key = _host_key(host)
        if not key:
            return
        data = _load_expiry_map(DEAD_HOSTS_FILE)
        data[key] = time.time() + DEAD_HOST_TTL
        _save_expiry_map(DEAD_HOSTS_FILE, data, DEAD_HOST_MAX)
        addon.log('AUTOPLAY: %s did not answer - skipping that host for %d h'
                  % (key, DEAD_HOST_TTL // 3600))
    except BaseException as e:
        addon.log('AUTOPLAY: dead-host memory failed: %s' % e)


def host_is_dead(host):
    """Do we already know this host does not answer at all?"""
    try:
        if not _memory_enabled():
            return False
        key = _host_key(host)
        return bool(key) and key in _load_expiry_map(DEAD_HOSTS_FILE)
    except BaseException:
        return False


def _split_attempt_sources(sources):
    """Split one AutoPlay attempt list into (fresh, held_back).

    The failure memory (a Real-Debrid 451, a file that was gone, a host that
    did not answer) means "this failed before", not "hide it for ever". The
    caller tries `fresh` first and puts `held_back` after it, so the count on
    the dialog starts at the first link that can really play, and a memory
    that has gone stale cannot leave a release with nothing to try. The order
    inside each group is kept.
    """
    fresh, held_back = [], []
    for entry in sources:
        try:
            link, host = entry[0], entry[1]
        except (IndexError, TypeError):
            addon.log('AUTOPLAY: malformed source entry, not attemptable: %r'
                      % (entry,))
            continue
        if is_source_refused(link) or is_source_stale(link) or host_is_dead(host):
            held_back.append((link, host))
        else:
            fresh.append((link, host))
    return fresh, held_back


# Hosts with no free route at all: the host's own resolver wants a paid account
# or there is none, so the second (universal-excluded) pass can only fail - a
# wasted round trip of up to RESOLVE_TIMEOUT seconds on every source from that
# host. Learned from what the free pass actually answered rather than a
# hard-coded host list, and it expires, so a host that gains a free resolver is
# tried again.
NO_FREE_ROUTE_FILE = os.path.join(control.dataPath, 'no_free_route.json')
NO_FREE_ROUTE_TTL = 30 * 24 * 3600
NO_FREE_ROUTE_MAX = 200
_NO_FREE_ROUTE_HINTS = ('no resolver claims', 'account required',
                        'premium account', 'premium needed', 'login required',
                        'needs a premium', 'vip only')


def _host_key(host):
    """One key per host: lower-case, punctuation stripped, www. dropped.

    `www.uploady.io` and `uploady.io` are the same host, and the memories
    (no free route, dead host) must not miss because a link wrote it one way
    and the next page wrote it the other.
    """
    try:
        key = re.sub(r'[^a-z0-9.]+', '', str(host or '').lower())
        return key[4:] if key.startswith('www.') else key
    except BaseException:
        return ''


def load_no_free_route():
    """{host: expiry} of hosts with no free resolver, expired dropped."""
    try:
        with open(NO_FREE_ROUTE_FILE, 'r') as fh:
            data = json.loads(fh.read())
        if not isinstance(data, dict):
            return {}
        now = time.time()
        return dict((k, v) for k, v in data.items()
                    if isinstance(v, (int, float)) and v > now)
    except BaseException:
        return {}


def save_no_free_route(data):
    try:
        folder = os.path.dirname(NO_FREE_ROUTE_FILE)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        if len(data) > NO_FREE_ROUTE_MAX:
            data = dict(sorted(data.items(), key=lambda kv: kv[1],
                               reverse=True)[:NO_FREE_ROUTE_MAX])
        tmp = NO_FREE_ROUTE_FILE + '.tmp'
        with open(tmp, 'w') as fh:
            fh.write(json.dumps(data))
        os.rename(tmp, NO_FREE_ROUTE_FILE)
    except BaseException as e:
        addon.log('AUTOPLAY: no-free-route save failed: %s' % e)


def note_no_free_route(host):
    """Remember that this host has no free route, so pass 2 is not worth it."""
    try:
        key = _host_key(host)
        if not key:
            return
        data = load_no_free_route()
        data[key] = time.time() + NO_FREE_ROUTE_TTL
        save_no_free_route(data)
        addon.log('AUTOPLAY: %s has no free route - skipping the free pass from '
                  'now on' % key)
    except BaseException as e:
        addon.log('AUTOPLAY: no-free-route update failed: %s' % e)


def host_has_no_free_route(host):
    """Do we already know the free pass cannot work for this host?"""
    try:
        key = _host_key(host)
        return bool(key) and key in load_no_free_route()
    except BaseException:
        return False


def _looks_like_no_free_route(verdict, err):
    """Did the free pass prove this host has no free route?

    Only called after pass 2 has run, so a plain "resolved to nothing" or a
    timeout - both of which can be transient - is not enough.
    """
    text = str(err or '').lower()
    return any(hint in text for hint in _NO_FREE_ROUTE_HINTS)


def note_source_result(url, host, ok, verdict=None):
    """Record that `host` did (or did not) work for this release.

    `verdict` is the resolve verdict. A 'rd_uncached' or 'stale' failure is NOT
    held against the host: the first means this file is not in the debrid
    cache, the second that the file is gone - neither says the host is bad.
    Once every host on the page had collected a few of those the memory would
    rank the whole release's sources as dead and re-walk them last.
    """
    try:
        if control.setting('autoplay.memory') == 'false':
            return
        if verdict in ('rd_uncached', 'stale', 'no_route', 'gate'):
            return
        memory = load_source_memory()
        key = _release_key(url)
        entry = memory.get(key) or {}
        fails = entry.get('fails') or {}
        if ok:
            entry['host'] = host
            entry['ts'] = int(time.time())
            fails.pop(host, None)
        else:
            fails[host] = fails.get(host, 0) + 1
            # the favourite went bad too many times: stop putting it first
            if entry.get('host') == host and fails[host] >= SOURCE_MEMORY_FAIL_LIMIT:
                entry.pop('host', None)
                addon.log('AUTOPLAY: forgetting favourite host %s for %s' % (host, key))
        entry['fails'] = fails
        memory[key] = entry
        save_source_memory(memory)
    except BaseException as e:
        addon.log('AUTOPLAY: source memory update failed: %s' % e)


def order_sources_by_memory(url, sources):
    """Reorder (link, host) tuples within each quality tier: remembered winner
    first, dead hosts last.

    QUALITY STAYS THE PRIMARY KEY. The tier leads the sort key and memory only
    reorders links of the SAME quality. Promoting a remembered host across
    quality boundaries is what made a 480p upload win over a 1080p one on the
    same page - "which host worked last time" must never outrank "which file
    is in HD".
    """
    try:
        if control.setting('autoplay.memory') == 'false':
            return sources
        entry = load_source_memory().get(_release_key(url)) or {}
        best = entry.get('host')
        fails = entry.get('fails') or {}
        if not best and not fails:
            return sources

        def rank(item):
            link, host = item
            tier = _quality_tier(link)
            if host == best:
                return (tier, 0)
            if fails.get(host, 0) >= SOURCE_MEMORY_FAIL_LIMIT:
                return (tier, 2)
            return (tier, 1)

        ordered = sorted(sources, key=rank)
        if ordered and sources and ordered[0] != sources[0]:
            addon.log('AUTOPLAY: memory order for %s -> %s'
                      % (_release_key(url), [h for _l, h in ordered[:4]]))
        return ordered
    except BaseException:
        return sources


# A host the box cannot reach at all. These answers are about the host, not
# about one file, so no resolver pass can change them: DNS has no address,
# the connection is refused, or there is no route. "No free resolver" is NOT
# here - that is _NO_ROUTE_HINTS, and it says nothing about the host.
_UNREACHABLE_HINTS = (
    'name or service not known', 'nodename nor servname',
    'getaddrinfo failed', 'temporary failure in name resolution',
    'could not resolve host', 'no address associated with hostname',
    'unknown host', 'host not found', 'connection refused',
    'network is unreachable', 'no route to host',
)

# There is no free route for this host: ResolveURL has no resolver that claims
# it, or the host's own resolver found no stream. The host is NOT dead - its
# page answered, and Real-Debrid may still hold a file there - so this answer
# must not land in dead_hosts.json or stop the rest of the host's links.
_NO_ROUTE_HINTS = (
    'no resolver claims', 'no video link found',
)

# The host is fine, this one file is not: removed, 404/410, or dropped from the
# debrid cache. Real-Debrid's `hoster_unavailable` is deliberately NOT here -
# that one means the hoster is temporarily down, which is transient.
_STALE_ERROR_HINTS = (
    'file_unavailable', 'link_unavailable', 'file not available',
    'link not available', 'file not found', 'no such file or directory',
    'file has been removed',
    'file was removed', 'file has been deleted', 'file was deleted',
    'no longer available', 'link is dead', 'dead link',
    'http error 404', 'http error 410', '404: not found', '410: gone',
)


def _is_host_unreachable(err):
    """True when the failure says the host cannot be reached at all."""
    text = str(err or '').lower()
    return any(hint in text for hint in _UNREACHABLE_HINTS)


def _classify_resolve_error(exc):
    """Map a resolver exception onto a verdict.

    'rd_uncached' - Real-Debrid 451 infringing_file: the host is premium but
                    this file is not in the cache, so it can never play here.
    'no_route'    - there is no free resolver for this host, or its resolver
                    found no stream. The host answered; it is not dead.
    'host_dead'   - the host itself did not answer: DNS is gone, the connection
                    is refused, there is no route. Nothing else can be tried
                    for it, so the host is skipped after a few of these.
    'stale'       - the host is fine but this file is gone: 404/410, removed,
                    or dropped from the debrid cache. The link is retired, the
                    host is not blamed.
    'error'       - anything else, possibly transient.
    """
    text = str(exc).lower()
    if 'infringing_file' in text or 'real debrid error: 451' in text:
        return 'rd_uncached'
    if any(hint in text for hint in _NO_ROUTE_HINTS):
        return 'no_route'
    if any(hint in text for hint in _UNREACHABLE_HINTS):
        return 'host_dead'
    if any(hint in text for hint in _STALE_ERROR_HINTS):
        return 'stale'
    return 'error'


def _is_direct_media(url):
    """True when this URL names a media file rather than a landing page."""
    try:
        return urlparse(url).path.lower().endswith(PLAYABLE_EXTS)
    except BaseException:
        return False


_ASSET_EXT_RE = re.compile(
    r'\.(?:svg|png|jpe?g|gif|webp|bmp|ico|css|js|html?)$', re.I)


def _is_asset_url(url):
    """True when a resolver handed back a page asset instead of a stream.

    Seen on the box: the uploady free resolver scraped the site's own logo
    (https://uploady.io/assets/images/logopremwhite.svg) and returned it as
    "the video", so Kodi tried to decode an SVG and the attempt cost a full
    player open/close. Kodi appends headers after '|', so only the part
    before it is the URL.
    """
    try:
        path = urlparse(str(url or '').split('|', 1)[0]).path
        return bool(_ASSET_EXT_RE.search(path))
    except BaseException:
        return False


_UPLOADY_URL_RE = re.compile(
    r'^https?://(?:www\.)?uploady\.io/(?:embed-)?([0-9A-Za-z]+)', re.I)
_VIDEO_TAG_SRC_RE = re.compile(
    r'<video\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', re.I)


def _uploady_free_stream(link):
    """Return the <video> stream URL from an Uploady embed page.

    ResolveURL's generic scraper also matches the site's JSON-LD logo "url"
    (uploady.io/assets/images/logopremwhite.svg), and with auto_pick on it
    returns that SVG before the real video.mp4. Read the video tag ourselves
    so the free route works.
    """
    m = _UPLOADY_URL_RE.match(str(link or '').strip())
    if not m:
        return None
    try:
        r = requests.get('https://uploady.io/embed-%s.html' % m.group(1),
                         headers={'User-Agent': client.randomagent()},
                         timeout=15, allow_redirects=True)
        if r.status_code != 200:
            return None
        vm = _VIDEO_TAG_SRC_RE.search(r.text or '')
        if not vm:
            return None
        direct = vm.group(1).replace('&amp;', '&').strip()
        if not direct.lower().startswith(('http://', 'https://')):
            return None
        if _is_asset_url(direct):
            return None
        return direct
    except BaseException:
        return None


# A GATE link (protected.to/f-...) is a wrapper: the page behind it can carry
# the real hoster URL. There is no usable Cloudflare solver on the box, so
# opening it is one plain GET. A challenge or a captcha returns the gate
# verdict; the link is retried once at the end of the AutoPlay list and is
# never marked as a dead host.
GATE_TIMEOUT = 15
# The resolver runs on the laptop (see kodi-debug/gate-resolver). It may need
# a browser check on a cold start, so it gets a little longer than one GET,
# but still less than the 25 s resolve cap.
GATE_RESOLVER_TIMEOUT = 20
GATE_TARGET_HOSTS = (
    'rapidgator.net', 'nitroflare.com', 'uploady.io', 'frdl.io',
    '1fichier.com', 'turbobit.net', 'filespayout.com', 'fileq.net',
    'mdiaload.com', 'clicknupload', 'usersdrive.com',
)
_GATE_BLOCK_RE = re.compile(
    r'just a moment|cf-browser-verification|challenge-platform|cf-chl-', re.I)
_GATE_ASSET_RE = re.compile(
    r'\.(?:css|js|jpe?g|png|gif|webp|bmp|svg|ico|woff2?|ttf|eot)(?:\?|$)', re.I)
_GATE_CAPTCHA_RE = re.compile(
    r'captcha|g-recaptcha|h-captcha|turnstile', re.I)


def _gate_fetch(url, timeout=GATE_TIMEOUT):
    """One plain GET with redirects followed. Returns (final_url, body)."""
    r = requests.get(url, headers={'User-Agent': client.randomagent(),
                                   'Accept-Language': 'en-US,en;q=0.9'},
                     timeout=timeout, allow_redirects=True)
    return (r.url or url), (r.text or '')


def _gate_resolver_base():
    """The optional laptop resolver address, or '' for the plain path."""
    try:
        base = (control.setting('gate_resolver') or '').strip().rstrip('/')
    except BaseException:
        return ''
    if not base:
        return ''
    if '://' not in base:
        base = 'http://' + base
    if base.endswith('/resolve'):
        base = base[:-len('/resolve')]
    return base


def _gate_resolver_lookup(url, base, timeout=GATE_RESOLVER_TIMEOUT):
    """Ask the laptop resolver for the real link. Returns (url, error)."""
    try:
        r = requests.get(base + '/resolve', params={'url': url}, timeout=timeout)
        data = r.json()
        links = data.get('links') or []
        if isinstance(links, str):
            links = [links]
        for link in links:
            if _gate_ok_target(link):
                return link, ''
        return None, (data.get('error') or 'resolver returned no useful link')
    except BaseException as e:
        return None, 'resolver failed: %s' % e


def _gate_ok_target(u):
    """Could this be the real link behind a gate? Not the gate, the guard or an asset."""
    try:
        if not str(u or '').lower().startswith(('http://', 'https://')):
            return False
        p = urlparse(u)
        host = (p.netloc or '').lower().split(':')[0]
        if host.startswith('www.'):
            host = host[4:]
        # the guard host is Cloudflare's interstitial for this site, not the
        # file; the challenge endpoint and the site's own pages are not it
        # either. A login page or a challenge URL must not be returned as the
        # solution.
        if (host.startswith('guard.') or host == 'challenges.cloudflare.com'
                or 'rlsbb.' in host or _is_gate(u)):
            return False
        return not _GATE_ASSET_RE.search(p.path or '')
    except BaseException:
        return False


def _gate_url_text(raw):
    """A URL from HTML/JS text: entities and escaped slashes undone."""
    return (str(raw or '').strip().replace('&amp;', '&').replace('\\/', '/')
            .replace('&#038;', '&').replace('&#39;', "'").replace('&quot;', '"'))


def _gate_pick(urls, base):
    """Best real link out of a gate page: a hoster/file URL, never an asset.

    A real gate page is full of ad/tracker links and its own navigation. A
    link with no hoster and no file extension is not the target, so a zero
    score is rejected instead of being returned as "the answer" (the captured
    protected.to page links to an ad network this way).
    """
    best, best_score = '', 0
    for raw in urls:
        try:
            u = urljoin(base, _gate_url_text(raw))
            if not _gate_ok_target(u):
                continue
            p = urlparse(u)
            host = (p.netloc or '').lower().split(':')[0]
            if host.startswith('www.'):
                host = host[4:]
            score = 0
            if any(host == h or host.endswith('.' + h) for h in GATE_TARGET_HOSTS):
                score += 4
            if (p.path or '').lower().endswith(PLAYABLE_EXTS):
                score += 3
            if re.search(r'\.(?:rar|zip|7z)(?:\?|$)', p.path or '', re.I):
                score += 2
            if score > 0 and score > best_score:
                best, best_score = u, score
        except BaseException:
            continue
    return best


def _extract_gate_target(body, base):
    """The real link on a gate page, or '' when the page is only a challenge."""
    if not body:
        return ''
    m = re.search(r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]*content=['
                  r'"\'][^"\']*?url=([^"\'>\s]+)', body, re.I)
    if m:
        u = urljoin(base, _gate_url_text(m.group(1)))
        if _gate_ok_target(u):
            return u
    m = (re.search(r'(?:window\.)?location(?:\.href)?\s*=\s*["\']([^"\']+)', body, re.I)
         or re.search(r'location\.(?:replace|assign)\(\s*["\']([^"\']+)', body, re.I))
    if m:
        u = urljoin(base, _gate_url_text(m.group(1)))
        if _gate_ok_target(u):
            return u
    return _gate_pick(re.findall(r'href=["\']([^"\']+)["\']', body, re.I)
                      + re.findall(r'"(https?://[^"]+)"', body), base)


def unwrap_gate(url, fetch=None, timeout=GATE_TIMEOUT, resolver=None):
    """Turn a GATE link into the real URL. Never raises.

    When the optional laptop resolver is set, it does the browser check and
    the captcha and returns the real link. On any resolver problem the add-on
    falls back to the one plain GET the box can do itself, so a box without
    the resolver behaves exactly as before. There is no local cache: the
    caller treats a gate error as a gate problem and retries once.
    """
    base = _gate_resolver_base() if resolver is None else resolver
    if base:
        solved, resolver_err = _gate_resolver_lookup(url, base)
        if solved:
            addon.log('GATE resolver: %s -> %s' % (url, solved))
            return solved, ''
        addon.log('GATE resolver failed for %s (%s), trying one plain GET'
                  % (url, resolver_err))
    fetch = fetch or _gate_fetch
    try:
        final, body = fetch(url, timeout=timeout)
    except BaseException as e:
        return None, 'gate fetch failed: %s' % e
    try:
        # Cloudflare sends the browser to guard.<site> for its challenge. That
        # URL is not the file, so it must not be returned as the solution.
        final_host = (urlparse(final or '').netloc or '').lower().split(':')[0]
        if final_host.startswith('guard.'):
            return None, 'gate blocked by a bot challenge'
        if final and _gate_ok_target(final):
            return final, ''
        target = _extract_gate_target(body, final or url)
        if target:
            return target, ''
        if _GATE_BLOCK_RE.search(body or ''):
            return None, 'gate blocked by a bot challenge'
        if _GATE_CAPTCHA_RE.search(body or ''):
            return None, 'gate asks for a captcha'
        return None, 'no target link on the gate page'
    except BaseException as e:
        return None, 'gate parse failed: %s' % e


def _hmf_resolve(link, include_universal):
    """Resolve one link through resolveurl, optionally ignoring debrid.

    Returns (direct_url, verdict, error_text). Resolver errors are caught and
    classified here rather than raised: the debrid "451 not cached" case is an
    expected, routine answer, not an exceptional one.

    A GATE link is opened first: resolveurl would only fail on the wrapper.
    """
    if _is_gate(link):
        solved, gate_err = unwrap_gate(link)
        if not solved:
            return None, 'gate', gate_err
        addon.log('GATE: %s -> %s' % (link, solved))
        link = solved
    if not include_universal:
        uploady_direct = _uploady_free_stream(link)
        if uploady_direct:
            return uploady_direct, 'ok', ''
    import resolveurl
    try:
        hmf = resolveurl.HostedMediaFile(url=link, include_universal=include_universal)
        if not hmf:
            return None, 'no_route', 'no resolver claims %s' % link
        direct = hmf.resolve(include_universal=include_universal)
        if direct and _is_asset_url(direct):
            uploady_direct = _uploady_free_stream(link)
            if uploady_direct:
                return uploady_direct, 'ok', ''
            return None, 'host_dead', ('resolver returned a page asset, not a video: %s'
                                       % str(direct).split('|', 1)[0])
        return direct, ('ok' if direct else 'empty'), ('' if direct else 'resolved to nothing')
    except BaseException as e:
        return None, _classify_resolve_error(e), str(e)


def _resolve_source(link, host, timeout=RESOLVE_TIMEOUT, should_stop=None):
    """Resolve one source with a hard timeout so the loop can never wedge.

    Returns (direct_url, verdict, error_text). A daemon thread does the actual
    resolver work; if it outlives `timeout` we abandon it and move on, which
    keeps the cancel key and the progress dialog responsive.

    Two passes, and this is the fix for "it used to play and now nothing does":
    the box has Real-Debrid logged in with universal resolvers allowed, and
    resolveurl stops at the FIRST resolver that claims a link. RD claims every
    premium host, answers "451 - not in my cache" for the files it does not
    hold, and raises - so the host's own free resolver (rapidgator, uploady,
    gofile, voesx...) never gets its turn and every source looks dead. When
    pass 1 fails we run pass 2 with universal resolvers excluded, which is the
    only way the free path is ever reached.
    """
    out = {}

    def _worker():
        try:
            if 'filespayout' in host:
                direct = filespayouts_resolve(link)
                if direct and _is_asset_url(direct):
                    direct = None
                out['direct'] = direct
                out['verdict'] = 'ok' if direct else 'host_dead'
                if not direct:
                    out['error'] = 'filespayouts gave no stream URL'
            else:
                # Two passes. Pass 1 is whatever the box is configured for, so a
                # file that IS in the RD cache still takes the fast route. When
                # it fails, pass 2 re-runs with universal/debrid resolvers
                # excluded, which is the only way the free route is reachable.
                direct, verdict, err = _hmf_resolve(link, include_universal=True)
                first_verdict = verdict
                if direct:
                    out['direct'], out['verdict'] = direct, 'ok'
                    return
                if should_stop and should_stop():
                    out['verdict'] = 'cancelled'
                    return
                if verdict == 'no_route' or (verdict == 'host_dead'
                                             and _is_host_unreachable(err)):
                    # No free resolver for this host, or a host that cannot be
                    # reached at all: the free pass asks the same place and
                    # cannot get another answer. A no_route answer is NOT a
                    # dead host - Real-Debrid may still hold a file there - so
                    # it is kept apart from dead_hosts.json.
                    addon.log('AUTOPLAY: %s has no free route (%s) - the free '
                              'pass cannot fix that' % (host, err))
                    if verdict == 'no_route' and _looks_like_no_free_route(verdict, err):
                        note_no_free_route(host)
                    out['verdict'], out['error'] = verdict, err
                    return
                if verdict in ('rd_uncached', 'stale', 'empty', 'error',
                               'host_dead'):
                    if host_has_no_free_route(host):
                        # pass 2 has already proved this host has no free
                        # route; another round trip cannot change the answer
                        addon.log('AUTOPLAY: %s debrid path failed (%s) - host '
                                  'has no free route, not retrying it'
                                  % (host, verdict))
                    else:
                        addon.log('AUTOPLAY: %s debrid path failed (%s: %s) - '
                                  'retrying with the free resolver'
                                  % (host, verdict, err))
                        direct, verdict, err = _hmf_resolve(link, include_universal=False)
                        if direct:
                            out['direct'], out['verdict'] = direct, 'ok'
                            return
                        if _looks_like_no_free_route(verdict, err):
                            note_no_free_route(host)
                if _is_direct_media(link) and verdict == 'empty':
                    # the link names a media file but nothing could resolve it.
                    # Verified on the box: frdl/fileq/mdiaload serve an HTML page
                    # at /token/Filename.mkv, so this really is dead.
                    verdict = 'host_dead'
                # RD claimed the link and there is no free resolver for this
                # host at all. That is not a dead host - it means this file
                # only plays if the debrid cache happens to hold it - so it must
                # not push AutoPlay towards abandoning the release.
                out['verdict'] = ('debrid_only'
                                  if first_verdict == 'rd_uncached' else verdict)
                out['error'] = err
        except BaseException as e:
            out['verdict'] = _classify_resolve_error(e)
            out['error'] = str(e)

    t = threading.Thread(target=_worker)
    t.daemon = True
    t.start()
    # poll instead of one long join, so the 0/STOP key is honoured within a
    # quarter second instead of after the whole resolve timeout
    end = time.time() + timeout
    while t.is_alive() and time.time() < end:
        t.join(0.25)
        if should_stop and should_stop():
            addon.log('AUTOPLAY resolve cancelled, abandoning: %s' % link)
            return None, 'cancelled', 'cancelled by user'
    if t.is_alive():
        addon.log('AUTOPLAY resolve hung >%ss, abandoning: %s' % (timeout, link))
        if _is_gate(link):
            # the wrapper is slow, not dead: a gate verdict gets the later
            # retry; 'timeout' would count against protected.to
            return None, 'gate', 'gate timed out after %ss' % timeout
        return None, 'timeout', 'timeout after %ss' % timeout
    return out.get('direct'), out.get('verdict', 'error'), out.get('error', '')


# How long stop_own() waits for Kodi to answer stop() with onPlayBackStopped
OWN_STOP_WAIT_S = 5.0


class AutoPlayPlayer(xbmc.Player):
    """Tracks playback state for the autoplay loop.

    Cancel semantics (fixed 2026-10-01):
    - STOPPING playback is ALWAYS a cancel of autoplay (stop = stop, not
      "skip to next source"). This is what made autoplay impossible to stop
      within the first 2 minutes before.
    - The '0' key (mapped in the self-installing keymap) also cancels, even
      while nothing is playing or sources are still being resolved.

    Not a cancel (fixed 2026-12-26): a stream that fails to start. Kodi's
    error path calls onPlayBackError() AND THEN onPlayBackStopped()
    (ApplicationPlayerCallback::OnPlayBackError calls OnPlayBackStopped), and
    the stop() AutoPlay makes on a dead stream also arrives as
    onPlayBackStopped. Those set the user-cancel flag, which ended a later
    attempt of the same run with the "AutoPlay: cancelled" dialog - the
    "it keeps cancelling" report.
    """

    def __init__(self):
        xbmc.Player.__init__(self)
        self.av_started = False
        self.stopped = False
        self.ended = False
        self.cancel_requested = False
        # set the first time the user asks us to stop; never cleared again
        # during the run (see _autoplay_cancel_check)
        self.cancel_latched = False
        # Kodi reported an error for the current stream (failed open/demux)
        self.errored = False
        # set while AutoPlay itself is stopping a stream: the
        # onPlayBackStopped that arrives for that stop is not the user
        self.own_stop = False

    def onAVStarted(self):
        self.av_started = True
        # a running stream starts clean: stale flags belong to dead ones
        self.errored = False
        self.own_stop = False

    def onPlayBackStopped(self):
        self.stopped = True
        if self.own_stop:
            # AutoPlay's own stop() on a dead or skipped stream
            self.own_stop = False
            return
        if self.errored and not self.av_started:
            # Kodi closed a stream that failed to open; onPlayBackError
            # always calls onPlayBackStopped right after it
            return
        # any stop of an autoplay-started stream = user wants out
        self.cancel_requested = True

    def onPlayBackEnded(self):
        self.stopped = True
        self.ended = True

    def onPlayBackError(self):
        self.stopped = True
        self.errored = True

    def _wait_own_stop(self, timeout):
        end = time.time() + timeout
        while time.time() < end and self.own_stop:
            time.sleep(0.05)
        self.own_stop = False

    def stop_own(self, timeout=OWN_STOP_WAIT_S):
        """Stop playback AutoPlay itself started (a dead stream, a finished
        file), without it reading as a user cancel.

        Kodi answers stop() with onPlayBackStopped; own_stop makes that
        callback not count as the user cancelling the run. Wait for the
        callback so it cannot land in the next attempt.
        """
        try:
            playing = bool(self.isPlaying())
        except Exception:
            playing = False
        if playing:
            self.own_stop = True
            try:
                self.stop()
            except Exception:
                self.own_stop = False
        if self.own_stop:
            self._wait_own_stop(timeout)

    def skip_stop(self, timeout=OWN_STOP_WAIT_S, wait=OWN_STOP_WAIT_S):
        """The skip action stops the player itself: that stop, and the stop
        below if it is still needed, must not cancel the whole run."""
        if not self.stopped:
            self.own_stop = True
        if self.own_stop:
            self._wait_own_stop(timeout)
        if self.isPlaying():
            # the skip action's stop has not arrived: stop the stream ourselves
            self.stop_own(wait)
        self.cancel_requested = False


def _autoplay_backup_fallback(html, release_url, player, monitor, cancel_fn,
                              open_progress, progress_update, close_progress,
                              img, plot):
    """Last resort after every normal source failed: fetch the page's
    Single File RAR backup through Real-Debrid and play it from 25% buffered.

    Returns 'played' (the video finished), 'cancelled' (user stopped) or
    'none' (no backup worked).
    """
    try:
        from resources.lib.modules import backuprar
    except Exception as e:
        addon.log('AUTOPLAY backup: module unavailable: %s' % e)
        return 'none'
    try:
        from resources.lib.modules import resume as resumepoint
    except Exception:
        resumepoint = None
    entries = backuprar.find_backups(html)
    if not entries:
        addon.log('AUTOPLAY backup: no Single File RAR backup link on this page')
        return 'none'
    addon.log('AUTOPLAY backup: %d backup RAR link(s) found' % len(entries))
    rd_check = getattr(backuprar, 'rd_configured', None)
    if rd_check is not None:
        try:
            if not rd_check():
                addon.log('AUTOPLAY backup: Real-Debrid is not authorised - '
                          'skipping backup RARs')
                return 'none'
        except Exception:
            pass
    cache_dir = os.path.join(control.dataPath, 'backup-cache')
    total = len(entries)
    max_attempts = getattr(backuprar, 'MAX_BACKUP_ATTEMPTS', 5)
    attempted = 0
    profile_dir = control.dataPath
    resume_enabled = False
    if resumepoint is not None:
        try:
            resume_enabled = (control.setting('resume.prompt') or 'true') == 'true'
        except Exception:
            resume_enabled = True

    def _notify_buffering():
        try:
            xbmcgui.Dialog().notification(
                'RLSBB+',
                'Buffering backup RAR to %d%% before playing'
                % backuprar.BACKUP_START_PERCENT,
                xbmcgui.NOTIFICATION_INFO, 10000)
        except Exception:
            pass

    def _read_player_position():
        elapsed = total = 0.0
        try:
            fn = getattr(player, 'getTime', None)
            if callable(fn):
                elapsed = float(fn() or 0.0)
        except Exception:
            elapsed = 0.0
        try:
            fn = getattr(player, 'getTotalTime', None)
            if callable(fn):
                total = float(fn() or 0.0)
        except Exception:
            total = 0.0
        return elapsed, total

    def _save_backup_continue(video_name, elapsed, total):
        if not resume_enabled or resumepoint is None:
            return
        try:
            resumepoint.save(profile_dir, video_name, video_name,
                             elapsed, total)
        except Exception:
            pass

    def _ask_resume(title_text, elapsed, total, continue_prompt=False):
        if (not resume_enabled or resumepoint is None
                or not resumepoint.worth_saving(elapsed, total)):
            return False
        try:
            if continue_prompt:
                heading = 'Continue watching?'
                if total > 0:
                    line = ('You stopped at %s of %s. Continue from there?'
                            % (resumepoint.hhmmss(elapsed),
                               resumepoint.hhmmss(total)))
                else:
                    line = ('You stopped at %s. Continue from there?'
                            % resumepoint.hhmmss(elapsed))
            else:
                heading = 'Playback stopped'
                if total > 0:
                    left = max(0, total - elapsed)
                    line = ('Stopped at %s of %s (%s left). Resume from here?'
                            % (resumepoint.hhmmss(elapsed),
                               resumepoint.hhmmss(total),
                               resumepoint.hhmmss(left)))
                else:
                    line = ('Stopped at %s. Resume from here?'
                            % resumepoint.hhmmss(elapsed))
            message = '%s\n%s' % (title_text, line)
            return bool(xbmcgui.Dialog().yesno(
                heading, message, nolabel='No', yeslabel='Yes',
                autoclose=resumepoint.PROMPT_TIMEOUT * 1000))
        except Exception as e:
            addon.log('AUTOPLAY backup: resume dialog failed: %s' % e)
            return False

    def _check_saved_continue(video_name, variant):
        if not resume_enabled or resumepoint is None:
            return 0.0
        try:
            point = resumepoint.load(profile_dir)
            if not point or not resumepoint.usable(point):
                return 0.0
            if not resumepoint.matches(point, video_name, variant):
                return 0.0
            elapsed = float(point.get('elapsed') or 0)
            total = float(point.get('total') or 0)
            addon.log('AUTOPLAY backup: saved continue point %s of %s'
                      % (resumepoint.hhmmss(elapsed),
                         resumepoint.hhmmss(total)))
            close_progress()
            answer = _ask_resume(video_name, elapsed, total,
                                 continue_prompt=True)
            if not answer:
                resumepoint.clear(profile_dir)
                return 0.0
            return elapsed
        except Exception as e:
            addon.log('AUTOPLAY backup: continue point check failed: %s' % e)
            return 0.0

    def _stop_own_playback():
        """Stop playback we started ourselves (a skipped or failed variant)
        without the stop counting as the user cancelling the run."""
        try:
            player.stop_own()
        except Exception:
            pass
        player.cancel_requested = False

    for idx, entry in enumerate(entries):
        if attempted >= max_attempts:
            addon.log('AUTOPLAY backup: tried %d backup(s), leaving %d untried'
                      % (attempted, total - idx))
            break
        if monitor.abortRequested() or cancel_fn():
            return 'cancelled'
        attempted += 1
        variant = entry.get('variant') or 'Single File RAR backup'
        open_progress()
        progress_update(0, 'Resolving backup RAR %d/%d...\n%s'
                        % (idx + 1, total, variant))
        bp = None
        try:
            resolve_result = {}

            def _resolve_backup_entry():
                try:
                    au, aerr = backuprar.resolve_backup(
                        entry['url'], unwrap_gate)
                    if not au:
                        resolve_result['value'] = (
                            None, aerr or 'no archive link', None)
                        return
                    direct = backuprar.unrestrict_archive(au)
                    resolve_result['value'] = (au, '', direct)
                except Exception as e:
                    resolve_result['exc'] = e

            rt = threading.Thread(target=_resolve_backup_entry,
                                  name='rbb-backup-resolve', daemon=True)
            rt.start()
            while rt.is_alive():
                if monitor.abortRequested() or cancel_fn():
                    addon.log('AUTOPLAY backup: cancelled while resolving '
                              'backup %d/%d' % (idx + 1, total))
                    return 'cancelled'
                monitor.waitForAbort(0.25)
            if 'exc' in resolve_result:
                exc = resolve_result['exc']
                if isinstance(exc, backuprar.BackupAuthError):
                    addon.log('AUTOPLAY backup: Real-Debrid authorisation '
                              'failed: %s' % exc)
                    return 'none'
                addon.log('AUTOPLAY backup %d/%d error: %s'
                          % (idx + 1, total, exc))
                continue
            archive_url, err, direct_url = resolve_result.get(
                'value', (None, 'backup resolve stopped', None))
            if not archive_url:
                addon.log('AUTOPLAY backup %d/%d: %s' % (
                    idx + 1, total, err or 'no archive link'))
                continue
            if not direct_url:
                addon.log('AUTOPLAY backup %d/%d: Real-Debrid returned no link'
                          % (idx + 1, total))
                continue
            addon.log('AUTOPLAY backup: Real-Debrid link ready for %s' % variant)
            bp = None
            local_url = ''
            video_name = variant
            resume_from = 0.0
            entry_continue_checked = False
            while True:
                try:
                    if bp is None:
                        open_progress()
                        last_pct = [-1]

                        def _backup_progress(percent, downloaded, size):
                            if percent == last_pct[0]:
                                return
                            last_pct[0] = percent
                            target = max(1, backuprar.BACKUP_START_PERCENT)
                            bar = max(0, min(100, int(
                                percent * 100.0 / target)))
                            progress_update(
                                bar,
                                'Buffering backup RAR to %d%% before playing '
                                '(%d%% downloaded)\n%s'
                                % (target, percent, variant))

                        _notify_buffering()
                        progress_update(
                            0, 'Buffering backup RAR to %d%% before '
                            'playing...\n%s'
                            % (backuprar.BACKUP_START_PERCENT, variant))
                        bp = backuprar.BackupPlayback(direct_url, cache_dir)
                        bp.start()
                        local_url, wait_err = bp.wait_ready(
                            progress_cb=_backup_progress,
                            cancel_cb=lambda: bool(
                                monitor.abortRequested() or cancel_fn()))
                        if not local_url:
                            addon.log('AUTOPLAY backup %d/%d failed: %s'
                                      % (idx + 1, total, wait_err))
                            if (wait_err == 'cancelled'
                                    or monitor.abortRequested()
                                    or cancel_fn()):
                                return 'cancelled'
                            break
                        video_name = ((bp.info or {}).get('name')
                                      or variant)
                        addon.log('AUTOPLAY backup ready: %s -> %s'
                                  % (local_url, video_name))
                    if not entry_continue_checked:
                        entry_continue_checked = True
                        resume_from = _check_saved_continue(
                            video_name, variant)
                    liz = xbmcgui.ListItem(video_name)
                    liz.setArt({'icon': 'DefaultVideo.png',
                                'thumbnail': img, 'poster': img})
                    liz.setInfo(type='Video', infoLabels={
                        'Title': video_name, 'Plot': plot})
                    liz.setProperty('IsPlayable', 'true')
                    player.av_started = False
                    player.stopped = False
                    player.ended = False
                    player.errored = False
                    _note_autoplay_current(entry['url'])
                    player.play(local_url, liz)
                    deadline = time.time() + 30
                    while time.time() < deadline:
                        if player.av_started or player.stopped:
                            break
                        if monitor.abortRequested() or cancel_fn():
                            break
                        monitor.waitForAbort(0.5)
                    close_progress()
                    if not player.av_started:
                        if player.isPlaying():
                            _stop_own_playback()
                        addon.log('AUTOPLAY backup never started: %s'
                                  % entry['url'])
                        if monitor.abortRequested() or cancel_fn():
                            return 'cancelled'
                        break
                    if resume_from > 0:
                        try:
                            player.seekTime(resume_from)
                            label = (resumepoint.hhmmss(resume_from)
                                     if resumepoint is not None
                                     else str(int(resume_from)))
                            addon.log('AUTOPLAY backup: resumed at %s'
                                      % label)
                        except Exception as e:
                            addon.log('AUTOPLAY backup seek failed: %s' % e)
                        resume_from = 0.0
                    skipped = False
                    last_elapsed = 0.0
                    last_total = 0.0
                    last_save = time.time()
                    while not player.stopped:
                        e_now, t_now = _read_player_position()
                        if e_now > 0:
                            last_elapsed = e_now
                        if t_now > 0:
                            last_total = t_now
                        now = time.time()
                        if (resume_enabled and resumepoint is not None
                                and now - last_save >= resumepoint.SAVE_EVERY):
                            last_save = now
                            _save_backup_continue(video_name,
                                                  last_elapsed, last_total)
                        if monitor.abortRequested() or cancel_fn():
                            break
                        if _autoplay_skip_check(entry['url']):
                            skipped = True
                            break
                        if bp.error:
                            break
                        monitor.waitForAbort(0.5)
                    e_now, t_now = _read_player_position()
                    if e_now > 0:
                        last_elapsed = e_now
                    if t_now > 0:
                        last_total = t_now
                    if skipped:
                        _stop_own_playback()
                        addon.log('AUTOPLAY backup skipped: %s - trying next '
                                  'backup' % entry['url'])
                        if monitor.abortRequested() or cancel_fn():
                            return 'cancelled'
                        break
                    if player.ended and not player.cancel_requested:
                        try:
                            player.stop_own()
                        except Exception:
                            pass
                        if resumepoint is not None:
                            resumepoint.clear(profile_dir)
                        _mark_release_finished(release_url)
                        _clear_playlist_on_exit()
                        return 'played'
                    had_flag = False
                    try:
                        had_flag = os.path.exists(AUTOPLAY_CANCEL_FILE)
                    except Exception:
                        pass
                    latched_before = bool(
                        getattr(player, 'cancel_latched', False))
                    cancel_called = bool(cancel_fn())
                    if bp.error:
                        is_user_cancel = bool(
                            monitor.abortRequested() or had_flag
                            or latched_before)
                    else:
                        is_user_cancel = bool(
                            player.cancel_requested or cancel_called)
                    if is_user_cancel:
                        addon.log('AUTOPLAY backup stopped by user: %s'
                                  % entry['url'])
                    elif bp.error:
                        addon.log('AUTOPLAY backup download failed during '
                                  'playback: %s' % bp.error)
                    else:
                        addon.log('AUTOPLAY backup playback stopped early: %s'
                                  % entry['url'])
                    if player.isPlaying():
                        _stop_own_playback()
                    _save_backup_continue(video_name, last_elapsed,
                                          last_total)
                    close_progress()
                    want_resume = _ask_resume(
                        video_name, last_elapsed, last_total,
                        continue_prompt=False)
                    if want_resume:
                        resume_from = last_elapsed
                        player.cancel_requested = False
                        player.cancel_latched = False
                        if monitor.abortRequested():
                            return 'cancelled'
                        if bp.error:
                            bp.stop()
                            bp = None
                        continue
                    if resumepoint is not None:
                        resumepoint.clear(profile_dir)
                    if is_user_cancel:
                        try:
                            if player.isPlaying():
                                player.stop()
                        except Exception:
                            pass
                        _mark_release_stopped(release_url)
                        _clear_playlist_on_exit('stopped by user')
                        return 'cancelled'
                    break
                except Exception:
                    addon.log('AUTOPLAY backup error: %s'
                              % traceback.format_exc())
                    break
        except Exception:
            addon.log('AUTOPLAY backup error: %s' % traceback.format_exc())
        finally:
            close_progress()
            if bp is not None:
                bp.stop()
    return 'none'


def AutoPlay(url, img=None, plot=''):
    """Try each source in quality order until one plays.

    - Sources that fail to resolve or never start are skipped automatically.
    - Stopping playback (or 0) ends the run; a video that ends ends it too.
      Neither starts the release again - see _autoplay_reopened().
    """
    # must be read before the listing is finalised - see _autoplay_reopened()
    try:
        folder_path = xbmc.getInfoLabel('Container.FolderPath')
    except BaseException:
        folder_path = ''
    try:
        register_filespayouts_resolver()
    except Exception as e:
        addon.log('AUTOPLAY resolver registration failed: %s' % e)

    # Finalize the directory listing right away so Kodi's busy spinner (the blue
    # circle) closes immediately; the loop keeps running in this same
    # (still-open) plugin invocation. This MUST stay: without endDirectory
    # Kodi keeps the busy dialog up and swallows all input until the video
    # finishes.
    try:
        control.idle()
        control.content(int(sys.argv[1]), 'videos')
        control.directory(int(sys.argv[1]), True, False, False)
    except BaseException:
        pass

    # Stop = stop, end = end: Kodi re-listing the AUTOPLAY folder it returns
    # to after playback is not the user asking for the release again. Quietly,
    # before anything that could show a dialog or touch the player.
    reopened = _autoplay_reopened(url, folder_path, _INVOKED_AT)
    if reopened:
        addon.log('AUTOPLAY: not starting %s again - %s' % (url, reopened))
        return

    if xbmc.Player().isPlaying():
        control.infoDialog('[COLOR gold]AutoPlay:[/COLOR] something is already playing', NAME, ICON, 4000)
        return

    # Second line of defence against the replay: if this release finished a
    # moment ago, refuse to start it again. Kodi can re-run this exact route
    # within a second of the video ending, and clearing the playlist is not
    # always fast enough to win that race.
    if _autoplay_recently_finished(url):
        addon.log('AUTOPLAY: %s already finished - refusing to replay it' % url)
        try:
            control.content(int(sys.argv[1]), 'videos')
            control.directory(int(sys.argv[1]), True, False, False)
        except BaseException:
            pass
        try:
            _clear_playlist_on_exit()
        except BaseException:
            pass
        return

    monitor = xbmc.Monitor()
    player = AutoPlayPlayer()

    def _cancel_requested():
        # the cheap, non-latching part of _autoplay_cancel_check: safe to call
        # from inside a resolve wait, and the flag file is left for the loop
        return bool(monitor.abortRequested() or player.cancel_latched
                    or player.cancel_requested or os.path.exists(AUTOPLAY_CANCEL_FILE))
    # flag file lets the keymap / other processes cancel a running loop.
    # A FRESH flag means 0/STOP was pressed a moment ago: whatever is opening
    # this route now (Kodi re-entering the AUTOPLAY folder, a long press that
    # queued it) is not the user asking for a new run, so refuse - once; the
    # flag is consumed, so selecting AUTOPLAY again starts normally.
    try:
        if os.path.exists(AUTOPLAY_CANCEL_FILE):
            age = _cancel_flag_age()
            os.remove(AUTOPLAY_CANCEL_FILE)
            if age is not None and age < AUTOPLAY_RESTART_GUARD_S:
                addon.log('AUTOPLAY: 0/STOP was pressed %.1fs ago - not starting a new run' % age)
                control.infoDialog('[COLOR gold]AutoPlay:[/COLOR] stopped - select AUTOPLAY again to restart',
                                   NAME, ICON, 3000)
                return
    except OSError:
        pass

    # Kodi 21 kills the whole app with "Logic error due to two concurrent
    # busydialogs" when a background progress dialog is opened while one of its
    # own busy dialogs is already up - which is exactly what happened when a
    # finished video handed control back to this plugin (the replay). So: give
    # any busy dialog a moment to clear, and if one is stubborn, run without a
    # progress dialog at all rather than risk taking the app down with it.
    progress = None

    def _busy_dialog_clear():
        try:
            return not xbmc.getCondVisibility('Window.IsActive(DialogBusy.xml)')
        except BaseException:
            return True

    def _open_progress(message='Fetching sources...'):
        """Put the corner progress dialog on screen (unless one already is).

        No-ops safely when a busy dialog will not clear: running without the
        dialog beats taking the app down with a concurrent-dialog crash.
        """
        nonlocal progress
        if progress is not None:
            return True
        try:
            deadline_busy = time.time() + 5
            while time.time() < deadline_busy and not _busy_dialog_clear():
                monitor.waitForAbort(0.25)
            if not _busy_dialog_clear():
                addon.log('AUTOPLAY: busy dialog present, running without progress dialog')
                return False
            progress = xbmcgui.DialogProgressBG()
            progress.create('RLSBB+ AutoPlay', message)
            return True
        except BaseException as e:
            addon.log('AUTOPLAY: progress dialog unavailable: %s' % e)
            progress = None
            return False

    def _close_progress():
        """Take the corner dialog off the screen.

        It is only useful while sources are fetched and resolved. Once
        something actually plays, the hint text in the corner of the picture
        is pure distraction - so it stays closed for the whole playback and
        only comes back if another source is attempted.
        """
        nonlocal progress
        if progress is None:
            return
        try:
            progress.close()
        except BaseException:
            pass
        progress = None

    def _progress(percent, message):
        if progress is None:
            return
        try:
            progress.update(percent, message=message)
        except BaseException:
            pass

    _open_progress()

    cancelled = False
    # marker for the background service: while it exists, AutoPlay is driving
    # playback, so the service keeps its hands off (no resume prompt, no
    # replay guard). Removed in the finally below.
    try:
        with open(AUTOPLAY_ACTIVE_FILE, 'w') as fh:
            fh.write(str(time.time()))
    except OSError:
        pass
    # and which release page this run is walking, for the auto-subtitles
    try:
        with open(AUTOPLAY_RELEASE_FILE, 'w') as fh:
            fh.write(url or '')
    except OSError:
        pass
    try:
        # Source-list fetch, deliberately simple again:
        #  1. the same 48 h on-disk cache the release browser writes -> instant
        #  2. otherwise fetch the release page, once, straight through
        #  3. write the result back to that cache, so the next AutoPlay (and
        #     the browser) open instantly.
        #
        # The parallel "fetch the feed and the page at once, first usable
        # result wins" machinery is gone. It bought a couple of seconds on a
        # listing the user opens once, and it made this path much harder to
        # reason about. One fetch, one answer.
        #
        # The fetch still runs on a daemon thread so the wait below can poll
        # every 0.5 s: pressing 0/STOP cancels immediately even mid-fetch, and
        # the progress dialog can never get stuck on screen.
        html = read_release_cache(url)
        if html:
            addon.log('AUTOPLAY: source list served from cache')
        else:
            result = {}

            def _fetch():
                try:
                    result['html'] = cloudflare_mode(url)
                except BaseException as e:
                    addon.log('AUTOPLAY page fetch failed: %s' % e)

            t = threading.Thread(target=_fetch)
            t.daemon = True
            t.start()
            dots = 0
            deadline = time.time() + FETCH_TIMEOUT
            while time.time() < deadline:
                if monitor.abortRequested() or _autoplay_cancel_check(player):
                    cancelled = True
                    break
                if 'html' in result:
                    break
                if not t.is_alive():
                    break  # finished, with or without an answer
                dots = (dots % 3) + 1
                _progress(0, 'Fetching sources' + '.' * dots)
                monitor.waitForAbort(0.5)
            html = result.get('html')
            if html and _is_thin_excerpt(html):
                # a truncated article page would cache as a near-empty release
                addon.log('AUTOPLAY: article page for %s is only %d bytes - '
                          'refusing to use it' % (url, len(html)))
                html = None
            if html and not cancelled:
                write_release_cache(url, html)
        raw = collect_sources(html) if html else []
        no_sources_dialog = None
        if not raw:
            if cancelled:
                # used to return in total silence, which made a cancelled run
                # indistinguishable from a run that never started
                addon.log('AUTOPLAY: cancelled before any source was fetched')
                return
            no_sources_dialog = ('[COLOR red]No sources found[/COLOR]', 4000)
            addon.log('AUTOPLAY: no normal sources for %s - will still try '
                      'Single File RAR backup' % url)
        # QUALITY FIRST. The site's own 1080p/720p uploads are tried before
        # lower qualities, and a longer list must never change which link
        # plays first - so the tier is the primary key and the page's own
        # order breaks ties within a tier.
        #
        # Reachability is only a TIEBREAKER inside a tier. It must not
        # outrank quality: sorting by it first exhausts every reachable host
        # (including its 480p uploads) before an unreachable 1080p mirror is
        # ever reached, which is exactly "it gave me the low quality one
        # first". Within one quality band, trying a host we can actually
        # resolve before one we cannot is still the cheaper order.
        order = sorted(range(len(raw)),
                       key=lambda i: (_quality_tier(raw[i][0]),
                                      _reachable(raw[i][1]), i))
        sources = [raw[i] for i in order]
        # the host that really played last time goes first (see SOURCE_MEMORY)
        sources = order_sources_by_memory(url, sources)
        # Drop anything the user has already refused BEFORE the attempt list
        # is numbered. AutoPlay always starts at the top, so without this the
        # file the user skipped came back as attempt #1 - which is exactly the
        # "it went to the exact same file again" report.
        _kept = [s for s in sources if not is_source_skipped(s[0])]
        if len(_kept) != len(sources):
            addon.log('AUTOPLAY: %d source(s) hidden by the skip list'
                      % (len(sources) - len(_kept)))
            sources = _kept
        if not sources:
            if raw:
                no_sources_dialog = (
                    '[COLOR red]Every source for this release is skipped[/COLOR]\n'
                    'Open the release listing, long-press a source and choose '
                    '"Un-skip" to see them again.', 9000)
                addon.log('AUTOPLAY: every normal source is skipped - will still '
                          'try Single File RAR backup')
        # The failure memory is a shortcut, not a verdict: links it remembers
        # as bad (a Real-Debrid 451, a file that was gone, a host that did not
        # answer) go to the END of the attempt list instead of being dropped
        # before it is numbered. Dropping them made a 114-link release open at
        # "Source 53/114" - 46% on the corner dialog - and, when most of a
        # page was remembered, left nothing to try at all: "no sources" for a
        # show that always has them. Fresh links still go first, so a working
        # run costs the same as before.
        fresh, held_back = _split_attempt_sources(sources)
        sources = fresh + held_back
        total = len(sources)
        fresh_total = len(fresh)
        addon.log('AUTOPLAY: %d sources for %s (%d fresh, %d held back by memory)'
                  % (total, url, fresh_total, len(held_back)))
        host_fails = {}
        # gate links that failed to open and are queued for one more turn at
        # the end of this list (see the verdict == 'gate' branch below)
        gate_retries = set()
        dead_streak = 0
        played = False
        skip_fresh = False
        for idx, (link, host) in enumerate(sources):
            if monitor.abortRequested() or _autoplay_cancel_check(player):
                break
            if skip_fresh and idx < fresh_total:
                continue
            if fresh_total and idx == fresh_total:
                # every fresh link has had its turn and nothing played: the
                # remembered ones get theirs now
                addon.log('AUTOPLAY: no fresh source played - trying the %d '
                          'held-back source(s)' % len(held_back))
                dead_streak = 0
            # re-checked every pass: a skip made while this run was already
            # walking the list has to take effect here too
            if is_source_skipped(link):
                addon.log('AUTOPLAY: skipping %s - user skipped it' % link)
                continue
            if host_fails.get(host, 0) >= DEAD_HOST_LIMIT:
                addon.log('AUTOPLAY: skipping %s - %s already failed %d times '
                          'this run' % (link, host, host_fails[host]))
                continue
            # A gate link is a wrapper: a verdict from it describes the file
            # behind the gate, not protected.to, so it must not write the
            # dead-host or source memory under the gate host.
            gate_link = _is_gate(link)
            label = link.rstrip('/').split('/')[-1].replace('.html', '')
            tier = _quality_tier(link)
            qlabel = ['1080p', '720p', 'unknown', 'low-res', '4K'][tier]
            # the dialog was closed while the previous source played; it
            # comes back for this attempt
            _open_progress()
            _progress(int(idx * 100.0 / total),
                      '%sSource %d/%d [%s] %s\nBack/0 = stop all  |  menu button/X = skip this one'
                      % ('retry - ' if idx >= fresh_total else '',
                         idx + 1, total, qlabel, label))
            addon.log('AUTOPLAY trying (%d/%d): %s' % (idx + 1, total, link))
            direct, verdict, err = _resolve_source(link, host, should_stop=_cancel_requested)
            if verdict == 'cancelled':
                break  # 0/STOP pressed mid-resolve: stop now, not a dead source
            if not direct:
                if verdict == 'gate' and link not in gate_retries:
                    # The gate did not open, but the host behind the wrapper is
                    # not the problem. Give the link one more turn at the END
                    # of the attempt list instead of counting it as dead - a
                    # challenge that timed out on this pass often answers on
                    # the next one, and protected.to serves several mirrors.
                    gate_retries.add(link)
                    sources.append((link, host))
                    total = len(sources)
                    dead_streak = 0
                    addon.log('AUTOPLAY: gate not solved (%s) - moved %s to the '
                              'end of the attempt list' % (err, link))
                    continue
                # A host that keeps failing the same way is not worth another
                # resolver round trip this run; one that is genuinely
                # unreachable is remembered for the next run too. 'stale' is
                # not counted: the host answered, only this file is gone.
                if not gate_link and verdict in ('host_dead', 'empty', 'timeout'):
                    host_fails[host] = host_fails.get(host, 0) + 1
                    if host_fails[host] == DEAD_HOST_LIMIT:
                        addon.log('AUTOPLAY: %s failed %d times this run - '
                                  'skipping its remaining sources'
                                  % (host, host_fails[host]))
                        if verdict == 'host_dead':
                            note_dead_host(host)
                # 'rd_uncached' / 'debrid_only' / 'stale' only mean "this file
                # is not in the debrid cache", "this host is debrid-only" or
                # "this file is gone". None says the host is gone, and treating
                # them as dead made AutoPlay abandon a release whose working
                # mirror was further down the list. Only a host that is
                # genuinely dead, a link that resolved to nothing, or a hung
                # resolver counts.
                if verdict in ('host_dead', 'timeout', 'empty'):
                    dead_streak += 1
                else:
                    dead_streak = 0
                addon.log('AUTOPLAY resolve failed [%s] %s: %s' % (verdict, link, err))
                if verdict == 'stale' and not gate_link:
                    note_stale_source(link)
            if not direct:
                if not gate_link:
                    note_source_result(url, host, False, verdict)
                    if verdict in ('rd_uncached', 'debrid_only'):
                        note_refused_source(link)
                if dead_streak >= DEAD_STREAK_LIMIT:
                    if held_back and idx + 1 <= fresh_total:
                        # do not resolve the rest of a dead fresh list just to
                        # reach the held-back group: skip straight to it, and
                        # keep the 12-dead stop working inside that group
                        addon.log('AUTOPLAY: %d dead in a row - skipping the '
                                  'rest of the fresh list, then trying the %d '
                                  'held-back source(s)'
                                  % (dead_streak, len(held_back)))
                        skip_fresh = True
                        dead_streak = 0
                    else:
                        addon.log('AUTOPLAY: %d dead in a row, abandoning remaining %d sources'
                                  % (dead_streak, total - idx - 1))
                        break
                if monitor.abortRequested() or _autoplay_cancel_check(player):
                    break
                continue
            dead_streak = 0
            if monitor.abortRequested() or _autoplay_cancel_check(player):
                break
            if player.isPlaying():
                break  # user started something else; leave it alone

            liz = xbmcgui.ListItem(label)
            liz.setArt({'icon': 'DefaultVideo.png', 'thumbnail': img, 'poster': img})
            liz.setInfo(type='Video', infoLabels={'Title': label, 'Plot': plot})
            liz.setProperty('IsPlayable', 'true')

            player.av_started = False
            player.stopped = False
            player.ended = False
            player.errored = False
            _note_autoplay_current(link)
            player.play(direct, liz)
            # something is about to be on screen: the corner dialog goes away
            # for the whole playback and only returns for another attempt
            _close_progress()

            # wait for playback to actually start
            deadline = time.time() + 30
            while time.time() < deadline:
                if player.av_started or player.stopped:
                    break
                if monitor.abortRequested() or _autoplay_cancel_check(player):
                    break
                monitor.waitForAbort(0.5)

            if not player.av_started:
                # own stop: its onPlayBackStopped must not read as a cancel
                player.stop_own()
                addon.log('AUTOPLAY never started: %s' % link)
                if _autoplay_skip_check(link):
                    addon.log('AUTOPLAY: user skipped %s - trying the next source'
                              % link)
                    continue  # next source, same run
                # Ask again here rather than only at the top of the next
                # pass: this is where a stop pressed while the source was
                # still spinning up used to fall through into "try the next
                # mirror", which is the non-HD replay the user reported.
                if monitor.abortRequested() or _autoplay_cancel_check(player):
                    cancelled = True
                    break
                continue  # skip to next source

            played = True
            if not gate_link:
                # this host really delivered playback: remember it for next
                # time. A gate link is a wrapper, so its target host is what
                # worked - do not store protected.to as the release's best
                # host.
                note_source_result(url, host, True)
                # and if Real-Debrid had refused this file before, it does not
                # any more - do not let the old 451 keep skipping it
                forget_refused_source(link)

            # playing: watch until it stops (any stop = cancel autoplay)
            skipped_now = False
            while not player.stopped:
                if monitor.abortRequested() or _autoplay_cancel_check(player):
                    break
                # "not this one" - take it off the air and try the next mirror
                # instead of abandoning the whole release
                if _autoplay_skip_check(link):
                    addon.log('AUTOPLAY: user skipped %s - trying the next source'
                              % link)
                    skipped_now = True
                    break
                monitor.waitForAbort(0.5)

            if not skipped_now and _autoplay_skip_check(link):
                # the skip key stops the player too; when that stop ends the
                # wait loop before it reads the flag, it is still a skip - not
                # the user cancelling the whole run
                addon.log('AUTOPLAY: user skipped %s - trying the next source'
                          % link)
                skipped_now = True
            if skipped_now:
                # the skip action stops the player itself: that stop is a skip,
                # not the user cancelling the whole run
                player.skip_stop()
                # a refused file is NOT a dead host: do not punish the mirror
                note_source_result(url, host, False, 'user_skipped')
                continue  # next source, same run

            if player.ended and not player.cancel_requested:
                # A finished file must STAY finished. Kodi hands control back to
                # the playlist when a stream ends, and during an AutoPlay run
                # that playlist holds only the AUTOPLAY entry - so "next" is the
                # same release and it starts over ("the video replays when it
                # ends"). Stop AND clear the playlist, then mark the release
                # done so a fast re-entry cannot start it either.
                player.stop_own()
                _mark_release_finished(url)
                _clear_playlist_on_exit()
                break  # file finished naturally: done
            # user stopped playback (or pressed 0): autoplay is over.
            player.stop_own()
            # Empty the playlist anyway. During an AutoPlay run it holds the
            # AUTOPLAY entry, and if Kodi is allowed to advance into it,
            # "next" re-runs this release from source 1 - the same episode
            # again, from a worse mirror. The release is deliberately NOT
            # marked finished, so opening it again on purpose still works -
            # only Kodi's own re-listing of the folder is refused.
            _mark_release_stopped(url)
            _clear_playlist_on_exit('stopped by user')
            break

        # Every normal source failed. The page's Single File RAR backup can
        # still play, fetched through Real-Debrid and started at 25% buffered.
        if (not played and not cancelled and not monitor.abortRequested()
                and not player.isPlaying()
                and not _autoplay_cancel_check(player)):
            addon.log('AUTOPLAY: no normal source played - trying Single File RAR backup')
            backup_result = _autoplay_backup_fallback(
                html, url, player, monitor, lambda: _autoplay_cancel_check(player),
                _open_progress, _progress, _close_progress, img, plot)
            if backup_result == 'played':
                played = True
            elif backup_result == 'cancelled':
                cancelled = True

        if not monitor.abortRequested():
            if cancelled or _autoplay_cancel_check(player):
                control.infoDialog('[COLOR gold]AutoPlay:[/COLOR] cancelled', NAME, ICON, 3000)
            elif played:
                control.infoDialog('AutoPlay finished', NAME, ICON, 3000)
            elif no_sources_dialog:
                control.infoDialog(no_sources_dialog[0], NAME, ICON,
                                   no_sources_dialog[1])
            else:
                # Saying "finished" here was actively misleading: every source
                # had already failed (RD 451 not cached / dead host), so nothing
                # ever played.
                control.infoDialog('[COLOR red]AutoPlay:[/COLOR] no playable source found',
                                   NAME, ICON, 5000)
    except BaseException:
        # log it: an exception here used to be swallowed and only showed a
        # 4-second dialog, which left nothing to diagnose from
        try:
            addon.log('AUTOPLAY failed: %s' % traceback.format_exc())
        except Exception:
            pass
        control.infoDialog('[COLOR red]AutoPlay failed[/COLOR]', NAME, ICON, 4000)
    finally:
        # always tear the progress dialog down, whatever happened
        try:
            if progress is not None:
                progress.close()
        except BaseException:
            pass
        try:
            if os.path.exists(AUTOPLAY_ACTIVE_FILE):
                os.remove(AUTOPLAY_ACTIVE_FILE)
        except OSError:
            pass
        for _stale in (AUTOPLAY_CURRENT_FILE, AUTOPLAY_SKIP_FILE,
                       AUTOPLAY_RELEASE_FILE):
            try:
                if os.path.exists(_stale):
                    os.remove(_stale)
            except OSError:
                pass


def get_size(text):
    try:
        text = text.upper()
        size = re.findall(r'((?:\d+\,\d+\.\d+|\d+\.\d+|\d+\,\d+|\d+) (?:GB|GiB|Gb|MB|MiB|Mb))', text)[-1]
        div = 1 if size.endswith(('GB', 'GiB', 'Gb')) else 1024
        size = float(re.sub('[^0-9|/.|/,]', '', size.replace(',', '.'))) / div
        size = '%.2f GB' % size
        return size
    except BaseException:
        return 'N/A'


def GetDomain(url):
    elements = urlparse(url)
    domain = elements.netloc or elements.path
    domain = domain.split('@')[-1].split(':')[0]
    regex = r"(?:www\.)?([\w\-]*\.[\w\-]{2,3}(?:\.[\w\-]{2,3})?)$"
    res = re.search(regex, domain)
    if res:
        domain = res.group(1)
    domain = domain.lower()
    return domain


def GetMediaInfo(html):
    """
        Enhanced metadata extraction from page HTML
        Returns dict with: title, year, season, episode, original_title, content_type
        """
    metadata = {
        'title': '',
        'year': None,
        'season': None,
        'episode': None,
        'original_title': '',
        'content_type': 'movie'
    }

    try:
        title_tag = client.parseDOM(html, 'h1', attrs={'class': 'entry-title'})[0]
        metadata['original_title'] = title_tag

        # Try to match: Title + Year
        year_match = re.search(r'(.+?)\s+[\(]?(\d{4})[\)]?', title_tag)
        if year_match:
            metadata['title'] = year_match.group(1).strip()
            metadata['year'] = int(year_match.group(2))
            metadata['content_type'] = 'movie'
            return metadata

        # Try to match: Title + Season/Episode
        se_match = re.search(r'(.+?)\s+S(\d+)E(\d+)', title_tag, re.IGNORECASE)
        if se_match:
            metadata['title'] = se_match.group(1).strip()
            metadata['season'] = int(se_match.group(2))
            metadata['episode'] = int(se_match.group(3))
            metadata['content_type'] = 'tvshow'
            return metadata

        # If no pattern matches, return cleaned title
        clean_title = re.sub(r'\b(BRRip|BluRay|WEBRip|HDTV|XviD|x264|x265|AAC|AC3|DTS|720p|1080p|2160p|4K)\b',
                             '', title_tag, flags=re.IGNORECASE)
        clean_title = re.sub(r'\s+', ' ', clean_title).strip()
        metadata['title'] = clean_title

        return metadata

    except (IndexError, AttributeError):
        try:
            title_tag = client.parseDOM(html, 'h1', attrs={'class': 'entry-title'})[0]
            title_tag = re.sub('<.+?>', '', title_tag)
            metadata['title'] = title_tag
            metadata['original_title'] = title_tag
            return metadata
        except:
            return metadata


def ExtractIMDB(html):
    """
    Extract IMDB ID from page HTML
    Returns: IMDB ID (e.g., 'tt1234567') or None
    """
    try:
        # Pattern: imdb.com/title/tt1234567
        imdb_pattern = r'imdb\.com/title/(tt\d+)'
        match = re.search(imdb_pattern, html, re.IGNORECASE)
        if match:
            return match.group(1)
        return None
    except Exception:
        return None


def Sinopsis(txt):
    OPEN = six.ensure_str(txt.encode('utf8'))
    try:
        block = None
        m = re.search(r'Plot:.+?</p>', OPEN, re.DOTALL)
        if m:
            # movies: <p><strong>Plot:</strong> ...</p>
            block = m.group(0)
        else:
            # TV entries (and some movies) carry NO "Plot:" label - the
            # synopsis is the first paragraph with real prose:
            #   <p><strong>Season 2, Episode 05 - </strong><br />Zara assembles...</p>
            # The old fallbacks required a literal </p>\n<p> newline pair the
            # site no longer emits, so every TV listing showed plot "N/A".
            for p in re.findall(r'<p[^>]*>(.*?)</p>', OPEN, re.DOTALL):
                t = re.sub(r'<[^>]+>', ' ', p)
                t = re.sub(r'\s+', ' ', t).replace('&#8211;', '-').strip()
                if len(t) < 40:
                    continue  # poster image / short stub
                if t.lower().startswith(('links:', 'release name:', 'download', 'genre:', 'awards')):
                    continue  # structural rows, not the plot
                if re.search(r'\b(NFO|RAPiDGATOR|NiTROFLARE|UPLOADY|Screenshot|Torrent|Single File|H264|x264|HDTV|WEB-DL|BDRip)\b', t, re.I):
                    continue  # host/links block, not prose
                block = p
                break
        if not block:
            return 'N/A'
        part = re.sub(r'<.*?>', '', block)
        part = re.sub(r'\.\s+', '.', part)
        desc = clear_Title(part)
        if six.PY2:
            desc = desc.decode('ascii', errors='ignore')
        else:
            desc = six.python_2_unicode_compatible(six.ensure_str(desc))
        return desc
    except BaseException:
        return 'N/A'


def _release_plot(html):
    """Plot/synopsis from the release page heading (entry-content).

    Listings sometimes reach GetLinks with plot 'N/A' (recommended row, RSS,
    stale cache); the article heading always has it - 'Plot:' for movies, the
    'Season N, Episode NN - ...' paragraph for TV.
    """
    try:
        if not html:
            return None
        if isinstance(html, bytes):
            html = html.decode('utf-8', 'ignore')
        m = re.search(r'<div class="entry-content">(.+?)</article>', html, re.DOTALL)
        if not m:
            return None
        d = Sinopsis(m.group(1))
        return None if d in ('N/A', '', None) else d
    except BaseException:
        return None


def search_menu():
    addon.add_directory({'mode': 'search_bb', 'url': 'new'},
                        {'title': control.lang(32014).encode('utf-8')}, img=IconPath + 'search.png', fanart=FANART)
    try:
        from sqlite3 import dbapi2 as database
    except ImportError:
        from pysqlite2 import dbapi2 as database

    dbcon = database.connect(control.searchFile)
    dbcur = dbcon.cursor()

    try:
        dbcur.execute("""CREATE TABLE IF NOT EXISTS Search (url text, search text)""")
    except BaseException:
        pass

    dbcur.execute("SELECT * FROM Search ORDER BY search")

    lst = []

    delete_option = False
    for (url, search) in dbcur.fetchall():
        # if six.PY2:
        #     title = unquote_plus(search).encode('utf-8')
        # else:
        title = six.ensure_text(unquote_plus(search), 'utf-8')
        title = '[B]{}[/B]'.format(title)
        delete_option = True
        addon.add_directory({'mode': 'search_bb', 'url': search},
                            {'title': title},
                            [(control.lang(32007).encode('utf-8'),
                              'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=settings)',),
                             (control.lang(32015).encode('utf-8'),
                              'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=del_search_item&query=%s)' % search,),
                             (control.lang(32008).encode('utf-8'),
                              'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=ClearCache)',),
                             (control.lang(32009).encode('utf-8'),
                              'RunPlugin(plugin://plugin.video.rlsbbplus/?mode=setviews)',)],
                            img=IconPath + 'search.png', fanart=FANART)
        lst += [(search)]
    dbcur.close()

    if delete_option:
        addon.add_directory({'mode': 'del_search_items'},
                            {'title': control.lang(32016).encode('utf-8')},
                            img=IconPath + 'search.png', fanart=FANART, is_folder=False)

    control.content(int(sys.argv[1]), 'videos')
    control.directory(int(sys.argv[1]))
    view.setView('videos', {'skin.estuary': 55, 'skin.confluence': 500})


def clear_Title(txt):
    txt = re.sub('<.+?>', '', txt)
    txt = txt.replace("&quot;", "\"").replace('()', '').replace("&#038;", "&").replace('&#8211;', ':')
    txt = txt.replace("&amp;", "&").replace('&#8217;', "'").replace('&#039;', ':').replace('&#;', '\'')
    txt = txt.replace("&#38;", "&").replace('&#8221;', '"').replace('&#8216;', '"').replace('&#160;', '')
    txt = txt.replace("&nbsp;", "").replace('&#8220;', '"').replace('\t', ' ').replace('\n', ' ')
    return txt


def setviews():
    try:
        control.idle()

        items = [
            (control.lang(32017).encode('utf-8'), 'addons'),
            (control.lang(32018).encode('utf-8'), 'movies'),
            (control.lang(32019).encode('utf-8'), 'files')
        ]

        select = control.selectDialog([i[0] for i in items], 'SELECT')

        if select == -1:
            raise Exception()

        content = items[select][1]

        title = control.lang(32020).encode('utf-8')

        poster, banner, fanart = ICON, BANNER, FANART

        addon.add_directory({'mode': 'addView', 'content': content},
                            {'type': 'video', 'title': title, 'icon': poster, 'thumb': poster,
                             'poster': poster, 'banner': banner},
                            img=ICON, fanart=FANART)
        control.content(int(sys.argv[1]), content)
        control.directory(int(sys.argv[1]))
        view.setView(content, {})
    except:
        quit()


class Thread(threading.Thread):

    def __init__(self, target, *args):
        # Initialize the base class FIRST: Thread.__init__ sets self._target = None
        # (target defaults to None), which previously overwrote our assignment and
        # made every link-test thread crash with "'NoneType' object is not callable".
        threading.Thread.__init__(self)
        self._target = target
        self._args = args

    def run(self):
        self._target(*self._args)


# with "start" above: how long loading took, and - if a run ever hangs again -
# whether it hung while loading (start with no ready) or in the route itself
addon.log('ready in %.1fs (mode=%s)' % (time.time() - _INVOKED_AT, mode))

if mode == 'main':
    MainMenu()
elif mode == 'Categories':
    Categories(section)
elif mode == 'GetTitles':
    GetTitles(section, url, startPage, numOfPages)
# elif mode == 'GetPack':
#     GetPack(section, url, img, plot)
# elif mode == 'GetLinksPack':
#     GetLinksPack(section, url, img, plot)
elif mode == 'GetLinks':
    GetLinks(section, url, img, plot)
elif mode == 'search_menu':
    search_menu()
elif mode == 'search_bb':
    search.Search_bb(url)
elif mode == 'del_search_items':
    from resources.lib.modules import search

    search.search_clear()
elif mode == 'del_search_item':
    from resources.lib.modules import search

    search.del_search(query)
elif mode == 'play_trailer':
    _tn = addon.queries.get('t_title') or title or ''
    _ty = addon.queries.get('t_year') or None
    _tk = addon.queries.get('t_kind') or None
    _tu = addon.queries.get('t_url') or None
    resolve_trailer(_tn, _ty, _tk, url=_tu)
elif mode == 'autoplay':
    AutoPlay(url, img, plot)
elif mode == 'autoplay_skip':
    _handle_source_skip(url, addon.queries.get('act', 'toggle'))
elif mode == 'show_skipped':
    show_skipped_sources()
elif mode == 'autoplay_cancel':
    _handle_autoplay_cancel()
elif mode == 'sitesubs':
    # attach the release's own site subtitle to whatever is playing now
    try:
        p = xbmc.Player()
        if not p.isPlayingVideo():
            control.infoDialog('[COLOR red]Nothing is playing[/COLOR]', NAME, ICON, 3000)
        else:
            from resources.lib.modules import sitesubs
            url = ''
            try:
                url = p.getPlayingFile()
            except Exception:
                pass
            fname = url.split('?')[0].rstrip('/').split('/')[-1] if url else (title or '')
            pick = sitesubs.auto_attach(
                url, fname,
                cache_dir=os.path.join(control.dataPath, 'release-cache'))
            if pick:
                p.setSubtitles(pick)
                control.infoDialog('[COLOR lime]Site subtitle:[/COLOR] %s' % os.path.basename(pick), NAME, ICON, 5000)
            else:
                control.infoDialog('[COLOR gold]No site subtitle found for this release[/COLOR]', NAME, ICON, 4000)
    except Exception as e:
        control.infoDialog('[COLOR red]Site subtitle failed: %s[/COLOR]' % e, NAME, ICON, 4000)
elif mode == 'PlayVideo':
    metadata_json = addon.queries.get('metadata', None)
    try:
        metadata = json.loads(metadata_json) if metadata_json else None
    except:
        metadata = None
    PlayVideo(url, title, img, plot, metadata)
elif mode == 'report_bug':
    report_bug()
elif mode == 'settings':
    control.Settings(ADDON.getAddonInfo('id'))
elif mode == 'ResolverSettings':
    import resolveurl

    resolveurl.display_settings()
# elif mode == 'RealDebrid':
#    xbmc.executebuiltin('XBMC.RunPlugin(plugin://script.module.resolveurl/?mode=auth_rd)')
elif mode == 'ClearCache':
    cache.delete(control.cacheFile, False)
    clear_release_cache()
elif mode == 'forceupdate':
    control.infoDialog(control.lang(32021).encode('utf-8'))
    control.execute('UpdateAddonRepos')
elif mode == 'eztv':
    eztv_menu()
elif mode == 'eztv_latest':
    eztv_latest(url)
elif mode == 'eztv_calendar':
    url = '{0}/calendar/'.format(eztv_base)
    eztv_calendar(url)
elif mode == 'eztv_search':
    eztv_search()
elif mode == 'open_page':
    open_episode_page(url)
elif mode == 'open_show':
    open_show(url)
elif mode == 'addView':
    view.addView(content)
elif mode == 'setviews':
    setviews()
elif mode == 'del_views':
    view.view_clear()
elif mode == 'downloadlist':
    downloads_root()
elif mode == 'download':
    download(title, img, url)
elif mode == 'recom':
    recommended_movies(url)
elif mode == 'foreign':
    foreign_movies(url)
elif mode == 'open_news':
    from resources.lib.modules import newsbox

    newsbox.welcome()
