"""Minimal offline edit of a supported ESP-IDF NVS v2 image.

Only modify the two routing entries. Do not decode or serialize unrelated
values. Abort instead of recreating a partition, erasing pages or guessing.
"""

from __future__ import annotations

import dataclasses
import hashlib
import itertools
import struct
import zlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hover_lime.contracts import Parts


PAGE = 4096
NVS = 0x9000
SIZE = 0x4000
ACTIVE = 0xFFFFFFFE
FULL = 0xFFFFFFFC
EMPTY = b"\xff" * PAGE


def check(cond: object, error: str) -> None:
    if not cond:
        raise ValueError(error)


def crc(d: bytes | bytearray) -> int:
    return zlib.crc32(d, 0xFFFFFFFF) & 0xFFFFFFFF


def u32(d: bytes | bytearray, p: int) -> int:
    return struct.unpack_from("<I", d, p)[0]


def ztext(d: bytes | bytearray) -> str:
    return bytes(d.split(b"\x00", 1)[0]).decode("ascii")


def partition(table: bytes | bytearray) -> Parts:
    check(len(table) == PAGE, "partition table size")
    found = {}
    for off in range(0, 0xC00, 32):
        row = table[off : off + 32]
        if row[:2] == b"\xeb\xeb":
            check(hashlib.md5(table[:off]).digest() == row[16:], "table digest")
            break
        check(row[:2] == b"\xaa\x50", "unexpected partition table")
        _, typ, sub, addr, length, label, flags = struct.unpack("<HBBII16sI", row)
        name = ztext(label)
        check(
            name not in found and addr >= NVS and addr + length <= 0x1000000,
            "partition bounds",
        )
        found[name] = (typ, sub, addr, length, flags)
    else:
        raise ValueError("partition digest missing")
    ordered = sorted((v[2], v[2] + v[3]) for v in found.values())
    check(all(a[1] <= b[0] for a, b in itertools.pairwise(ordered)), "partition overlap")
    check(found.get("nvs") == (1, 2, NVS, SIZE, 0), "unexpected NVS")
    check(found.get("otadata") == (1, 0, 0xD000, 0x2000, 0), "unexpected boot data")
    for n in range(2):
        check(
            found.get("ota_" + str(n)) == (0, 16 + n, 0x20000 + n * 0x3F0000, 0x3F0000, 0),
            "unexpected app slot",
        )
    return found


@dataclasses.dataclass(frozen=True)
class Entry:
    base: int
    idx: int
    header: bytes

    @property
    def span(self) -> int:
        return self.header[2]

    @property
    def key(self) -> bytes:
        return self.header[8:24].split(b"\0")[0]

    @property
    def pos(self) -> int:
        return self.base + 64 + 32 * self.idx


def scan(
    image: bytes | bytearray,
) -> tuple[list[Entry], dict[bytes, int], list[tuple[int, int, int]]]:
    check(len(image) == SIZE, "nvs partition size")
    entries = []
    active = []
    pages = []
    erased = 0
    for base in range(0, SIZE, PAGE):
        page = image[base : base + PAGE]
        if page == EMPTY:
            erased += 1
            continue
        state, seq = struct.unpack_from("<II", page)
        check(
            state in (ACTIVE, FULL) and page[8] == 0xFE and u32(page, 28) == crc(page[4:28]),
            "unsupported page",
        )
        pages.append(seq)
        bits = [(page[32 + i // 4] >> ((i % 4) * 2)) & 3 for i in range(126)]
        i = 0
        while i < 126:
            if bits[i] == 3:
                break
            if bits[i] == 0:
                i += 1
                continue
            check(bits[i] == 2, "invalid bitmap")
            pos = 64 + i * 32
            h = bytes(page[pos : pos + 32])
            span = h[2]
            check(
                1 <= span <= 126 - i and bits[i : i + span] == [2] * span,
                "invalid span",
            )
            check(crc(h[:4] + h[8:]) == u32(h, 4), "invalid entry")
            if h[1] in (0x21, 0x41, 0x42):
                length = struct.unpack_from("<H", h, 24)[0]
                check(
                    length <= 32 * (span - 1)
                    and crc(page[pos + 32 : pos + 32 + length]) == u32(h, 28),
                    "invalid data",
                )
            entries.append(Entry(base, i, h))
            i += span
        check(
            all(n == 3 for n in bits[i:]) and page[64 + 32 * i :] == b"\xff" * (32 * (126 - i)),
            "partial write",
        )
        if state == ACTIVE:
            active.append((seq, base, i))
    check(erased >= 1 and len(set(pages)) == len(pages), "no clean reserve")
    check(len(active) <= 1 and (not active or active[0][0] == max(pages)), "page sequence")
    names = {e.key: e.header[24] for e in entries if e.header[:2] == bytes([0, 1])}
    check(
        b"wifi" in names
        and len(names) == len(set(names.values()))
        and all(0 < n < 255 for n in names.values()),
        "unexpected namespaces",
    )
    return entries, names, active


def picks(entries: list[Entry], names: dict[bytes, int]) -> list[Entry]:
    target = [(names[b"wifi"], b"ota_url"), (names.get(b"mqtt", -1), b"endpoint")]
    old = [e for e in entries if (e.header[0], e.key) in target]
    check(
        len({e.key for e in old}) == len(old) and all(e.header[1] == 0x21 for e in old),
        "ambiguous route",
    )
    return old


def mark(img: bytearray, b: int, i: int, v: int) -> None:
    p = b + 32 + i // 4
    shift = i % 4 * 2
    img[p] = (img[p] & ~(3 << shift)) | (v << shift)


def patch(image: bytes, url: str) -> bytes:
    check(url.startswith("http://") and 25 < len(url) < 148, "local URL")
    entries, names, active = scan(image)
    check(len(active) == 1, "no active NVS page")
    old = picks(entries, names)
    check(
        not any(e.key == b"ota_url" for e in old),
        "existing custom route, inspect first",
    )
    _, base, i = active[0]
    out = bytearray(image)
    for e in old:
        for j in range(e.idx, e.idx + e.span):
            mark(out, e.base, j, 0)
    value = url.encode("ascii") + b"\x00"
    count = 1 + (len(value) + 31) // 32
    check(i + count < 126, "active page full")
    header = bytearray(b"\xff" * 32)
    header[:4] = bytes([names[b"wifi"], 0x21, count, 0xFF])
    header[8:24] = b"ota_url".ljust(16, b"\x00")
    struct.pack_into("<H", header, 24, len(value))
    struct.pack_into("<I", header, 28, crc(value))
    struct.pack_into("<I", header, 4, crc(header[:4] + header[8:]))
    pos = base + 64 + 32 * i
    out[pos : pos + 32 + len(value)] = header + value
    for j in range(i, i + count):
        mark(out, base, j, 2)
    after, ns, _ = scan(bytes(out))
    routes = picks(after, ns)
    check(
        len(routes) == 1 and routes[0].key == b"ota_url" and routes[0].pos == pos,
        "incorrect route",
    )
    check(
        ns == names
        and [e for e in entries if e not in old] == [e for e in after if e not in routes],
        "unrelated entry changed",
    )
    for e in entries:
        check(
            out[e.pos : e.pos + 32 * e.span] == image[e.pos : e.pos + 32 * e.span],
            "unrelated data changed",
        )
    check(all(x & y == y for x, y in zip(image, out)), "unexpected bit rewrite")
    return bytes(out)


def sectors(before: bytes, after: bytes) -> list[tuple[int, bytes]]:
    check(len(before) == len(after) == SIZE, "length")
    return [
        (NVS + i, after[i : i + PAGE])
        for i in range(0, SIZE, PAGE)
        if before[i : i + PAGE] != after[i : i + PAGE]
    ]
