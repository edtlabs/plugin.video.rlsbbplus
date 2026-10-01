# -*- coding: utf-8 -*-
# Site subtitle support: the ReleaseBB listing header links a "Subtitles"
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
    fallback order: as they appear on the NFO pages)."""
    nfo_ids = re.findall(r'href="https?://nfo\.protected\.to/f-([a-z0-9]+)"',
                         release_html or '', re.I)
    seen = set()
    for nid in nfo_ids:
        if nid in seen:
            continue
        seen.add(nid)
        try:
            r = requests.get('http://nfo.protected.to/f-' + nid,
                             headers={'User-Agent': UA}, timeout=timeout)
            body = re.sub(r'<script.*?</script>', '', r.text, flags=re.S)
            links = re.findall(r'https?://[^\s<>"\']+', body)
            rar = [l for l in links if '.rar' in l.lower() and any(
                h in l.lower() for h in (
                    'nitroflare.com', 'rapidgator.net', 'uploady.io',
                    'frdl.io', '1fichier.com', 'turbobit.net', 'filespayout'))]
            if rar:
                return rar
        except Exception as e:
            _dbg('nfo fetch failed %s: %s' % (nid, e))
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


def best_match(files, playing_name):
    """Pick the sub file whose release tag best matches the playing file."""
    if not files:
        return None
    target = _norm(re.sub(r'\.(mkv|mp4|avi|m4v|ts)$', '',
                          os.path.basename(playing_name or '')))
    t_tokens = set(target.split())

    def score(path):
        base = os.path.basename(path)
        low = base.lower()
        s = 0
        base_tokens = set(_norm(re.sub(r'_track\d+.*$', '', base)).split())
        s += 10 * len(t_tokens & base_tokens)          # release-name overlap
        if '1080p' in low and '1080p' in target:
            s += 6
        if '720p' in low and '720p' in target:
            s += 5
        if low.endswith('.srt'):
            s += 3                                       # prefer srt over ass
        if re.search(r'720p|480p|hevc|x265|av1', low) and '1080p' in target:
            s -= 2                                       # wrong resolution
        return s

    ranked = sorted(files, key=lambda p: (-score(p), os.path.basename(p)))
    return ranked[0]


def _slug(name):
    """Release file name -> site slug (caught.in.the.act...S04E24...EDITH.mkv
    -> caught-in-the-act-unfaithful-s04e24-1080p-web-h264-edith)."""
    s = re.sub(r'\.(mkv|mp4|avi|m4v|ts|webm)$', '', name or '', flags=re.I)
    s = re.sub(r'[^A-Za-z0-9]+', '-', s).strip('-').lower()
    return s or None


def release_html_for(name, cache_dir=None):
    """Release page html for a playing file: cached page first, then the site.
    Returns html or ''."""
    slug = _slug(name)
    if not slug:
        return ''
    html = ''
    if cache_dir:
        try:
            p = os.path.join(cache_dir, slug + '.html')
            if os.path.exists(p):
                with open(p, 'r', encoding='utf-8', errors='replace') as f:
                    html = f.read()
        except Exception:
            html = ''
    if 'nfo.protected.to' not in html:
        try:
            r = requests.get('https://post.rlsbb.in/%s/' % slug,
                             headers={'User-Agent': UA}, timeout=20)
            if r.status_code == 200:
                html = r.text
        except Exception:
            pass
    return html or ''


def auto_attach(playing_url, name, cache_dir=None):
    """High level: find the release's page, pull its sub.rar, extract and
    return the best-matching subtitle path (or None). Never raises."""
    try:
        html = release_html_for(name, cache_dir)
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
