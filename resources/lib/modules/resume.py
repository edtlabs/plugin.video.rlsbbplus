# -*- coding: utf-8 -*-
# Persistent continue point used by AutoPlay's backup RAR playback.
#
# Uses the same `continue_point.json` schema as the background service, so a
# point written by either side can be offered after a crash/restart.  Backup
# playback asks after any premature stop (even when the total length is not
# known yet); the service keeps its own longer thresholds for normal sources.

import json
import os
import re
import time

FILENAME = 'continue_point.json'
SAVE_EVERY = 20
MIN_ELAPSED = 1
MIN_REMAINING = 0
MIN_AGE = 0
MAX_AGE = 7 * 24 * 3600
PROMPT_TIMEOUT = 30

_GENERIC = set(
    '1080p 2160p 720p 480p 540p 576p 4k uhd web webrip webdl hdtv bluray '
    'bdrip brrip remux x264 x265 h264 h265 hevc aac ac3 ddp mkv mp4 avi html '
    'the and with show series movie season episode'
    .split())
_RESOLUTIONS = set('480 540 576 720 1080 2160 264 265'.split())
_EPISODE_RE = re.compile(r's\d+e\d+', re.I)


def point_path(profile_dir):
    return os.path.join(profile_dir or '', FILENAME)


def hhmmss(seconds):
    try:
        seconds = int(max(0, seconds))
    except Exception:
        return '?'
    return '%d:%02d:%02d' % (
        seconds // 3600, (seconds % 3600) // 60, seconds % 60)


def worth_saving(elapsed, total=0):
    """Any stopped position of at least one second is worth offering.

    Total length may be unknown (0) while a backup stream is still starting,
    and a stop in the last two minutes still lets the viewer continue.
    """
    try:
        elapsed = float(elapsed or 0)
    except (TypeError, ValueError):
        return False
    return elapsed >= MIN_ELAPSED


def usable(point, now=None):
    if not isinstance(point, dict):
        return False
    try:
        elapsed = float(point.get('elapsed') or 0)
        total = float(point.get('total') or 0)
        ts = float(point.get('ts') or 0)
    except (TypeError, ValueError):
        return False
    if not worth_saving(elapsed, total):
        return False
    now = time.time() if now is None else float(now)
    age = now - ts
    return MIN_AGE <= age <= MAX_AGE


def load(profile_dir):
    try:
        with open(point_path(profile_dir), 'r') as fh:
            data = json.loads(fh.read())
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save(profile_dir, path, title, elapsed, total):
    if not worth_saving(elapsed, total):
        return False
    try:
        target = point_path(profile_dir)
        # A unique temp name keeps the plugin and service writers from
        # clobbering each other's temp file before the atomic rename.
        tmp = '%s.%d.tmp' % (target, os.getpid())
        data = {
            'path': path or '',
            'title': title or '',
            'elapsed': float(elapsed or 0),
            'total': float(total or 0),
            'ts': time.time(),
        }
        try:
            with open(tmp, 'w') as fh:
                fh.write(json.dumps(data))
            os.rename(tmp, target)
            return True
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            return False
    except Exception:
        return False


def clear(profile_dir):
    try:
        target = point_path(profile_dir)
        if os.path.isfile(target):
            os.remove(target)
    except Exception:
        pass


def _basename(text):
    try:
        s = str(text or '').split('?')[0].split('#')[0]
        s = s.replace('\\', '/').rstrip('/')
        return s.rsplit('/', 1)[-1]
    except Exception:
        return ''


def _episode(text):
    try:
        name = _basename(text).lower()
        m = _EPISODE_RE.search(name)
        return m.group(0) if m else ''
    except Exception:
        return ''


def _title_words(text):
    words = set()
    try:
        base = _basename(text)
        base = re.sub(r'\.(html?|mkv|mp4|avi)$', '', base, flags=re.I)
        for word in re.split(r'[^a-z0-9]+', base.lower()):
            if len(word) < 3 or word in _GENERIC:
                continue
            if re.match(r'^s\d{1,3}(e\d{1,3})?$', word):
                continue
            if word.isdigit():
                continue
            words.add(word)
    except Exception:
        pass
    return words


def _numbers(text):
    nums = set()
    try:
        base = _basename(text)
        base = re.sub(r'\.(html?|mkv|mp4|avi)$', '', base, flags=re.I)
        for token in re.split(r'[^0-9a-z]+', base.lower()):
            if not token.isdigit() or token in _RESOLUTIONS:
                continue
            if len(token) == 4 and token[:2] in ('19', '20'):
                nums.add(token)
            elif len(token) == 1 and token != '0':
                nums.add(token)
    except Exception:
        pass
    return nums


def matches(point, path='', title='', alt=''):
    """True when the saved point belongs to this release/video."""
    if not isinstance(point, dict):
        return False
    try:
        old_values = (point.get('path'), point.get('title'))
        new_values = (path, title, alt)
        for old in old_values:
            for new in new_values:
                if not old or not new:
                    continue
                ea, eb = _episode(old), _episode(new)
                if ea and eb and ea != eb:
                    continue
                na, nb = _numbers(old), _numbers(new)
                if na and nb and not (na & nb):
                    continue
                a, b = _title_words(old), _title_words(new)
                if not a or not b:
                    continue
                shared = len(a & b)
                if shared and shared >= max(1, int(min(len(a), len(b)) * 0.6)):
                    return True
    except Exception:
        pass
    return False
