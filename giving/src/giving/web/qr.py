# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small QR code encoder, drawn as inline SVG on our own page (no image library, no
script, no third-party address: the content policy stays ``default-src 'none'``).

Used once: the authenticator set-up page shows the ``otpauth://`` address as a QR code
beside the same address as text. The encoder follows ISO/IEC 18004 for what that needs:
byte mode, error correction level M, versions 1 to 40, the eight masks chosen by the
standard's penalty rules. It is written from the standard's tables and checked in the
tests against a reference encoder's output (``tests/web/test_qr.py``).

Nothing here is secret-aware: the caller passes the text and puts the SVG in the page,
which is never cached (``Cache-Control: no-store`` on every page but the stylesheet).
"""

from __future__ import annotations

from typing import Final

from giving.core.errors import InvalidInput

# Per version (index 1..40) for level M: error correction codewords per block, and the
# number of blocks. Index 0 is unused.
_ECC_PER_BLOCK_M: Final = (
    -1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26,
    26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28,
)  # fmt: skip
_BLOCKS_M: Final = (
    -1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16,
    17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49,
)  # fmt: skip
_FORMAT_M: Final = 0  # the two format bits of level M
_MAX_VERSION: Final = 40
_QUIET: Final = 4  # modules of light border around the symbol


def _raw_modules(version: int) -> int:
    """Data and error correction modules of a version (everything but function patterns)."""
    result = (16 * version + 128) * version + 64
    if version >= 2:
        align = version // 7 + 2
        result -= (25 * align - 10) * align - 55
        if version >= 7:
            result -= 36
    return result


def _data_codewords(version: int) -> int:
    return _raw_modules(version) // 8 - _ECC_PER_BLOCK_M[version] * _BLOCKS_M[version]


def _alignment_positions(version: int) -> list[int]:
    if version == 1:
        return []
    count = version // 7 + 2
    step = (version * 8 + count * 3 + 5) // (count * 4 - 4) * 2
    positions = [version * 4 + 10 - i * step for i in range(count - 1)]
    return [6, *reversed(positions)]


# --- Reed-Solomon over GF(256), polynomial 0x11D -------------------------------------------


def _gf_multiply(x: int, y: int) -> int:
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_multiply(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_multiply(root, 0x02)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_multiply(coef, factor)
    return result


# --- The symbol ------------------------------------------------------------------------------


class _Symbol:
    def __init__(self, version: int) -> None:
        self.version = version
        self.size = version * 4 + 17
        self.dark = [[False] * self.size for _ in range(self.size)]
        self.function = [[False] * self.size for _ in range(self.size)]

    def put(self, x: int, y: int, dark: bool) -> None:
        self.dark[y][x] = dark
        self.function[y][x] = True

    def draw_function_patterns(self) -> None:
        size = self.size
        for i in range(size):
            self.put(6, i, i % 2 == 0)
            self.put(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
            self._finder(cx, cy)
        positions = _alignment_positions(self.version)
        last = len(positions) - 1
        for i, px in enumerate(positions):
            for j, py in enumerate(positions):
                if (i, j) not in {(0, 0), (0, last), (last, 0)}:
                    self._alignment(px, py)
        self.draw_format(0)
        self._draw_version()

    def _finder(self, cx: int, cy: int) -> None:
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < self.size and 0 <= y < self.size:
                    dist = max(abs(dx), abs(dy))
                    self.put(x, y, dist not in {2, 4})

    def _alignment(self, cx: int, cy: int) -> None:
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                self.put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def draw_format(self, mask: int) -> None:
        data = _FORMAT_M << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        size = self.size

        def bit(i: int) -> bool:
            return (bits >> i) & 1 != 0

        for i in range(6):
            self.put(8, i, bit(i))
        self.put(8, 7, bit(6))
        self.put(8, 8, bit(7))
        self.put(7, 8, bit(8))
        for i in range(9, 15):
            self.put(14 - i, 8, bit(i))
        for i in range(8):
            self.put(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.put(8, size - 15 + i, bit(i))
        self.put(8, size - 8, True)  # the dark module

    def _draw_version(self) -> None:
        if self.version < 7:
            return
        rem = self.version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = self.version << 12 | rem
        for i in range(18):
            dark = (bits >> i) & 1 != 0
            a, b = self.size - 11 + i % 3, i // 3
            self.put(a, b, dark)
            self.put(b, a, dark)

    def draw_codewords(self, data: list[int]) -> None:
        i = 0
        size = self.size
        right = size - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(size):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = size - 1 - vert if upward else vert
                    if not self.function[y][x] and i < len(data) * 8:
                        self.dark[y][x] = (data[i >> 3] >> (7 - (i & 7))) & 1 != 0
                        i += 1
            right -= 2

    def apply_mask(self, mask: int) -> None:
        for y in range(self.size):
            for x in range(self.size):
                if not self.function[y][x] and _MASKS[mask](x, y):
                    self.dark[y][x] = not self.dark[y][x]

    def penalty(self) -> int:
        size = self.size
        score = 0
        for rows in (self.dark, [list(col) for col in zip(*self.dark, strict=True)]):
            for row in rows:
                score += _run_penalty(row)
        for y in range(size - 1):
            for x in range(size - 1):
                c = self.dark[y][x]
                if c == self.dark[y][x + 1] == self.dark[y + 1][x] == self.dark[y + 1][x + 1]:
                    score += 3
        dark = sum(sum(row) for row in self.dark)
        total = size * size
        k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
        return score + k * 10


_MASKS: Final = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)

_FINDER_LIKE: Final = (
    (True, False, True, True, True, False, True, False, False, False, False),
    (False, False, False, False, True, False, True, True, True, False, True),
)


def _run_penalty(row: list[bool]) -> int:
    """Rule 1 (runs of five or more) and rule 3 (finder-like patterns) for one line, the
    light border counted as light modules on both sides."""
    score = 0
    run_colour = row[0]
    run = 0
    for module in row:
        if module == run_colour:
            run += 1
        else:
            if run >= 5:
                score += run - 2
            run_colour = module
            run = 1
    if run >= 5:
        score += run - 2
    padded = [False] * 4 + row + [False] * 4
    for i in range(len(padded) - 10):
        window = tuple(padded[i : i + 11])
        if window in _FINDER_LIKE:
            score += 40
    return score


def _codewords(text: bytes, version: int) -> list[int]:
    bits: list[int] = []

    def append(value: int, length: int) -> None:
        bits.extend((value >> i) & 1 for i in reversed(range(length)))

    append(0b0100, 4)  # byte mode
    append(len(text), 8 if version <= 9 else 16)
    for byte in text:
        append(byte, 8)
    capacity = _data_codewords(version) * 8
    append(0, min(4, capacity - len(bits)))
    append(0, (-len(bits)) % 8)
    pad = 0xEC
    while len(bits) < capacity:
        append(pad, 8)
        pad ^= 0xEC ^ 0x11
    data = [int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8)]
    return _interleave(data, version)


def _interleave(data: list[int], version: int) -> list[int]:
    blocks_n = _BLOCKS_M[version]
    ecc_len = _ECC_PER_BLOCK_M[version]
    raw = _raw_modules(version) // 8
    short_blocks = blocks_n - raw % blocks_n
    short_len = raw // blocks_n
    divisor = _rs_divisor(ecc_len)
    blocks: list[list[int]] = []
    k = 0
    for i in range(blocks_n):
        length = short_len - ecc_len + (0 if i < short_blocks else 1)
        part = data[k : k + length]
        k += length
        ecc = _rs_remainder(part, divisor)
        if i < short_blocks:
            part = [*part, 0]
        blocks.append(part + ecc)
    result = []
    for i in range(len(blocks[0])):
        for j, block in enumerate(blocks):
            if i != short_len - ecc_len or j >= short_blocks:
                result.append(block[i])
    return result


def encode(text: str, *, mask: int | None = None) -> list[list[bool]]:
    """The modules of the smallest level-M QR code holding ``text`` (UTF-8, byte mode):
    rows of ``True`` for dark. ``mask`` fixes the mask (tests); by default the one with the
    lowest penalty, as the standard says. ``InvalidInput`` if it does not fit."""
    raw = text.encode("utf-8")
    for version in range(1, _MAX_VERSION + 1):
        header = 4 + (8 if version <= 9 else 16)
        if header + len(raw) * 8 <= _data_codewords(version) * 8 and (
            version > 9 or len(raw) < 256
        ):
            break
    else:
        raise InvalidInput("too much text for a QR code")
    symbol = _Symbol(version)
    symbol.draw_function_patterns()
    symbol.draw_codewords(_codewords(raw, version))
    if mask is None:
        best = (-1, 0)
        for candidate in range(8):
            symbol.apply_mask(candidate)
            symbol.draw_format(candidate)
            score = symbol.penalty()
            if best[0] < 0 or score < best[0]:
                best = (score, candidate)
            symbol.apply_mask(candidate)  # applying a mask twice undoes it
        mask = best[1]
    if not 0 <= mask <= 7:
        raise InvalidInput("a mask is 0 to 7")
    symbol.apply_mask(mask)
    symbol.draw_format(mask)
    return symbol.dark


def svg(text: str, *, scale: int = 4) -> str:
    """``text`` as a QR code in inline SVG markup: one path of dark squares on a light
    background, with a light border, and ``role="img"`` with a plain label. Built only
    from numbers, so nothing in ``text`` reaches the markup."""
    modules = encode(text)
    size = len(modules) + 2 * _QUIET
    parts = []
    for y, row in enumerate(modules):
        for x, dark in enumerate(row):
            if dark:
                parts.append(f"M{x + _QUIET} {y + _QUIET}h1v1h-1z")
    pixels = size * scale
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}"'
        f' width="{pixels}" height="{pixels}" role="img"'
        ' aria-label="QR code for setting up your authenticator app"'
        ' shape-rendering="crispEdges">'
        f'<rect width="{size}" height="{size}" fill="#ffffff"/>'
        f'<path fill="#000000" d="{"".join(parts)}"/></svg>'
    )
