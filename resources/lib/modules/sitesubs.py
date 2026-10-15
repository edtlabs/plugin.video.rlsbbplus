# -*- coding: utf-8 -*-
# Site subtitle support: the RLSBB+ listing header links a "Subtitles"
# NFO page which contains sub.rar mirrors (nitroflare/rapidgator/uploady).
# The rar (password "sub") holds SRTs for the release's variants.
#
# Flow (xbmc-free core so it can be tested standalone):
#   release page html -> nfo.protected.to links -> the NFO page that has
#   sub.rar links -> Real-Debrid unrestrict -> download rar -> unrar binary
#   (password "sub") -> pick the SRT/ASS matching the playing file's release
#   name -> hand the path to Player.setSubtitles().
#
# unrar binary is expected at /data/local/tmp/rbb/unrar/unrar with its two
# libs alongside (libandroid-support.so, libc++_shared.so).

import os
import re
import shutil
import subprocess
import tempfile

import requests

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
RAR_PASSWORD = 'sub'
UNRAR_DIR = '/data/local/tmp/rbb/unrar'

RD_API = 'https://api.real-debrid.com/rest/1.0'
RD_OAUTH = 'https://api.real-debrid.com/oauth/v2'
RD_GRANT = 'http://oauth.net/grant_type/device/1.0'
RESOLVEURL_ID = 'script.module.resolveurl'
_RD_KEY = 'RealDebridResolver_%s'


def _dbg(msg):
    try:
        import xbmc
        xbmc.log('sitesubs: %s' % msg, xbmc.LOGINFO)
    except Exception:
        print('sitesubs: %s' % msg)


# ---------------------------------------------------------------------------
# resolving the sub.rar for a release
# ---------------------------------------------------------------------------

def find_sub_rar(release_html, timeout=20):
    """Given a release page's html, return all sub.rar hoster links (mirror
    fallback order: as they appear on the NFO pages).

    The release header links its sub.rar mirrors through an NFO page whose
    anchor text is literally 'Subtitles', so those NFO pages are tried
    first; the per-variant NFO links only hold the plain NFO text.
    """
    body = re.sub(r'<script.*?</script>', '', release_html or '', flags=re.S)
    subs_first, others = [], []
    seen = set()
    for m in re.finditer(
            r'<a\s[^>]*?href="(https?://nfo\.protected\.to/f-[a-z0-9]+)"[^>]*>(.*?)</a>',
            body, re.I | re.S):
        u = m.group(1)
        if u in seen:
            continue
        seen.add(u)
        text = re.sub(r'<[^>]+>', ' ', m.group(2) or '').lower()
        (subs_first if 'subtitle' in text else others).append(u)
    for nid in re.findall(r'href="https?://nfo\.protected\.to/f-([a-z0-9]+)"',
                          body, re.I):
        u = 'http://nfo.protected.to/f-' + nid
        if u not in seen:
            seen.add(u)
            others.append(u)
    for u in subs_first + others:
        try:
            r = requests.get(u, headers={'User-Agent': UA}, timeout=timeout)
            b = re.sub(r'<script.*?</script>', '', r.text, flags=re.S)
            links = re.findall(r'https?://[^\s<>"\']+', b)
            rar = [l for l in links if '.rar' in l.lower() and any(
                h in l.lower() for h in (
                    'nitroflare.com', 'rapidgator.net', 'uploady.io',
                    'frdl.io', '1fichier.com', 'turbobit.net', 'filespayout'))]
            if rar:
                return rar
        except Exception as e:
            _dbg('nfo fetch failed %s: %s' % (u, e))
    return []


def _rd_setting(key):
    """One of ResolveURL's Real-Debrid settings ('token', 'refresh',
    'client_id', 'client_secret'), or ''.

    Kodi's live copy comes first: ResolveURL renews an expired token during
    playback and Kodi holds the new one in memory, so the settings FILE can
    still carry the dead token. The file is only the fallback. Values are
    never logged.
    """
    name = _RD_KEY % key
    try:
        import xbmcaddon
        v = xbmcaddon.Addon(RESOLVEURL_ID).getSetting(name)
        if v:
            return v.strip()
    except Exception:
        pass
    try:
        import xbmcaddon
        import xbmcvfs
        p = xbmcvfs.translatePath(xbmcaddon.Addon(RESOLVEURL_ID).getAddonInfo('profile'))
        with open(os.path.join(p, 'settings.xml')) as f:
            m = re.search(r'<setting id="%s"[^>]*>([^<]+)</setting>' % re.escape(name), f.read())
        if m:
            return m.group(1).strip()
    except Exception as e:
        _dbg('rd %s lookup failed: %s' % (key, e))
    return ''


def _rd_token():
    """Real-Debrid access token from ResolveURL's settings, or None.

    (It used to look for an id "RDtoken"/"Rtoken", which ResolveURL never
    writes - it only worked through a loose fallback pattern, and only ever
    read the file, never Kodi's current value.)"""
    return _rd_setting('token') or None


def _rd_refresh():
    """Renew an expired Real-Debrid access token and return the new one.

    Same device-flow refresh ResolveURL performs on a 401, and the result is
    stored back in ResolveURL so playback and site subtitles keep sharing one
    login. Unlike ResolveURL, a failed refresh changes NOTHING (ResolveURL
    wipes the whole authorisation) - it only means no site subtitle this time.
    """
    cid, secret, refresh = (_rd_setting('client_id'), _rd_setting('client_secret'),
                            _rd_setting('refresh'))
    if not (cid and secret and refresh):
        _dbg('RD token expired and no refresh credentials - re-authorise '
             'Real-Debrid in ResolveURL settings')
        return None
    try:
        r = requests.post(RD_OAUTH + '/token', timeout=20,
                          data={'client_id': cid, 'client_secret': secret,
                                'code': refresh, 'grant_type': RD_GRANT})
        js = r.json() if r.status_code == 200 else {}
    except Exception as e:
        _dbg('RD token refresh failed: %s' % e)
        return None
    token = js.get('access_token')
    if not token:
        _dbg('RD token refresh refused (HTTP %s) - re-authorise Real-Debrid '
             'in ResolveURL settings' % r.status_code)
        return None
    try:
        import xbmcaddon
        a = xbmcaddon.Addon(RESOLVEURL_ID)
        a.setSetting(_RD_KEY % 'token', token)
        if js.get('refresh_token'):
            a.setSetting(_RD_KEY % 'refresh', js['refresh_token'])
    except Exception as e:
        _dbg('RD token refreshed but not stored: %s' % e)
    _dbg('RD token refreshed')
    return token


def _unrestrict(link, token, timeout=30):
    """(http status, download url or None) for one RD unrestrict call."""
    r = requests.post(RD_API + '/unrestrict/link',
                      headers={'Authorization': 'Bearer ' + token},
                      data={'link': link}, timeout=timeout)
    if r.status_code != 200:
        _dbg('RD unrestrict failed %s: %s' % (r.status_code, r.text[:100]))
        return r.status_code, None
    return 200, r.json().get('download')


def unrestrict(link, token, timeout=30):
    return _unrestrict(link, token, timeout)[1]


def download_rar(rar_links, token, timeout=90):
    """RD-unrestrict + download the rar, trying each mirror; returns local
    path or None. An expired token (401 bad_token) is renewed once and the
    same mirror retried - before this, every subtitle failed from the moment
    the token expired until something else happened to renew it."""
    if isinstance(rar_links, str):
        rar_links = [rar_links]
    refreshed = False
    for link in rar_links:
        status, dl = _unrestrict(link, token)
        if status == 401 and not refreshed:
            refreshed = True
            new = _rd_refresh()
            if new:
                token = new
                status, dl = _unrestrict(link, token)
        if not dl:
            continue
        try:
            r = requests.get(dl, headers={'User-Agent': UA},
                             timeout=timeout, stream=True)
            if r.status_code != 200:
                continue
            fd, path = tempfile.mkstemp(suffix='.rar')
            with os.fdopen(fd, 'wb') as f:
                shutil.copyfileobj(r.raw, f)
            return path
        except Exception as e:
            _dbg('rar download failed (%s): %s' % (link, e))
    return None


# ---------------------------------------------------------------------------
# extraction + matching
# ---------------------------------------------------------------------------

def extract(rar_path, out_dir):
    """Extract with the unrar binary (password 'sub'). Returns list of files."""
    unrar = os.path.join(UNRAR_DIR, 'unrar')
    if not os.path.exists(unrar):
        _dbg('unrar binary missing at %s' % unrar)
        return []
    env = dict(os.environ)
    env['LD_LIBRARY_PATH'] = UNRAR_DIR
    try:
        os.makedirs(out_dir, exist_ok=True)
        p = subprocess.run([unrar, 'x', '-o+', '-p' + RAR_PASSWORD,
                            '-idcdp', rar_path, out_dir + '/'],
                           env=env, capture_output=True, timeout=60)
        if p.returncode != 0:
            _dbg('unrar rc=%d %s' % (p.returncode, p.stderr[-200:]))
        out = []
        for root, _dirs, files in os.walk(out_dir):
            for f in files:
                out.append(os.path.join(root, f))
        return out
    except Exception as e:
        _dbg('unrar failed: %s' % e)
        return []


def _norm(s):
    s = (s or '').lower()
    # 'H.264' / 'x.265' and 'h264' are the same codec tag
    s = re.sub(r'\b([hx])[ ._-]?(26[45])\b', r'\1\2', s)
    s = re.sub(r'[\[\]\(\)]', ' ', s)
    s = re.sub(r'[^a-z0-9]+', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


# 's01e04', 's2026e167', double episodes 's01e04e05' - WHICH episode a
# release is. One character changes the video completely, so it is compared
# exactly and never by overlap.
_EPISODE_TOKEN_RE = re.compile(r's\d+(?:e\d+)+', re.I)
_YEAR_TOKEN_RE = re.compile(r'(?:19|20)\d{2}')
_RES_TOKENS = ('2160p', '1080p', '1080i', '720p', '576p', '480p', '4k')


def _release_tokens(name):
    """Normalised tokens of a release file name (extension stripped)."""
    base = re.sub(r'\.(mkv|mp4|avi|m4v|ts|webm|srt|ass|ssa|sub|vtt)$', '',
                  os.path.basename(name or ''), flags=re.I)
    return _norm(base).split()


def _episode_token(tokens):
    """The season/episode token in a token list ('s01e04'), or ''."""
    for t in tokens:
        if _EPISODE_TOKEN_RE.fullmatch(t):
            return t
    return ''


def _resolution(tokens):
    """The resolution token ('1080p') in a token list, or ''."""
    for t in tokens:
        if t in _RES_TOKENS:
            return t
    return ''


def _release_tail_tokens(name):
    """The identifying part of a release name: everything AFTER the year
    (or from the SxxExx token when there is no year; the whole name when
    neither is present).

    Full show/movie titles are long and usually abbreviated - the playing
    file may be 'I.O.O.T.F.2026.1080p.WEBRip...' while the subtitle inside
    sub.rar spells the title out - so title words are a poor matching key.
    The tail (SxxExx + quality + source + group) is what stays stable across
    the variants of one release.
    """
    tokens = _release_tokens(name)
    start = None
    for i, t in enumerate(tokens):
        if _YEAR_TOKEN_RE.fullmatch(t):
            start = i + 1          # 'the file information AFTER the year'
            break
    if start is None:
        for i, t in enumerate(tokens):
            if _EPISODE_TOKEN_RE.fullmatch(t):
                start = i
                break
    return tokens[start:] if start is not None else tokens


_TITLE_STOPWORDS = frozenset(('the', 'a', 'an', 'of', 'and', 'in', 'on', 'to'))


def _title_tokens(name):
    """The title words of a release name: everything BEFORE the year or the
    SxxExx token. Empty when the name has neither (no title to compare)."""
    tokens = _release_tokens(name)
    for i, t in enumerate(tokens):
        if _YEAR_TOKEN_RE.fullmatch(t) or _EPISODE_TOKEN_RE.fullmatch(t):
            return tokens[:i]
    return []


def _title_of(tokens):
    """_title_tokens() for an already-normalised token list (page h1)."""
    for i, t in enumerate(tokens):
        if _YEAR_TOKEN_RE.fullmatch(t) or _EPISODE_TOKEN_RE.fullmatch(t):
            return tokens[:i]
    return []


def _titles_agree(a, b):
    """Could title token lists `a` and `b` name the same show/movie?

    The subtitle's title only has to be RECOGNISABLY the same, not equal:
    one shared real word is enough ('bobby flays the line' vs 'bobby flay
    the line'), and an abbreviation matches its spelled-out form
    ('i o o t f' vs 'invasion of ...'). What it must never do is pass a
    different show - 'the drop a snowfall saga' was attached to
    'bobby flays the line' because both were S01E06 1080p WEB h264 and the
    title was not compared at all.
    """
    if not a or not b:
        return True                       # nothing to compare: do not block
    wa = set(a) - _TITLE_STOPWORDS
    wb = set(b) - _TITLE_STOPWORDS
    if wa & wb:
        return True

    def _initials(tokens):
        return ''.join(t[0] for t in tokens if t)

    def _squash(tokens):
        return ''.join(tokens)

    for x, y in ((a, b), (b, a)):
        sx = _squash(x)
        if len(sx) >= 2 and sx in (_initials(y), _initials(
                [t for t in y if t not in _TITLE_STOPWORDS])):
            return True
    return False


def best_match(files, playing_name):
    """Pick the sub file whose release tag best matches the playing file.

    Keyed on the release TAIL (everything after the year, e.g.
    's01e04 1080p hdtv h264 darkflix'), so an abbreviated or differently
    spelled title cannot sink an otherwise exact episode/quality/group
    match. Full-name overlap only breaks ties, and a season/episode token
    mismatch is penalised hard so the wrong episode never wins.
    """
    if not files:
        return None
    t_tokens = _release_tokens(playing_name)
    t_tail = _release_tail_tokens(playing_name)
    t_sxxexx = _episode_token(t_tokens)
    t_res = _resolution(t_tokens)
    t_title = _title_tokens(playing_name)

    def _sub_title(path):
        return _title_tokens(re.sub(r'_track\d+.*$', '', os.path.basename(path)))

    # Never attach another title's subtitle, however well its tail matches.
    # Only enforced when the playing name really is a release name (has a
    # year or SxxExx); an obfuscated stream name has no title to compare.
    if t_title:
        kept = [p for p in files if _titles_agree(t_title, _sub_title(p))]
        if len(kept) != len(files):
            _dbg('ignored %d subtitle(s) for a different title' % (len(files) - len(kept)))
        files = kept
        if not files:
            return None

    def score(path):
        base = os.path.basename(path)
        stripped = re.sub(r'_track\d+.*$', '', base)
        b_tokens = _release_tokens(stripped)
        b_tail = _release_tail_tokens(stripped)
        tail_overlap = len(set(t_tail) & set(b_tail))
        full_overlap = len(set(t_tokens) & set(b_tokens))
        s = 15 * tail_overlap                   # the tail is the matching key
        s += 2 * (full_overlap - tail_overlap)  # title words only break ties
        b_sxxexx = _episode_token(b_tokens)
        if t_sxxexx and b_sxxexx:
            s += 40 if t_sxxexx == b_sxxexx else -60   # right episode / wrong
        b_res = _resolution(b_tokens)
        if t_res and b_res:
            s += 8 if t_res == b_res else -8           # resolution must agree
        if base.lower().endswith('.srt'):
            s += 3                                     # prefer srt over ass
        return s

    ranked = sorted(files, key=lambda p: (-score(p), os.path.basename(p)))
    best = ranked[0]
    # A penalty alone is not enough: with only the wrong episode in the
    # archive it would still win. A wrong episode is never attached.
    b_base = re.sub(r'_track\d+.*$', '', os.path.basename(best))
    b_sxxexx = _episode_token(_release_tokens(b_base))
    if t_sxxexx and b_sxxexx and t_sxxexx != b_sxxexx:
        return None
    return best


def _slug(name):
    """Release file name -> site slug (caught.in.the.act...S04E24...EDITH.mkv
    -> caught-in-the-act-unfaithful-s04e24-1080p-web-h264-edith)."""
    s = re.sub(r'\.(mkv|mp4|avi|m4v|ts|webm)$', '', name or '', flags=re.I)
    s = re.sub(r'[^A-Za-z0-9]+', '-', s).strip('-').lower()
    return s or None


_OOPS_RE = re.compile(r'Oops! That page can', re.I)


def _page_identity(html):
    """The release name a page says it is (its h1), or ''."""
    try:
        m = re.search(r'<h1[^>]*>(.*?)</h1>', html or '', re.S | re.I)
        if not m:
            return ''
        t = re.sub(r'<[^>]+>', ' ', m.group(1))
        t = re.sub(r'&#[0-9]+;|&amp;|&nbsp;', ' ', t)
        return re.sub(r'\s+', ' ', t).strip()
    except Exception:
        return ''


def _page_matches(html, name):
    """Does this page really look like the release we are playing?

    The site answers unknown slugs with HTTP 200 and an 'Oops! That page
    can't be found.' shell, and the search can return near-misses, so every
    fetched page is checked before it is used or cached. A different
    episode of the same show is a different release, full stop.
    """
    have = _page_identity(html)
    if not have or _OOPS_RE.search(have):
        return False
    want = _release_tokens(name)
    have_t = _norm(have).split()
    if not want or not have_t:
        return False
    we, he = _episode_token(want), _episode_token(have_t)
    if we and he and we != he:
        return False
    # Same episode number is not the same show: 'The Drop A Snowfall Saga
    # S01E06 1080p WEB h264' shares five tokens with 'Bobby Flays The Line
    # S01E06 1080p WEB h264' and used to pass on the overlap alone.
    if not _titles_agree(_title_tokens(name), _title_of(have_t)):
        return False
    shared = len(set(want) & set(have_t))
    return shared >= max(2, int(min(len(want), len(have_t)) * 0.5))


def _cached_page_html(cache_dir, slug):
    if not cache_dir or not slug:
        return ''
    try:
        p = os.path.join(cache_dir, slug + '.html')
        if os.path.exists(p):
            with open(p, 'r', encoding='utf-8', errors='replace') as f:
                return f.read()
    except Exception:
        pass
    return ''


def _fetch_page(url, timeout=20):
    try:
        r = requests.get(url, headers={'User-Agent': UA}, timeout=timeout)
        if r.status_code == 200:
            return r.text
    except Exception:
        pass
    return ''


def _search_query(name):
    """Site-search query for a release file name: title words plus the year
    or episode token, without quality/group noise."""
    tokens = _release_tokens(name)
    if not tokens:
        return ''
    cut = len(tokens)
    for i, t in enumerate(tokens):
        if _YEAR_TOKEN_RE.fullmatch(t) or _EPISODE_TOKEN_RE.fullmatch(t):
            cut = i + 1
            break
    return '.'.join(tokens[:cut])


def _search_release_page(name, timeout=15, max_candidates=3):
    """Site-search fallback for when the slug rebuilt from a file name misses.

    The site slugs release titles differently than stream file names (long
    titles get abbreviated), so a rebuilt slug can 404. The first result
    whose page really is this release (h1 vs file name) wins.
    """
    q = _search_query(name)
    if not q:
        return ''
    try:
        r = requests.get('https://search.rlsbb.in/', params={'s': q},
                         headers={'User-Agent': UA}, timeout=timeout)
        if r.status_code != 200:
            return ''
        cands = []
        for m in re.finditer(r'entry-title[^>]*>\s*<a[^>]*href="([^"]+)"',
                             r.text, re.I):
            u = m.group(1)
            if u not in cands:
                cands.append(u)
        for u in cands[:max_candidates]:
            html = _fetch_page(u if u.endswith('/') else u + '/', timeout)
            if html and _page_matches(html, name):
                _dbg('search fallback found page: %s' % u)
                return html
    except Exception as e:
        _dbg('site search failed: %s' % e)
    return ''


def release_html_for(name, cache_dir=None, page_url=None):
    """Release page html for a playing file. Returns html or ''.

    Order: the page the user actually browsed (page_url, written by AutoPlay
    while it drives playback - far more reliable than any slug rebuild), the
    48 h release cache, the site under the slug rebuilt from the file name,
    and finally the site search. Pages that are not really this release are
    never used or cached.
    """
    html = ''
    if page_url:
        slug = page_url.rstrip('/').rsplit('/', 1)[-1]
        html = _cached_page_html(cache_dir, slug)
        if 'nfo.protected.to' not in html:
            html = _fetch_page(page_url) or html
        if not _page_matches(html, name):
            html = ''
    if not html:
        slug = _slug(name)
        if slug:
            html = _cached_page_html(cache_dir, slug)
            if 'nfo.protected.to' not in html:
                fetched = _fetch_page('https://post.rlsbb.in/%s/' % slug)
                if fetched and _page_matches(fetched, name):
                    html = fetched
            if html and not _page_matches(html, name):
                html = ''
    if not html:
        html = _search_release_page(name)
    return html or ''


def auto_attach(playing_url, name, cache_dir=None, page_url=None):
    """High level: find the release's page, pull its sub.rar, extract and
    return the best-matching subtitle path (or None). Never raises."""
    try:
        html = release_html_for(name, cache_dir, page_url=page_url)
        if not html:
            _dbg('no release page for %s' % name)
            return None
        return get_site_subtitle(html, name, work_root=(
            os.path.join(os.path.dirname(cache_dir.rstrip('/')),
                         'subtitles') if cache_dir else None))
    except Exception as e:
        _dbg('auto_attach error: %s' % e)
        return None


def get_site_subtitle(release_html, playing_name, work_root=None):
    """Full chain; returns path of the extracted sub file (copied to a stable
    location) or None. Never raises."""
    try:
        rar_links = find_sub_rar(release_html)
        if not rar_links:
            _dbg('no sub.rar in release NFO links')
            return None
        _dbg('sub.rar mirrors: %d' % len(rar_links))
        token = _rd_token()
        if not token:
            _dbg('no RD token; cannot fetch site subs')
            return None
        rar_path = download_rar(rar_links, token)
        if not rar_path:
            return None
        root = work_root or os.path.join(tempfile.gettempdir(), 'rbb_subs')
        run_dir = None
        try:
            # Extract into a FRESH directory for this archive only. extract()
            # lists everything under the directory it is given, and it used to
            # be given the shared subtitle cache - so every SRT ever extracted
            # (87 files from the previous release) competed with this
            # release's own, and the previous show's subtitle won.
            os.makedirs(root, exist_ok=True)
            run_dir = tempfile.mkdtemp(prefix='extract-', dir=root)
            files = extract(rar_path, run_dir)
            pick = best_match(files, playing_name)
            _dbg('extracted %d files; best match: %s' % (
                len(files), pick and os.path.basename(pick)))
            if not pick:
                return None
            # stable destination next to our other subtitle caches
            safe = re.sub(r'[^A-Za-z0-9_.\[\]-]+', '_',
                          os.path.basename(pick))
            dest = os.path.join(root, safe)
            if os.path.abspath(pick) != os.path.abspath(dest):
                shutil.copyfile(pick, dest)
            return dest
        finally:
            try:
                os.remove(rar_path)
            except OSError:
                pass
            if run_dir:
                shutil.rmtree(run_dir, ignore_errors=True)
    except Exception as e:
        _dbg('site subtitle chain error: %s' % e)
        return None
