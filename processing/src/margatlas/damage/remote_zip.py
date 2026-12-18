"""Fetch selected members of a large remote ZIP using HTTP range requests (no full download).

Reads the End-Of-Central-Directory (incl. ZIP64) and the central directory over HTTP, then downloads and
decompresses only the requested members, verifying each member's CRC-32. Used to obtain the RDD2022 country
subsets from the official figshare file without downloading the 13 GB archive.
"""

from __future__ import annotations

import struct
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path

UA = "margatlas-research-client"


@dataclass
class Member:
    name: str
    method: int
    crc: int
    csize: int
    usize: int
    header_offset: int


def _get(url: str, start: int, end: int, timeout: float = 120) -> bytes:
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status != 206:
            raise OSError(f"server ignored range request (HTTP {r.status})")
        return r.read()


def central_directory(url: str, total_size: int) -> list[Member]:
    tail_len = min(total_size, 65536 + 22)
    tail = _get(url, total_size - tail_len, total_size - 1)
    i = tail.rfind(b"PK\x05\x06")
    if i < 0:
        raise ValueError("end of central directory not found")
    cd_size, cd_off = struct.unpack("<II", tail[i + 12 : i + 20])
    entries = struct.unpack("<H", tail[i + 10 : i + 12])[0]
    j = tail.rfind(b"PK\x06\x07", 0, i)  # ZIP64 locator
    if j >= 0:
        z64_off = struct.unpack("<Q", tail[j + 8 : j + 16])[0]
        z = _get(url, z64_off, z64_off + 55)
        entries, cd_size, cd_off = struct.unpack("<QQQ", z[32:56])
    cd = _get(url, cd_off, cd_off + cd_size - 1)
    out, p = [], 0
    for _ in range(entries):
        if cd[p : p + 4] != b"PK\x01\x02":
            raise ValueError("corrupt central directory")
        method, _, _, crc, csize, usize, nlen, xlen, clen = struct.unpack("<HHHIIIHHH", cd[p + 10 : p + 34])
        off = struct.unpack("<I", cd[p + 42 : p + 46])[0]
        name = cd[p + 46 : p + 46 + nlen].decode("utf-8", "replace")
        extra = cd[p + 46 + nlen : p + 46 + nlen + xlen]
        if 0xFFFFFFFF in (csize, usize, off):  # ZIP64 extended info
            q = 0
            while q + 4 <= len(extra):
                hid, hlen = struct.unpack("<HH", extra[q : q + 4])
                if hid == 1:
                    vals = list(struct.unpack("<" + "Q" * (hlen // 8), extra[q + 4 : q + 4 + hlen]))
                    if usize == 0xFFFFFFFF:
                        usize = vals.pop(0)
                    if csize == 0xFFFFFFFF:
                        csize = vals.pop(0)
                    if off == 0xFFFFFFFF:
                        off = vals.pop(0)
                q += 4 + hlen
        out.append(Member(name, method, crc, csize, usize, off))
        p += 46 + nlen + xlen + clen
    return out


def fetch_member(url: str, m: Member, dest: Path, chunk: int = 8 << 20) -> None:
    """Stream one member to ``dest`` in bounded memory, verifying CRC-32 and size; resumable per file."""
    hdr = _get(url, m.header_offset, m.header_offset + 29)
    nlen, xlen = struct.unpack("<HH", hdr[26:30])
    start = m.header_offset + 30 + nlen + xlen
    if m.method not in (0, 8):
        raise ValueError(f"unsupported compression method {m.method} for {m.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    crc, n = 0, 0
    dec = zlib.decompressobj(-15) if m.method == 8 else None
    with tmp.open("wb") as f:
        pos = 0
        while pos < m.csize:
            end = min(m.csize, pos + chunk) - 1
            data = _get(url, start + pos, start + end)
            pos += len(data)
            raw = dec.decompress(data) if dec else data
            crc = zlib.crc32(raw, crc)
            n += len(raw)
            f.write(raw)
        if dec:
            raw = dec.flush()
            crc = zlib.crc32(raw, crc)
            n += len(raw)
            f.write(raw)
    if (crc & 0xFFFFFFFF) != m.crc or n != m.usize:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"CRC/size mismatch for {m.name}")
    tmp.rename(dest)


def fetch_prefixes(
    url: str, total_size: int, prefixes: list[str], out_dir: Path, *, workers: int = 8, progress=print
) -> dict:
    """Download every member whose name starts with one of ``prefixes`` (skips already-complete files)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    members = [
        m
        for m in central_directory(url, total_size)
        if not m.name.endswith("/") and any(m.name.startswith(p) for p in prefixes)
    ]
    todo = [m for m in members if not ((out_dir / m.name).is_file() and (out_dir / m.name).stat().st_size == m.usize)]
    done = len(members) - len(todo)
    failed: list[str] = []
    with ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fetch_member, url, m, out_dir / m.name): m for m in todo}
        for k, f in enumerate(as_completed(futs), 1):
            try:
                f.result()
            except Exception as e:  # keep going; report
                failed.append(f"{futs[f].name}: {e}")
            if k % 500 == 0:
                progress(f"{k}/{len(todo)} fetched")
    return {
        "members": len(members),
        "already_present": done,
        "fetched": len(todo) - len(failed),
        "failed": failed,
        "bytes_compressed": sum(m.csize for m in members),
    }
