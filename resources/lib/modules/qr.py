# -*- coding: utf-8 -*-
"""A small QR encoder: byte mode, versions 1-10, error correction L or M.

The add-on has to draw a code a phone can scan, on a TV where nothing can be
installed: Kodi ships no QR library, the box has no Pillow, and `pyqrcode` is
only there when some other add-on happens to vendor it. So this file is the
whole of what a byte-mode QR code needs - Reed-Solomon over GF(256), the module
layout, the eight masks and a minimal PNG writer - with nothing imported but
`struct` and `zlib`.

The output was compared module-for-module against libqrencode 4.1.1 while it
was written (all eight masks, several strings); test_fork_identity.py pins the
result so a layout regression cannot ship silently.
"""

import struct
import zlib

# Format-information bits for the two levels this encoder offers.
_ECC_BITS = {'L': 1, 'M': 0}

# {level: {version: (EC codewords per block, [(blocks, data codewords), ...])}}
# From the QR specification's error-correction table, versions 1-10.
_TABLES = {
    'L': {
        1: (7, [(1, 19)]),
        2: (10, [(1, 34)]),
        3: (15, [(1, 55)]),
        4: (20, [(1, 80)]),
        5: (26, [(1, 108)]),
        6: (18, [(2, 68)]),
        7: (20, [(2, 78)]),
        8: (24, [(2, 97)]),
        9: (30, [(2, 116)]),
        10: (18, [(2, 68), (2, 69)]),
    },
    'M': {
        1: (10, [(1, 16)]),
        2: (16, [(1, 28)]),
        3: (26, [(1, 44)]),
        4: (18, [(2, 32)]),
        5: (24, [(2, 43)]),
        6: (16, [(4, 27)]),
        7: (18, [(4, 31)]),
        8: (22, [(2, 38), (2, 39)]),
        9: (22, [(3, 36), (2, 37)]),
        10: (26, [(4, 43), (1, 44)]),
    },
}

# Alignment-pattern centre coordinates, versions 1-10.
_ALIGN = {
    1: (), 2: (6, 18), 3: (6, 22), 4: (6, 26), 5: (6, 30), 6: (6, 34),
    7: (6, 22, 38), 8: (6, 24, 42), 9: (6, 26, 46), 10: (6, 28, 50),
}

# GF(256) with the QR polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D).
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]

_GENERATORS = {}


def _mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _generator(degree):
    """The Reed-Solomon generator polynomial for `degree` EC codewords."""
    if degree in _GENERATORS:
        return _GENERATORS[degree]
    poly = [1]
    for i in range(degree):
        product = [0] * (len(poly) + 1)
        for j, coefficient in enumerate(poly):
            product[j] ^= coefficient
            product[j + 1] ^= _mul(coefficient, _EXP[i])
        poly = product
    _GENERATORS[degree] = poly
    return poly


def _rs(data, degree):
    """The `degree` Reed-Solomon codewords for one block of data codewords."""
    gen = _generator(degree)
    remainder = list(data) + [0] * degree
    for i in range(len(data)):
        coefficient = remainder[i]
        if coefficient:
            for j in range(1, len(gen)):
                remainder[i + j] ^= _mul(gen[j], coefficient)
    return remainder[len(data):]


def _count_bits(version):
    return 8 if version < 10 else 16


def _data_capacity(version, level):
    _, groups = _TABLES[level][version]
    return sum(count * length for count, length in groups)


def _append(bits, value, length):
    for i in range(length - 1, -1, -1):
        bits.append((value >> i) & 1)


def _codewords(data, version, level):
    """Mode, length, payload, terminator and padding, as data codewords."""
    bits = []
    _append(bits, 0b0100, 4)                # byte mode
    _append(bits, len(data), _count_bits(version))
    for byte in data:
        _append(bits, byte, 8)
    capacity = _data_capacity(version, level) * 8
    _append(bits, 0, min(4, capacity - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    out = []
    for i in range(0, len(bits), 8):
        value = 0
        for bit in bits[i:i + 8]:
            value = (value << 1) | bit
        out.append(value)
    padding = (0xEC, 0x11)
    i = 0
    while len(out) < capacity // 8:
        out.append(padding[i % 2])
        i += 1
    return out


def _interleave(codewords, version, level):
    """Split into blocks, add each block's EC codewords, then interleave."""
    ec_per_block, groups = _TABLES[level][version]
    blocks = []
    position = 0
    for count, length in groups:
        for _ in range(count):
            block = codewords[position:position + length]
            position += length
            blocks.append((block, _rs(block, ec_per_block)))
    out = []
    for i in range(max(len(block) for block, _ in blocks)):
        for block, _ in blocks:
            if i < len(block):
                out.append(block[i])
    for i in range(ec_per_block):
        for _, ecc in blocks:
            out.append(ecc[i])
    return out


def _mask(mask, row, col):
    if mask == 0:
        return (row + col) % 2 == 0
    if mask == 1:
        return row % 2 == 0
    if mask == 2:
        return col % 3 == 0
    if mask == 3:
        return (row + col) % 3 == 0
    if mask == 4:
        return (row // 2 + col // 3) % 2 == 0
    if mask == 5:
        return (row * col) % 2 + (row * col) % 3 == 0
    if mask == 6:
        return ((row * col) % 2 + (row * col) % 3) % 2 == 0
    return ((row + col) % 2 + (row * col) % 3) % 2 == 0


def _format_bits(level, mask):
    data = (_ECC_BITS[level] << 3) | mask
    remainder = data
    for _ in range(10):
        remainder = (remainder << 1) ^ ((remainder >> 9) * 0x537)
    return ((data << 10) | remainder) ^ 0x5412


def _version_bits(version):
    remainder = version
    for _ in range(12):
        remainder = (remainder << 1) ^ ((remainder >> 11) * 0x1F25)
    return (version << 12) | remainder


def _render(version, level, codewords, mask):
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def put(row, col, dark):
        modules[row][col] = bool(dark)
        reserved[row][col] = True

    # Finder patterns, their separators, and the timing patterns.
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for row in range(-1, 8):
            for col in range(-1, 8):
                r, c = top + row, left + col
                if not (0 <= r < size and 0 <= c < size):
                    continue
                inside = 0 <= row <= 6 and 0 <= col <= 6
                dark = inside and (row in (0, 6) or col in (0, 6)
                                   or (2 <= row <= 4 and 2 <= col <= 4))
                put(r, c, dark)
    for i in range(8, size - 8):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)

    # Alignment patterns, minus the three that would sit on a finder.
    centres = _ALIGN[version]
    for row in centres:
        for col in centres:
            if (row, col) in ((6, 6), (6, size - 7), (size - 7, 6)):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    put(row + dr, col + dc,
                        max(abs(dr), abs(dc)) != 1)

    # Reserve the format areas (values are written after masking) and the
    # always-dark module above them.
    for i in range(9):
        reserved[8][i] = True
        reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
    for i in range(7):
        reserved[size - 7 + i][8] = True
    put(size - 8, 8, True)

    if version >= 7:
        bits = _version_bits(version)
        for i in range(18):
            bit = (bits >> i) & 1
            put(size - 11 + i % 3, i // 3, bit)
            put(i // 3, size - 11 + i % 3, bit)

    # Data, two modules at a time, right to left, alternating up and down.
    i = 0
    for right in range(size - 1, 0, -2):
        if right <= 6:
            right -= 1  # the timing column is not part of the data area
        for vert in range(size):
            for j in range(2):
                col = right - j
                upward = (right + 1) & 2 == 0
                row = size - 1 - vert if upward else vert
                if reserved[row][col] or i >= len(codewords) * 8:
                    continue
                modules[row][col] = bool(
                    (codewords[i >> 3] >> (7 - (i & 7))) & 1)
                i += 1

    # Mask everything that is not a function module.
    for row in range(size):
        for col in range(size):
            if not reserved[row][col] and _mask(mask, row, col):
                modules[row][col] = not modules[row][col]

    # Format information, both copies.
    bits = _format_bits(level, mask)
    for i in range(6):
        put(i, 8, (bits >> i) & 1)
    put(7, 8, (bits >> 6) & 1)
    put(8, 8, (bits >> 7) & 1)
    put(8, 7, (bits >> 8) & 1)
    for i in range(9, 15):
        put(8, 14 - i, (bits >> i) & 1)
    for i in range(8):
        put(8, size - 1 - i, (bits >> i) & 1)
    for i in range(8, 15):
        put(size - 15 + i, 8, (bits >> i) & 1)
    modules[size - 8][8] = True
    return modules


def _penalty(modules):
    size = len(modules)
    score = 0

    # Runs of one colour: 3 for a run of five, 1 for each module beyond that.
    for lines in (modules, zip(*modules)):
        for line in lines:
            line = list(line)
            run, colour = 1, line[0]
            for value in line[1:]:
                if value == colour:
                    run += 1
                else:
                    if run >= 5:
                        score += 3 + run - 5
                    colour, run = value, 1
            if run >= 5:
                score += 3 + run - 5

    # 2x2 blocks of one colour.
    for row in range(size - 1):
        for col in range(size - 1):
            value = modules[row][col]
            if value == modules[row][col + 1] == modules[row + 1][col] \
                    == modules[row + 1][col + 1]:
                score += 3

    # Finder-like 1:1:3:1:1 patterns with four light modules beside them.
    for lines in (modules, zip(*modules)):
        for line in lines:
            line = [1 if value else 0 for value in line]
            for i in range(len(line) - 10):
                window = line[i:i + 11]
                if window == [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1] \
                        or window == [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]:
                    score += 40

    # Departure from an even balance of dark and light.
    total = size * size
    dark = sum(1 for row in modules for value in row if value)
    step = abs(dark * 20 - total * 10) // total
    return score + step * 10


def encode(text, level='M'):
    """The QR module matrix for `text`: a list of rows, 1 = dark."""
    data = text.encode('utf-8')
    chosen = None
    for version in sorted(_TABLES[level]):
        if 4 + _count_bits(version) + 8 * len(data) <= \
                _data_capacity(version, level) * 8:
            chosen = version
            break
    if chosen is None:
        raise ValueError('%r does not fit in a version 10 QR code' % text)

    codewords = _codewords(data, chosen, level)
    best = None
    for mask in range(8):
        modules = _render(chosen, level,
                          _interleave(codewords, chosen, level), mask)
        score = _penalty(modules)
        if best is None or score < best[0]:
            best = (score, modules)
    return best[1]


def png(text, scale=8, border=4, level='M'):
    """A PNG of `text` as a QR code, scaled up so a phone can scan it."""
    modules = encode(text, level=level)
    size = len(modules)
    width = (size + border * 2) * scale
    margin = b'\xff' * (border * scale)
    rows = [b'\x00' + b'\xff' * width] * (border * scale)
    for line in modules:
        pixels = bytearray(margin)
        for dark in line:
            pixels += b'\x00' * scale if dark else b'\xff' * scale
        pixels += margin
        rows.extend([b'\x00' + bytes(pixels)] * scale)
    rows.extend([b'\x00' + b'\xff' * width] * (border * scale))

    def chunk(tag, payload):
        return (struct.pack('>I', len(payload)) + tag + payload +
                struct.pack('>I', zlib.crc32(tag + payload) & 0xffffffff))

    header = struct.pack('>IIBBBBB', width, width, 8, 0, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) +
            chunk(b'IDAT', zlib.compress(b''.join(rows), 9)) +
            chunk(b'IEND', b''))


def png_size(text, scale=8, border=4):
    """The pixel size of what png() returns, without building the image."""
    return (17 + 4 * _version_for(text) + border * 2) * scale


def _version_for(text):
    data = text.encode('utf-8')
    for version in sorted(_TABLES['M']):
        if 4 + _count_bits(version) + 8 * len(data) <= \
                _data_capacity(version, 'M') * 8:
            return version
    raise ValueError('%r does not fit in a version 10 QR code' % text)
