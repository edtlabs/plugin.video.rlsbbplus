#!/usr/bin/env python3
"""Keep addon.xml, README.md and changelog.txt on the same version number.

Run it from anywhere:

    python3 check_version_sync.py [directory]

`directory` defaults to the one holding this script. The git hook passes a
temporary export of the index instead, so what gets verified is what would
actually be committed rather than whatever happens to sit in the working tree.

Exits 0 when everything agrees, 1 when it does not. addon.xml is the single
source of truth; the README and the changelog have to follow it.

This exists because the README sat at 2.2.2 for fourteen addon releases and
nobody noticed. The version used to be typed into the README by hand in three
places, each one a chance to forget.
"""
import os
import re
import sys
import xml.etree.ElementTree as ET


def resolve_root(argv):
    if len(argv) > 1:
        return os.path.abspath(argv[1])
    return os.path.dirname(os.path.abspath(__file__))


ROOT = resolve_root(sys.argv)

ADDON_XML = os.path.join(ROOT, 'addon.xml')
README = os.path.join(ROOT, 'README.md')
CHANGELOG = os.path.join(ROOT, 'changelog.txt')

# <addon id="plugin.video.rlsbbplus" version="2.2.16" ...>
ADDON_VERSION_RE = re.compile(r'<addon\b[^>]*\bversion="([^"]+)"')
# **2.2.16** — the headline under "## Current version" in the README
README_HEADLINE_RE = re.compile(r'^\*\*([\d.]+)\*\*', re.M)
# plugin.video.rlsbbplus-2.2.16.zip — a version typed into a filename
README_ZIP_RE = re.compile(r'plugin\.video\.rlsbbplus-([\d.]+)\.zip')
# + [B][COLOR lime]2.2.16[/B][/COLOR] [COLOR gold](03-10-2026)[/COLOR]
# (the same shape starts addon.xml <news>, after XML entity decoding)
VERSION_HEADER_RE = re.compile(r'^\s*\+\s*\[B\]\[COLOR \w+\]([\d.]+)\[/B\]', re.M)


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def version_from_addon_xml(text):
    match = ADDON_VERSION_RE.search(text)
    if not match:
        raise SystemExit('could not find a version= attribute in addon.xml')
    return match.group(1)


def check_xml(errors):
    """Every shipped XML file has to be well formed, addon.xml above all.

    Kodi will not load an add-on whose addon.xml has a stray `<` in it, and
    nothing else here would notice: the version is read with a regex, so a
    broken file passes every other check in this script. It happened: a
    changelog line quoting `<zero>` and `<FullscreenVideo>` was pasted into
    <news> unescaped. Cheap to check, so checked on every commit.
    """
    for root, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in ('.git', '__pycache__', 'tools')]
        for name in files:
            if not name.endswith('.xml'):
                continue
            path = os.path.join(root, name)
            try:
                ET.parse(path)
            except ET.ParseError as e:
                errors.append('%s is not well-formed XML (%s) - Kodi cannot '
                              'load it' % (os.path.relpath(path, ROOT), e))


def check_readme(version, errors):
    text = read(README)
    headline = README_HEADLINE_RE.search(text)
    if not headline:
        errors.append(
            'README.md has no "**x.y.z**" version headline under "## Current version"')
        return
    if headline.group(1) != version:
        errors.append(
            'README.md says %s but addon.xml says %s — fix the headline under '
            '"## Current version"' % (headline.group(1), version))

    # A version typed into a filename in the README will go stale the same way
    # the headline did. The packaging snippet derives it from addon.xml.
    stale = sorted({v for v in README_ZIP_RE.findall(text) if v != version})
    if stale:
        errors.append(
            'README.md hardcodes plugin.video.rlsbbplus-%s.zip — use the '
            'VERSION=$(...) snippet in the packaging step instead of a typed '
            'version number' % ', '.join(stale))


def check_news(version, errors):
    """The in-app News & Updates notes have to lead with the shipped version.

    Kodi shows addon.xml's <news> in the add-on's own window, so a bump that
    forgets the entry leaves users reading the previous release even though
    every other file agrees.
    """
    try:
        root = ET.parse(ADDON_XML).getroot()
    except ET.ParseError:
        return  # check_xml already reports the broken file
    news = root.find('.//news')
    text = (news.text or '') if news is not None else ''
    match = VERSION_HEADER_RE.search(text)
    if not match:
        errors.append('addon.xml <news> has no "+ [B][COLOR ...]x.y.z[/B]" entry')
        return
    if match.group(1) != version:
        errors.append(
            'addon.xml <news> newest entry is %s but addon.xml says %s — add the '
            '%s news entry' % (match.group(1), version, version))


def check_changelog(version, errors):
    lines = read(CHANGELOG).split('\n')

    # Split into (version, line number, bullets under it) sections so a header
    # with nothing under it can be told apart from a real second entry.
    sections = []
    for number, line in enumerate(lines, start=1):
        match = VERSION_HEADER_RE.match(line)
        if match:
            sections.append({'version': match.group(1), 'line': number, 'bullets': 0})
        elif sections and line.lstrip().startswith('-'):
            sections[-1]['bullets'] += 1

    if not sections:
        errors.append('changelog.txt has no "+ [B][COLOR lime]x.y.z[/B][/COLOR]" entries')
        return

    if sections[0]['version'] != version:
        errors.append(
            'changelog.txt newest entry is %s but addon.xml says %s — add the '
            '%s entry' % (sections[0]['version'], version, version))

    # A repeated version is only legitimate when both entries carry their own
    # bullets: upstream shipped 2.0.3.1 twice, with different notes each time.
    # A repeat with nothing under it is a stray duplicated header.
    for section in sections:
        if section['bullets'] == 0:
            errors.append(
                'changelog.txt line %d: the %s header has no entries under it — '
                'either a stray duplicated header or the bullets were never '
                'written' % (section['line'], section['version']))


def main():
    version = version_from_addon_xml(read(ADDON_XML))
    errors = []
    check_xml(errors)
    check_readme(version, errors)
    check_news(version, errors)
    check_changelog(version, errors)

    print('addon.xml version: %s' % version)
    for error in errors:
        print('FAIL  %s' % error)

    if errors:
        print('\n%d problem(s). addon.xml is the source of truth; bump it '
              'first, then bring the other files to it.' % len(errors))
        return 1
    print('\nOK: addon.xml (version + news), README.md and changelog.txt all say %s'
          % version)
    return 0


if __name__ == '__main__':
    sys.exit(main())