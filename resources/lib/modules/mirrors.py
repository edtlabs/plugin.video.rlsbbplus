# -*- coding: utf-8 -*-

'''Pick the rlsbb domain that answers, once, for everything the add-on fetches.

The site answers on several domains, but the settings only let the owner pick
one, and that pick used to be baked into every URL: a dead domain emptied the
categories, the listings and the release pages, not just the search. Instead of
a retry ladder at each call site, all site fetches go through get():

  * origin()  tells every caller which domain to build links with;
  * get()     asks the domain that last answered and walks the site's other
              domains only when that one stops answering;
  * the answer is remembered for the next run in the add-on profile (6 h), so
    a dead domain costs one failed request per session, not one per listing.

URLs that are not the site's (hoster probes, eztv, pastebin) are left alone.
'''

import json
import os
import time

import xbmc

from resources.lib.modules import client, control

MIRRORS = ('rlsbb.in', 'rlsbb.cc', 'rlsbb.to')
STATE_TTL = 6 * 60 * 60
STATE_FILE = 'site_domain.json'

# This run's answer. None until something is fetched or read from the note.
_live = None


def _log(msg):
    xbmc.log('RLSBB+ [mirror]: %s' % msg, xbmc.LOGINFO)


def _configured():
    return (control.setting('domain') or '').lower()


def candidates():
    """The configured domain first, then the site's other domains."""
    first = _configured()
    order = [first] if first else []
    order.extend(m for m in MIRRORS if m != first)
    return order


def _state_path():
    return os.path.join(control.dataPath, STATE_FILE)


def stored():
    """The domain noted as answering last time, while the note is fresh."""
    try:
        with open(_state_path(), 'r') as fh:
            note = json.load(fh)
        if time.time() - float(note.get('checked') or 0) > STATE_TTL:
            return None
        domain = str(note.get('domain') or '').lower()
        return domain if domain in candidates() else None
    except BaseException:
        return None


def remember(domain):
    """Use `domain` for the rest of this run and note it for the next one."""
    global _live
    _live = 'http://%s' % domain
    if stored() == domain:
        return
    try:
        with open(_state_path(), 'w') as fh:
            json.dump({'domain': domain, 'checked': time.time()}, fh)
    except BaseException:
        pass


def current():
    """The site domain to build URLs with: the one that answered last."""
    if _live:
        return _live.split('://', 1)[1]
    return stored() or _configured() or MIRRORS[0]


def origin():
    return 'http://%s' % current()


def site_host(host):
    """The site domain a URL host belongs to, or None when it is not ours.

    `post.rlsbb.in` and `search.rlsbb.cc` count; a hoster, eztv or pastebin
    host does not, and must never be rewritten onto an rlsbb domain.
    """
    host = (host or '').lower().split(':')[0]
    for known in set(MIRRORS) | set([_configured()]):
        if known and (host == known or host.endswith('.' + known)):
            return known
    return None


def _host_of(url):
    try:
        return url.split('://', 1)[1].split('/')[0]
    except BaseException:
        return ''


def rewrite(url, domain):
    """Point a site URL at `domain`, keeping scheme, `search.` and path.

    Any other subdomain is dropped: article pages are root-relative on every
    mirror, so `post.rlsbb.in/<slug>/` becomes `<domain>/<slug>/`.
    """
    if '://' not in url:
        return url
    scheme, rest = url.split('://', 1)
    host, _, path = rest.partition('/')
    prefix = 'search.' if host.lower().startswith('search.') else ''
    return '%s://%s%s/%s' % (scheme, prefix, domain, path)


def get(url, headers=None, attempts=1, timeout='30', accept=None):
    """client.request(url), asked from whichever site domain answers.

    The domain that last answered is tried first, then the site's others. Each
    one gets `attempts` tries with a short pause, for a slow host rather than a
    dead one. `accept(body)` rejects a body that is not an answer - a parking
    page where JSON was expected - so that domain counts as down.

    Returns the body, or None when no domain answered.
    """
    if not site_host(_host_of(url)):
        return client.request(url, headers=headers, timeout=timeout)

    order = candidates()
    here = current()
    if here in order:
        order.remove(here)
        order.insert(0, here)

    for candidate in order:
        target = rewrite(url, candidate)
        body = None
        for attempt in range(1, attempts + 1):
            body = client.request(target, headers=headers, timeout=timeout)
            if body:
                break
            if attempt < attempts:
                time.sleep(2 * attempt)
        if not body:
            _log('%s did not answer (%s)' % (candidate, target))
            continue
        if accept is not None and not accept(body):
            _log('%s answered something unusable (%s)' % (candidate, target))
            continue
        if candidate != order[0]:
            _log('%s did not answer, used %s' % (order[0], candidate))
        remember(candidate)
        return body
    _log('no site domain answered, tried %s' % ', '.join(order))
    return None
