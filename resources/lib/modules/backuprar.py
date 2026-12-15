# -*- coding: utf-8 -*-
# Single File RAR backup support.
#
# Each release page lists "Single File RAR: RAPiDGATOR Backup" links next to
# the normal uploads.  They are not streams: the backup link opens an NFO page
# (or an apex protected.to gate) that leads to a hoster page holding one .rar
# archive.  Real-Debrid unrestricts the hoster link (the same way sub.rar is
# fetched in sitesubs.py), and the archive itself is a RAR4 "stored" (method
# m0), unencrypted file: its video payload is one contiguous range after the
# RAR header.  That lets playback start after BACKUP_START_PERCENT (25%) of the
# payload is downloaded, while the rest keeps downloading in the background.
#
# The extracted bytes live in a sparse file in the add-on profile and are
# served over an ephemeral 127.0.0.1 HTTP server during playback.  The server
# knows the full video size from the RAR header, streams bytes as they arrive,
# and fetches small missing ranges (such as the Matroska cue tail a player asks
# for at open) directly from the hoster download URL.

import http.server
import os
import re
import socketserver
import struct
import threading
import time
from urllib.parse import quote, urlparse

import requests

try:
    from . import sitesubs
except (ImportError, ValueError):
    import sitesubs

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')

BACKUP_START_PERCENT = 25
MAX_BACKUP_ATTEMPTS = 5
CHUNK_SIZE = 256 * 1024
HTTP_CHUNK = 64 * 1024
ON_DEMAND_MAX = 8 * 1024 * 1024
BACKUP_CACHE_MAX_AGE = 24 * 3600

RAR4_SIG = b'Rar!\x1a\x07\x00'
RAR5_SIG = b'Rar!\x1a\x07\x01\x00'
VIDEO_EXTS = ('.mkv', '.mp4', '.m4v', '.avi', '.mov', '.ts', '.webm',
              '.flv', '.wmv', '.mpg', '.mpeg')

ARCHIVE_HOSTS = (
    'rapidgator.net', 'rg.to', 'nitroflare.com', 'uploady.io', 'frdl.io',
    'frdl.my', 'frdl.by', '1fichier.com', 'turbobit.net',
    'filespayout.com', 'filespayouts.com', 'fileq.net',
    'clicknupload.com', 'clicknupload.to', 'usersdrive.com',
)


def _host_matches(host, hosts):
    """True only for an exact host or one of its subdomains."""
    return any(host == h or host.endswith('.' + h) for h in hosts)

_ANCHOR_RE = re.compile(
    r'<a\b[^>]*?href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
_STRONG_RE = re.compile(r'<strong\b[^>]*>(.*?)</strong>', re.I | re.S)
_GATE_LINK_RE = re.compile(
    r'https?://(?:www\.)?protected\.to/f-[A-Za-z0-9]+', re.I)
_DIRECT_URL_RE = re.compile(r'https?://[^\s<>"\']+', re.I)


class BackupError(Exception):
    pass


class BackupAuthError(BackupError):
    """Real-Debrid is not authorised; retrying other backup variants cannot help."""
    pass


def rd_configured():
    """True when a Real-Debrid token is stored (before any network call)."""
    try:
        return bool(sitesubs._rd_token())
    except Exception:
        return False


def _dbg(msg):
    try:
        import xbmc
        xbmc.log('backuprar: %s' % msg, xbmc.LOGINFO)
    except Exception:
        print('backuprar: %s' % msg)


def _clean_text(s):
    import html
    s = re.sub(r'<[^>]+>', ' ', s or '')
    s = html.unescape(s)
    return re.sub(r'\s+', ' ', s).strip()


def _quality_rank(name):
    """Sort tier, matching default.py's _quality_tier (best first)."""
    t = (name or '').lower()
    if re.search(r'2160p|[\.\- ]4k[\.\- ]|uhd', t):
        return 4
    if re.search(r'1080[pi]', t):
        return 0
    if re.search(r'720[pi]', t):
        return 1
    if re.search(r'(540|480)[pi]', t) or 'dvdrip' in t or 'hdtv' in t:
        return 3
    return 2


def _variant_before(html, pos):
    """The release variant name nearest before a backup link."""
    start = max(0, pos - 2000)
    prefix = html[start:pos]
    cut = max(prefix.rfind('<p'), prefix.rfind('<div'))
    if cut >= 0:
        prefix = prefix[cut:]
    for raw in reversed(_STRONG_RE.findall(prefix)):
        text = _clean_text(raw)
        low = text.lower()
        if not text or 'single file rar' in low or 'backup' in low:
            continue
        if (re.search(r'(?:19|20)\d{2}|1080[pi]|720[pi]|2160p|480p|'
                      r's\d+e\d+', text, re.I) or '.' in text):
            return text
    return ''


def find_backups(release_html):
    """Backup RAR anchors on a release page, best quality first.

    Handles both shapes seen on the site:
      * current posts: the backup anchor points at nfo.protected.to/f-...
      * older posts: the backup anchor points straight at protected.to/f-...
    """
    clean_html = re.sub(r'<script\b[^>]*>.*?</script>', ' ',
                        release_html or '', flags=re.S | re.I)
    clean_html = re.sub(r'<!--.*?-->', ' ', clean_html, flags=re.S)
    entries = []
    seen = set()
    order = 0
    for match in _ANCHOR_RE.finditer(clean_html):
        href = match.group(1).replace('&amp;', '&').strip()
        text = _clean_text(match.group(2))
        if 'backup' not in text.lower():
            continue
        low = href.lower()
        host = (urlparse(low).netloc or '').split(':')[0]
        if host.startswith('www.'):
            host = host[4:]
        is_protected = host in ('protected.to', 'nfo.protected.to')
        is_archive_host = _host_matches(host, ARCHIVE_HOSTS) and '.rar' in low
        if not (is_protected or is_archive_host):
            continue
        if href in seen:
            continue
        seen.add(href)
        variant = _variant_before(clean_html, match.start())
        entries.append({
            'url': href,
            'variant': variant,
            'quality': _quality_rank(variant),
            'order': order,
        })
        order += 1
    entries.sort(key=lambda e: (e['quality'], e['order']))
    return entries


def _is_gate_url(url):
    try:
        h = (urlparse(url).netloc or '').lower().split(':')[0]
        if h.startswith('www.'):
            h = h[4:]
        return (h == 'protected.to'
                or (h.endswith('.protected.to')
                    and not h.startswith(('nfo.', 'img.'))))
    except Exception:
        return False


def _is_nfo_url(url):
    try:
        h = (urlparse(url).netloc or '').lower().split(':')[0]
        if h.startswith('www.'):
            h = h[4:]
        return h == 'nfo.protected.to'
    except Exception:
        return False


def _is_archive_url(url):
    try:
        p = urlparse(url or '')
        path = (p.path or '').lower()
        return '.rar' in path
    except Exception:
        return False


def _archive_links_in(page):
    """Direct archive links and protected.to gates on a backup NFO page."""
    text = (page or '').replace('\\/', '/').replace('&amp;', '&')
    gates, direct = [], []
    for u in _GATE_LINK_RE.findall(text):
        if u not in gates:
            gates.append(u)
    for raw in _DIRECT_URL_RE.findall(text):
        u = raw.replace('&amp;', '&').rstrip('.,);')
        if '.protected.to' in u.lower():
            continue
        host = (urlparse(u).netloc or '').lower().split(':')[0]
        if host.startswith('www.'):
            host = host[4:]
        if _host_matches(host, ARCHIVE_HOSTS) and _is_archive_url(u):
            if u not in direct:
                direct.append(u)
    return gates, direct


def backup_candidates(entry_url, timeout=20):
    """Return (gate_links, direct_archive_links) for a backup entry."""
    if _is_gate_url(entry_url):
        return [entry_url], []
    if _is_nfo_url(entry_url):
        try:
            r = requests.get(entry_url, headers={'User-Agent': UA},
                             timeout=timeout)
            if getattr(r, 'status_code', 0) != 200:
                raise BackupError('backup page HTTP %s' % getattr(r, 'status_code', '?'))
            body = re.sub(r'<script.*?</script>', '', r.text or '',
                          flags=re.S | re.I)
            return _archive_links_in(body)
        except BackupError:
            raise
        except Exception as e:
            raise BackupError('backup page fetch failed: %s' % e)
    if _is_archive_url(entry_url):
        return [], [entry_url]
    raise BackupError('not a backup RAR link')


def resolve_backup(entry_url, unwrap_fn, timeout=20):
    """Resolve a backup anchor to the hoster archive URL.

    The NFO page (or a direct gate link) yields a protected.to/f-... gate.
    unwrap_fn is default.py's unwrap_gate (uses the optional gate resolver).
    Returns (archive_url, error).
    """
    try:
        gates, direct = backup_candidates(entry_url, timeout=timeout)
    except BackupError as e:
        return None, str(e)
    last_err = ''
    for gate in gates:
        try:
            solved, err = unwrap_fn(gate)
        except Exception as e:
            solved, err = None, str(e)
        if solved and _gate_ok_archive(solved):
            return solved, ''
        last_err = err or 'backup gate returned no archive link'
    if direct:
        return direct[0], ''
    return None, last_err or 'no backup archive link'


def _gate_ok_archive(url):
    try:
        u = str(url or '').strip()
        if not u.lower().startswith(('http://', 'https://')):
            return False
        p = urlparse(u)
        host = (p.netloc or '').lower().split(':')[0]
        if host.startswith('www.'):
            host = host[4:]
        if host.endswith('protected.to') or 'rlsbb.' in host:
            return False
        if host.startswith('guard.'):
            return False
        if _is_archive_url(u):
            return True
        # A hoster page whose name does not show .rar can still be the archive
        # (redirects and short links do this); only known hosters are accepted.
        return _host_matches(host, ARCHIVE_HOSTS)
    except Exception:
        return False


def unrestrict_archive(archive_url, token=None, timeout=30):
    """Real-Debrid unrestrict the hoster archive URL; returns the direct URL."""
    if token is None:
        token = sitesubs._rd_token()
    if not token:
        raise BackupAuthError('Real-Debrid is not authorised')
    status, dl = sitesubs._unrestrict(archive_url, token, timeout=timeout)
    if status == 401:
        new = sitesubs._rd_refresh()
        if not new:
            raise BackupAuthError('Real-Debrid authorisation failed (HTTP 401)')
        token = new
        status, dl = sitesubs._unrestrict(archive_url, token,
                                           timeout=timeout)
    if not dl:
        if status == 401:
            raise BackupAuthError('Real-Debrid authorisation failed (HTTP 401)')
        raise BackupError('Real-Debrid could not open the backup RAR '
                          '(HTTP %s)' % status)
    return dl


def _safe_video_name(name):
    base = os.path.basename(str(name or '').replace('\\', '/'))
    base = re.sub(r'[^A-Za-z0-9_.\-\[\]]+', '_', base).strip('._')
    if not base:
        base = 'backup-video.mkv'
    ext = os.path.splitext(base)[1].lower()
    if ext not in VIDEO_EXTS:
        base += '.mkv'
    return base


class RarHeaderIncomplete(Exception):
    pass


def parse_stored_video_rar(prefix):
    """Parse a RAR4 header for one stored, unencrypted video file.

    Returns {'offset', 'size', 'packed', 'name', 'path', 'ext'} or raises
    RarHeaderIncomplete when more header bytes are needed, or BackupError when
    the archive cannot be played progressively.
    """
    b = prefix or b''
    if len(b) < 7:
        raise RarHeaderIncomplete(7)
    if b.startswith(RAR5_SIG):
        raise BackupError('RAR5 backup archive cannot be played progressively')
    if not b.startswith(RAR4_SIG):
        raise BackupError('backup file is not a RAR archive')
    pos = 7
    while True:
        if len(b) < pos + 7:
            raise RarHeaderIncomplete(pos + 7)
        _crc, typ, flags, size = struct.unpack_from('<HBHH', b, pos)
        if size < 7:
            raise BackupError('bad RAR header size')
        if len(b) < pos + size:
            raise RarHeaderIncomplete(pos + size)
        if typ == 0x73:                      # main archive header
            pos += size
            continue
        if typ != 0x74:                      # first data block is not a file
            raise BackupError('RAR does not start with a single file')
        if size < 32:
            raise BackupError('bad RAR file header')
        (pack, unp, _host_os, _file_crc, _ftime, _unp_ver, method,
         name_size, attr) = struct.unpack_from('<IIBIIBBHI', b, pos + 7)
        p = pos + 32
        if flags & 0x0100:                   # LHD_LARGE: 64-bit sizes
            if p + 8 > pos + size:
                raise BackupError('bad RAR large file header')
            high_pack, high_unp = struct.unpack_from('<II', b, p)
            p += 8
            pack |= high_pack << 32
            unp |= high_unp << 32
        end = p + name_size
        if end > pos + size:
            raise BackupError('bad RAR file name size')
        raw_name = b[p:end]
        try:
            name = raw_name.decode('utf-8')
        except Exception:
            name = raw_name.decode('latin-1', 'replace')
        if flags & 0x0004:
            raise BackupError('backup RAR is password protected')
        if flags & 0x0003:
            raise BackupError('backup RAR is split into volumes')
        if flags & 0x0010:
            raise BackupError('backup RAR is solid')
        if attr & 0x10 or name.replace('\\', '/').endswith('/'):
            # a directory entry before the file is not a video
            pos += size
            continue
        if method != 0x30:
            raise BackupError('backup RAR is compressed, not stored')
        if pack != unp or unp <= 0:
            raise BackupError('backup RAR file is not a stored single file')
        base = os.path.basename(name.replace('\\', '/'))
        ext = os.path.splitext(base)[1].lower()
        if ext not in VIDEO_EXTS:
            raise BackupError('backup RAR does not hold a video file')
        return {
            'offset': pos + size,
            'size': unp,
            'packed': pack,
            'name': base,
            'path': name,
            'ext': ext,
        }


def _parse_range(header, total):
    """Parse one HTTP Range header. None means the full file; bad raises."""
    if not header:
        return None
    m = re.match(r'^\s*bytes=(\d*)-(\d*)\s*$', str(header), re.I)
    if not m:
        raise ValueError('unsupported range')
    first, last = m.groups()
    if not first and not last:
        raise ValueError('empty range')
    if total <= 0:
        raise ValueError('unknown size')
    if not first:
        n = int(last)
        if n <= 0:
            raise ValueError('bad suffix range')
        start = max(0, total - n)
        end = total - 1
    else:
        start = int(first)
        end = int(last) if last else total - 1
        if start >= total or end < start:
            raise ValueError('range out of bounds')
        end = min(end, total - 1)
    return start, end


class _BackupHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _BackupHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_HEAD(self):
        self._serve(True)

    def do_GET(self):
        self._serve(False)

    def _serve(self, head):
        bp = getattr(self.server, 'backup', None)
        if bp is None or bp.payload_size <= 0:
            self.send_error(503, 'backup not ready')
            return
        total = bp.payload_size
        try:
            rng = _parse_range(self.headers.get('Range'), total)
        except ValueError:
            self.send_response(416)
            self.send_header('Content-Range', 'bytes */%d' % total)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if rng is None:
            start, end, status = 0, total - 1, 200
        else:
            start, end = rng
            status = 206
        # A small bounded range (the MKV cue tail a player asks for when it
        # opens the file, or a seek) is fetched from the hoster at once if it
        # has not arrived sequentially yet.  The initial bytes=0- stream is not
        # done that way: it waits for the background download instead.
        if not (start == 0 and end == total - 1) and (
                end - start + 1) <= ON_DEMAND_MAX:
            if not bp.range_available(start, end):
                bp.fetch_range(start, end)
        self.send_response(status)
        self.send_header('Content-Type', bp.content_type or 'application/octet-stream')
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(end - start + 1))
        if status == 206:
            self.send_header('Content-Range',
                             'bytes %d-%d/%d' % (start, end, total))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        if head:
            return
        pos = start
        while pos <= end:
            if bp.stop_event.is_set():
                return
            n = bp.available_from(pos, min(HTTP_CHUNK, end - pos + 1))
            if n <= 0:
                with bp.cond:
                    if (bp.stop_event.is_set() or bp.cancel_event.is_set()
                            or (bp.finished and not bp.range_available_locked(
                                pos, pos))):
                        return
                    bp.cond.wait(0.2)
                continue
            data = bp.read_bytes(pos, n)
            if not data:
                return
            try:
                self.wfile.write(data)
                self.wfile.flush()
            except Exception:
                return
            pos += len(data)


class BackupPlayback:
    """Download a stored RAR and serve its video while it is still arriving.

    Usage:
        bp = BackupPlayback(direct_url, cache_dir)
        bp.start()
        url, err = bp.wait_ready(progress_cb=..., cancel_cb=...)
        ...
        bp.stop()
    """

    def __init__(self, direct_url, cache_dir,
                 start_fraction=BACKUP_START_PERCENT / 100.0,
                 requests_mod=None, timeout=(15, 60)):
        self.direct_url = direct_url
        self.cache_dir = cache_dir
        self.start_fraction = max(0.0, min(1.0, float(start_fraction)))
        self.requests = requests_mod or requests
        self.timeout = timeout
        self.cond = threading.Condition()
        self.file_lock = threading.Lock()
        self.range_lock = threading.Lock()
        self.cancel_event = threading.Event()
        self.stop_event = threading.Event()
        self.thread = None
        self.server = None
        self.server_thread = None
        self.server_url = ''
        self.content_type = 'application/octet-stream'
        self.info = None
        self.path = ''
        self.error = ''
        self.finished = False
        self.archive_total = 0
        self.archive_received = 0
        self.payload_size = 0
        self.payload_written = 0
        self._extras = []
        self._fh = None
        self._resp = None

    def start(self):
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            cleanup_cache(self.cache_dir, 3600)
        except Exception:
            pass
        self.thread = threading.Thread(target=self._download,
                                       name='rbb-backup-download')
        self.thread.daemon = True
        self.thread.start()
        return self

    def _download(self):
        resp = None
        try:
            resp = self.requests.get(
                self.direct_url, headers={'User-Agent': UA}, stream=True,
                timeout=self.timeout)
            self._resp = resp
            if getattr(resp, 'status_code', 0) != 200:
                raise BackupError('backup download HTTP %s'
                                  % getattr(resp, 'status_code', '?'))
            total = 0
            headers = getattr(resp, 'headers', {}) or {}
            try:
                total = int(headers.get('Content-Length')
                            or headers.get('content-length') or 0)
            except (TypeError, ValueError):
                total = 0
            with self.cond:
                self.archive_total = total
                self.cond.notify_all()
            header_buf = b''
            info = None
            for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                if self.cancel_event.is_set():
                    break
                if not chunk:
                    continue
                self.archive_received += len(chunk)
                if info is None:
                    header_buf += chunk
                    if len(header_buf) > 1024 * 1024:
                        raise BackupError('backup RAR header is too large')
                    try:
                        info = parse_stored_video_rar(header_buf)
                    except RarHeaderIncomplete:
                        with self.cond:
                            self.cond.notify_all()
                        continue
                    self._open_output(info)
                    self._write_payload(header_buf[info['offset']:])
                else:
                    self._write_payload(chunk)
                with self.cond:
                    self.cond.notify_all()
                if info is not None and self.payload_written >= info['size']:
                    break
            if info is None:
                raise BackupError('backup RAR header was not understood')
            if self.payload_written < info['size']:
                if not self.cancel_event.is_set():
                    raise BackupError(
                        'backup download ended early (%d of %d bytes)'
                        % (self.payload_written, info['size']))
            else:
                with self.cond:
                    self.finished = True
                    self.cond.notify_all()
        except Exception as e:
            if not self.cancel_event.is_set():
                with self.cond:
                    self.error = str(e)
                    self.cond.notify_all()
                _dbg('backup download failed: %s' % e)
        finally:
            try:
                if resp is not None:
                    resp.close()
            except Exception:
                pass
            with self.cond:
                self.finished = True
                self.cond.notify_all()

    def _open_output(self, info):
        os.makedirs(self.cache_dir, exist_ok=True)
        path = os.path.join(self.cache_dir, _safe_video_name(info['name']))
        fh = open(path, 'wb+')
        if self.cancel_event.is_set():
            try:
                fh.close()
            except Exception:
                pass
            try:
                os.remove(path)
            except OSError:
                pass
            raise BackupError('cancelled')
        fh.truncate(info['size'])
        with self.cond:
            self.info = info
            self.path = path
            self.payload_size = info['size']
            self._fh = fh
            self.cond.notify_all()

    def _write_at(self, offset, data):
        if not data:
            return
        with self.file_lock:
            fh = self._fh
            if fh is None:
                return
            fh.seek(offset)
            fh.write(data)
            fh.flush()

    def _write_payload(self, data):
        info = self.info
        if not info or not data:
            return
        written = self.payload_written
        remaining = info['size'] - written
        if remaining <= 0:
            return
        chunk = data[:remaining]
        self._write_at(written, chunk)
        with self.cond:
            self.payload_written += len(chunk)
            self.cond.notify_all()

    def _progress_locked(self):
        if self.archive_total > 0:
            frac = float(self.archive_received) / self.archive_total
        elif self.payload_size > 0:
            frac = float(self.payload_written) / self.payload_size
        else:
            frac = 0.0
        pct = max(0, min(100, int(frac * 100.0 + 0.5)))
        return pct, self.archive_received, self.archive_total

    def wait_ready(self, progress_cb=None, cancel_cb=None, poll=0.15):
        """Wait until ~25% of the video payload is downloaded; return URL.

        Returns (local_http_url, '') on success, or (None, error).  The error
        'cancelled' means the caller cancelled.
        """
        last_pct = -1
        while True:
            if self.stop_event.is_set() or self.cancel_event.is_set():
                return None, 'cancelled'
            if cancel_cb and cancel_cb():
                self.cancel()
                return None, 'cancelled'
            with self.cond:
                if self.error:
                    return None, self.error
                pct, downloaded, total = self._progress_locked()
                info = self.info
                need = 0
                if info and info['size'] > 0:
                    need = max(1, int(info['size'] * self.start_fraction))
                ready = bool(info and self.payload_written >= need)
                if not ready and self.finished:
                    if self.cancel_event.is_set():
                        return None, 'cancelled'
                    return None, ('backup download ended before %d%% was ready'
                                  % int(self.start_fraction * 100))
            if ready:
                if progress_cb:
                    try:
                        progress_cb(pct, downloaded, total)
                    except Exception:
                        pass
                if not self.server_url:
                    try:
                        self._start_server()
                    except Exception as e:
                        return None, 'local backup server failed: %s' % e
                return self.server_url, ''
            if progress_cb and pct != last_pct:
                last_pct = pct
                try:
                    progress_cb(pct, downloaded, total)
                except Exception:
                    pass
            with self.cond:
                if not self.finished and not self.cancel_event.is_set():
                    self.cond.wait(poll)

    def _start_server(self):
        ext = (self.info or {}).get('ext', '')
        self.content_type = {
            '.mkv': 'video/x-matroska',
            '.mp4': 'video/mp4',
            '.m4v': 'video/mp4',
            '.avi': 'video/x-msvideo',
            '.webm': 'video/webm',
            '.ts': 'video/mp2t',
        }.get(ext, 'application/octet-stream')
        srv = _BackupHTTPServer(('127.0.0.1', 0), _BackupHandler)
        srv.backup = self
        self.server = srv
        port = srv.server_address[1]
        self.server_url = 'http://127.0.0.1:%d/%s' % (
            port, quote(self.info['name']))
        self.server_thread = threading.Thread(
            target=srv.serve_forever, kwargs={'poll_interval': 0.1},
            name='rbb-backup-http')
        self.server_thread.daemon = True
        self.server_thread.start()

    def range_available_locked(self, start, end):
        if start < 0:
            return False
        if end < self.payload_written:
            return True
        for a, b in self._extras:
            if a <= start and end < b:
                return True
        return False

    def range_available(self, start, end):
        with self.cond:
            return self.range_available_locked(start, end)

    def available_from(self, pos, max_len):
        if max_len <= 0:
            return 0
        with self.cond:
            if pos < self.payload_written:
                return min(max_len, self.payload_written - pos)
            for a, b in self._extras:
                if a <= pos < b:
                    return min(max_len, b - pos)
            return 0

    def read_bytes(self, pos, n):
        with self.file_lock:
            fh = self._fh
            if fh is None:
                return b''
            try:
                fh.seek(pos)
                return fh.read(n)
            except Exception:
                return b''

    def fetch_range(self, start, end):
        """Fetch a small missing payload range from the hoster with HTTP Range."""
        info = self.info
        length = end - start + 1
        if not info or length <= 0 or length > ON_DEMAND_MAX:
            return False
        if self.range_available(start, end):
            return True
        with self.range_lock:
            if self.range_available(start, end):
                return True
            up_start = info['offset'] + start
            up_end = info['offset'] + end
            r = None
            try:
                r = self.requests.get(
                    self.direct_url,
                    headers={'User-Agent': UA,
                             'Range': 'bytes=%d-%d' % (up_start, up_end)},
                    stream=True, timeout=self.timeout)
                if getattr(r, 'status_code', 0) != 206:
                    return False
                got = 0
                for chunk in r.iter_content(chunk_size=HTTP_CHUNK):
                    if self.cancel_event.is_set() or self.stop_event.is_set():
                        return False
                    if not chunk:
                        continue
                    if got + len(chunk) > length:
                        chunk = chunk[:length - got]
                    self._write_at(start + got, chunk)
                    got += len(chunk)
                    if got >= length:
                        break
                if got != length:
                    return False
                with self.cond:
                    self._extras.append((start, end + 1))
                    self.cond.notify_all()
                return True
            except Exception as e:
                _dbg('backup range fetch failed: %s' % e)
                return False
            finally:
                try:
                    if r is not None:
                        r.close()
                except Exception:
                    pass

    def cancel(self):
        self.cancel_event.set()
        self.stop_event.set()
        with self.cond:
            self.cond.notify_all()
        try:
            if self._resp is not None:
                self._resp.close()
        except Exception:
            pass

    def stop(self):
        self.cancel_event.set()
        self.stop_event.set()
        with self.cond:
            self.cond.notify_all()
        try:
            if self._resp is not None:
                self._resp.close()
        except Exception:
            pass
        srv, self.server = self.server, None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        for t in (self.server_thread, self.thread):
            if t is not None and t.is_alive():
                try:
                    t.join(1.0)
                except Exception:
                    pass
        with self.file_lock:
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None
        if self.path:
            try:
                os.remove(self.path)
            except OSError:
                pass


def cleanup_cache(cache_dir, max_age_s=BACKUP_CACHE_MAX_AGE):
    """Delete stale backup playback files left behind by a killed process."""
    removed = 0
    try:
        now = time.time()
        for name in os.listdir(cache_dir):
            p = os.path.join(cache_dir, name)
            try:
                if os.path.isfile(p) and now - os.path.getmtime(p) > max_age_s:
                    os.remove(p)
                    removed += 1
            except OSError:
                continue
        if removed:
            _dbg('backup cache cleanup: removed %d stale file(s)' % removed)
    except Exception:
        pass
    return removed
