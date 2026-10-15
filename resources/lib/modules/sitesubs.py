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


def _rd_token():
    """Real-Debrid token from resolveurl's stored settings."""
    try:
        import xbmcaddon
        import xbmcvfs
        a = xbmcaddon.Addon('script.module.resolveurl')
        p = xbmcvfs.translatePath(a.getAddonInfo('profile'))
        with open(os.path.join(p, 'settings.xml')) as f:
            m = re.search(r'id="RD?token"[^>]*>([^<]+)<', f.read(), re.I)
        if m:
            return m.group(1)
        m = re.search(r'token">([A-Z0-9]{20,})</setting>', open(
            os.path.join(p, 'settings.xml')).read())
        if m:
            return m.group(1)
    except Exception as e:
        _dbg('rd token lookup failed: %s' % e)
    return None


def unrestrict(link, token, timeout=30):
    r = requests.post(RD_API + '/unrestrict/link',
                      headers={'Authorization': 'Bearer ' + token},
                      data={'link': link}, timeout=timeout)
    if r.status_code != 200:
        _dbg('RD unrestrict failed %s: %s' % (r.status_code, r.text[:100]))
        return None
    return r.json().get('download')


def download_rar(rar_links, token, timeout=90):
    """RD-unrestrict + download the rar, trying each mirror; returns local
    path or None."""
    if isinstance(rar_links, str):
        rar_links = [rar_links]
    for link in rar_links:
        dl = unrestrict(link, token)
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
    return ranked[0]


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
        try:
            root = work_root or os.path.join(tempfile.gettempdir(), 'rbb_subs')
            files = extract(rar_path, root)
            pick = best_match(files, playing_name)
            _dbg('extracted %d files; best match: %s' % (
                len(files), pick and os.path.basename(pick)))
            if not pick:
                return None
            # stable destination next to our other subtitle caches
            dest_dir = root
            os.makedirs(dest_dir, exist_ok=True)
            safe = re.sub(r'[^A-Za-z0-9_.\[\]-]+', '_',
                          os.path.basename(pick))
            dest = os.path.join(dest_dir, safe)
            if os.path.abspath(pick) != os.path.abspath(dest):
                shutil.copyfile(pick, dest)
            return dest
        finally:
            try:
                os.remove(rar_path)
            except OSError:
                pass
    except Exception as e:
        _dbg('site subtitle chain error: %s' % e)
        return None
