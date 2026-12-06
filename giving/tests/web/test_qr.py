# SPDX-License-Identifier: AGPL-3.0-or-later
"""The QR encoder (``web.qr``) against the standard's own numbers, and read back.

There is no QR library in the lock (decision D6), so the symbol is checked three ways:

* published worked values: the Reed-Solomon codewords of the standard tutorial's 1-M
  example, the 15 format bits of level M for each mask, the 18 version bits of version 7;
* the fixed patterns (finders, timing, the dark module) where the standard puts them;
* a reader written here from the standard, independently of the encoder's code paths: it
  reads every format copy, unmasks, walks the zigzag, de-interleaves the blocks, checks
  each block's Reed-Solomon syndromes are zero (by evaluating the polynomial at the
  generator's roots, not by the encoder's division) and decodes the byte segment.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from giving.core.errors import InvalidInput
from giving.web import qr

# --- Published values ------------------------------------------------------------------------


def test_reed_solomon_matches_the_tutorial_example() -> None:
    # Version 1-M "HELLO WORLD": 16 data codewords and the 10 published error codewords.
    data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
    assert qr._rs_remainder(data, qr._rs_divisor(10)) == [
        196, 35, 39, 119, 235, 215, 231, 226, 93, 23,
    ]  # fmt: skip


FORMAT_M = {
    0: "101010000010010",
    1: "101000100100101",
    2: "101111001111100",
    3: "101101101001011",
    4: "100010111111001",
    5: "100000011001110",
    6: "100111110010111",
    7: "100101010100000",
}
"""The standard's format strings for error correction level M, masks 0 to 7."""


@pytest.mark.parametrize("mask", range(8))
def test_format_bits_are_the_standards(mask: int) -> None:
    symbol = qr._Symbol(1)
    symbol.draw_format(mask)
    near = [symbol.dark[8][x] for x in (0, 1, 2, 3, 4, 5, 7, 8)] + [
        symbol.dark[y][8] for y in (7, 5, 4, 3, 2, 1, 0)
    ]
    assert "".join("1" if b else "0" for b in near) == FORMAT_M[mask]
    size = symbol.size
    far = [symbol.dark[y][8] for y in range(size - 1, size - 8, -1)] + [
        symbol.dark[8][x] for x in range(size - 8, size)
    ]
    assert "".join("1" if b else "0" for b in far) == FORMAT_M[mask]
    assert symbol.dark[size - 8][8] is True  # the dark module


def test_version_bits_are_the_standards() -> None:
    symbol = qr._Symbol(7)
    symbol.draw_function_patterns()
    bits = "".join(
        "1" if symbol.dark[i // 3][symbol.size - 11 + i % 3] else "0" for i in reversed(range(18))
    )
    assert bits == "000111110010010100"


@pytest.mark.parametrize(
    ("version", "positions"),
    [
        (1, []),
        (2, [6, 18]),
        (7, [6, 22, 38]),
        (22, [6, 26, 50, 74, 98]),
        (40, [6, 30, 58, 86, 114, 142, 170]),
    ],
)
def test_alignment_positions(version: int, positions: list[int]) -> None:
    assert qr._alignment_positions(version) == positions


@pytest.mark.parametrize(("version", "count"), [(1, 16), (2, 28), (7, 124), (10, 216), (40, 2334)])
def test_data_capacity_of_level_m(version: int, count: int) -> None:
    assert qr._data_codewords(version) == count


# --- A reader written from the standard -------------------------------------------------------


def _gf_pow2(n: int) -> int:
    value = 1
    for _ in range(n):
        value <<= 1
        if value & 0x100:
            value ^= 0x11D
    return value


def _gf_mul(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        a <<= 1
        if a & 0x100:
            a ^= 0x11D
        b >>= 1
    return result


def _syndromes_zero(block: list[int], ecc: int) -> bool:
    for i in range(ecc):
        root = _gf_pow2(i)
        value = 0
        for byte in block:
            value = _gf_mul(value, root) ^ byte
        if value:
            return False
    return True


def _function_mask(size: int, version: int) -> list[list[bool]]:
    mask = [[False] * size for _ in range(size)]

    def box(x0: int, y0: int, w: int, h: int) -> None:
        for y in range(max(0, y0), min(size, y0 + h)):
            for x in range(max(0, x0), min(size, x0 + w)):
                mask[y][x] = True

    box(0, 0, 9, 9)
    box(size - 8, 0, 8, 9)
    box(0, size - 8, 9, 8)
    box(6, 0, 1, size)
    box(0, 6, size, 1)
    positions = qr._alignment_positions(version)
    corners = {(6, 6), (6, size - 7), (size - 7, 6)}  # under a finder pattern: none there
    for px in positions:
        for py in positions:
            if (px, py) not in corners:
                box(px - 2, py - 2, 5, 5)
    if version >= 7:
        box(size - 11, 0, 3, 6)
        box(0, size - 11, 6, 3)
    return mask


def read(modules: list[list[bool]]) -> str:
    size = len(modules)
    version = (size - 17) // 4
    near = [modules[8][x] for x in (0, 1, 2, 3, 4, 5, 7, 8)]
    near += [modules[y][8] for y in (7, 5, 4, 3, 2, 1, 0)]
    fmt = int("".join("1" if b else "0" for b in near), 2)
    mask = next(m for m, bits in FORMAT_M.items() if int(bits, 2) == fmt)
    functions = _function_mask(size, version)
    rule = qr._MASKS[mask]
    bits: list[int] = []
    x = size - 1
    while x > 0:
        if x == 6:
            x -= 1
        upward = ((size - 1 - x) // 2) % 2 == 0 if x > 6 else ((size - 2 - x) // 2) % 2 == 0
        rows = range(size - 1, -1, -1) if upward else range(size)
        for y in rows:
            for cx in (x, x - 1):
                if not functions[y][cx]:
                    bits.append(int(modules[y][cx] ^ rule(cx, y)))
        x -= 2
    codewords = [int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits) - 7, 8)]
    blocks_n = qr._BLOCKS_M[version]
    ecc = qr._ECC_PER_BLOCK_M[version]
    total = qr._raw_modules(version) // 8
    short_n = blocks_n - total % blocks_n
    short_len = total // blocks_n
    lengths = [short_len if i < short_n else short_len + 1 for i in range(blocks_n)]
    blocks: list[list[int]] = [[] for _ in range(blocks_n)]
    k = 0
    for i in range(short_len + 1 - ecc):
        for j in range(blocks_n):
            if i < lengths[j] - ecc:
                blocks[j].append(codewords[k])
                k += 1
    for _ in range(ecc):
        for j in range(blocks_n):
            blocks[j].append(codewords[k])
            k += 1
    assert all(_syndromes_zero(block, ecc) for block in blocks)
    data = [byte for block in blocks for byte in block[:-ecc]]
    stream = "".join(f"{byte:08b}" for byte in data)
    assert stream[:4] == "0100"  # byte mode
    width = 8 if version <= 9 else 16
    length = int(stream[4 : 4 + width], 2)
    start = 4 + width
    raw = bytes(int(stream[start + 8 * i : start + 8 * i + 8], 2) for i in range(length))
    return raw.decode("utf-8")


def _finder_at(modules: list[list[bool]], x0: int, y0: int) -> bool:
    for dy in range(7):
        for dx in range(7):
            ring = max(abs(dx - 3), abs(dy - 3))
            if modules[y0 + dy][x0 + dx] != (ring != 2):
                return False
    return True


URI = (
    "otpauth://totp/Giving%20-%20Grace%20Church:grace-church"
    "?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=Giving&digits=6&period=30"
)


@pytest.mark.parametrize("text", ["a", URI, "x" * 150, "é" * 40, "y" * 300, "z" * 1000, "w" * 2331])
def test_every_symbol_reads_back(text: str) -> None:
    modules = qr.encode(text)
    size = len(modules)
    assert (size - 17) % 4 == 0
    assert _finder_at(modules, 0, 0)
    assert _finder_at(modules, size - 7, 0)
    assert _finder_at(modules, 0, size - 7)
    assert all(modules[6][x] == (x % 2 == 0) for x in range(8, size - 8))  # timing
    assert all(modules[y][6] == (y % 2 == 0) for y in range(8, size - 8))
    assert read(modules) == text


@pytest.mark.parametrize("mask", range(8))
def test_each_mask_reads_back(mask: int) -> None:
    assert read(qr.encode(URI, mask=mask)) == URI


@settings(max_examples=25, deadline=None)
@given(st.text(min_size=0, max_size=120))
def test_any_text_reads_back(text: str) -> None:
    assert read(qr.encode(text)) == text


def test_the_smallest_version_is_chosen() -> None:
    assert len(qr.encode("a" * 14)) == 21  # 1-M holds 14 bytes
    assert len(qr.encode("a" * 15)) == 25
    assert len(qr.encode("a" * 2331)) == 177  # 40-M holds 2331 bytes


def test_the_lowest_penalty_mask_is_chosen() -> None:
    chosen = qr.encode(URI)
    scores = []
    for mask in range(8):
        symbol = qr._Symbol(len(chosen) // 4 - 4)
        symbol.dark = qr.encode(URI, mask=mask)
        scores.append(symbol.penalty())
    assert chosen == qr.encode(URI, mask=scores.index(min(scores)))


def test_penalty_rules() -> None:
    assert qr._run_penalty([True] * 5 + [False] * 4) == 3  # five in a row: 3
    assert qr._run_penalty([True] * 7) == 5
    # a finder-like 1:1:3:1:1 run with four light modules on each side: 40 for each side
    assert qr._run_penalty([True, False, True, True, True, False, True]) == 80  # both sides


def test_too_much_text_and_a_bad_mask_are_refused() -> None:
    with pytest.raises(InvalidInput):
        qr.encode("z" * 2332)
    with pytest.raises(InvalidInput):
        qr.encode("a", mask=8)


def test_the_svg_is_markup_of_numbers_only() -> None:
    picture = qr.svg('<script>alert("x")</script>&')
    assert picture.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    for absent in ("script", "&", "style"):
        assert absent not in picture
    for present in ('role="img"', "aria-label"):
        assert present in picture
    modules = qr.encode('<script>alert("x")</script>&')
    assert picture.count("h1v1h-1z") == sum(map(sum, modules))
