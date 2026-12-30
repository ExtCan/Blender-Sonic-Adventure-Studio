# SPDX-License-Identifier: GPL-3.0-or-later
"""Read files from a Dreamcast GD-ROM image (.gdi and its tracks).

A .gdi lists its tracks: number, first sector (LBA), type (4 data, 0 audio),
stored sector size, file name and an offset. The high-density area starts at
LBA 45000 and holds an ISO9660 volume whose directory records give absolute
LBAs. Raw 2352-byte sectors carry 2048 data bytes at 16 (mode 1) or 24
(mode 2 form 1), as the decomp's tools/gdi reads them.

Tracks are only ever opened for reading.
"""

import os
import shlex
import struct

BLOCK = 2048
RAW = 2352
HIGH = 45000


class DiscError(Exception):
    pass


class Track:
    __slots__ = ("number", "start", "kind", "size", "path", "offset", "count")

    def __init__(self, number, start, kind, size, path, offset):
        self.number = number
        self.start = start
        self.kind = kind
        self.size = size
        self.path = path
        self.offset = offset
        self.count = 0


class Entry:
    __slots__ = ("name", "sector", "size", "is_dir")

    def __init__(self, name, sector, size, is_dir):
        self.name = name
        self.sector = sector
        self.size = size
        self.is_dir = is_dir


def _parse_gdi(path):
    folder = os.path.dirname(os.path.abspath(path))
    with open(path, "r", encoding="latin-1") as f:
        lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    if not lines:
        raise DiscError("the .gdi is empty")
    try:
        count = int(lines[0].split()[0])
    except ValueError:
        raise DiscError("the .gdi doesn't start with its track count") from None
    tracks = []
    for line in lines[1:1 + count]:
        parts = shlex.split(line, posix=True)
        if len(parts) < 5:
            raise DiscError(f"can't read the .gdi line: {line}")
        number, start, kind, size = (int(p) for p in parts[:4])
        name = parts[4]
        offset = int(parts[5]) if len(parts) > 5 else 0
        track_path = os.path.join(folder, name)
        if not os.path.isfile(track_path):
            raise DiscError(f"track {number} is missing: {track_path}")
        if size not in (RAW, BLOCK):
            raise DiscError(f"track {number} has {size}-byte sectors")
        t = Track(number, start, kind, size, track_path, offset)
        t.count = max(0, (os.path.getsize(track_path) - offset) // size)
        tracks.append(t)
    if len(tracks) != count:
        raise DiscError(f"the .gdi names {count} tracks and lists {len(tracks)}")
    return tracks


class Disc:
    """A GD-ROM image, read through its .gdi. Use as a context manager, or
    call close()."""

    def __init__(self, gdi_path):
        self.path = os.path.abspath(gdi_path)
        self.tracks = _parse_gdi(self.path)
        self._files = {}
        self._dirs = {}
        self.root = None
        self.volume = ""
        self._read_volume()

    # -- low level ---------------------------------------------------------

    def close(self):
        for f in self._files.values():
            f.close()
        self._files.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _track(self, lba):
        for t in self.tracks:
            if t.kind == 4 and t.start <= lba < t.start + t.count:
                return t
        raise DiscError(f"no data track holds sector {lba}")

    def _handle(self, track):
        f = self._files.get(track.number)
        if f is None:
            f = open(track.path, "rb")  # read only, always
            self._files[track.number] = f
        return f

    def read_sectors(self, lba, count):
        """count sectors' 2048 data bytes from absolute sector lba on."""
        out = bytearray()
        while count > 0:
            t = self._track(lba)
            n = min(count, t.start + t.count - lba)
            f = self._handle(t)
            f.seek(t.offset + (lba - t.start) * t.size)
            raw = f.read(n * t.size)
            if len(raw) != n * t.size:
                raise DiscError(f"{os.path.basename(t.path)} ends early")
            if t.size == BLOCK:
                out += raw
            else:
                mode = raw[15]
                if mode == 1:
                    skip = 16
                elif mode == 2 and not raw[18] & 0x20:
                    skip = 24
                else:
                    raise DiscError(f"sector {lba} isn't a data sector")
                for i in range(n):
                    at = i * RAW + skip
                    out += raw[at:at + BLOCK]
            lba += n
            count -= n
        return bytes(out)

    # -- ISO9660 -----------------------------------------------------------

    def _read_volume(self):
        for at in range(HIGH + 16, HIGH + 32):
            block = self.read_sectors(at, 1)
            if block[1:6] != b"CD001":
                raise DiscError("the high-density area holds no ISO9660 volume")
            if block[0] == 1:
                self.volume = block[40:72].decode("latin-1").strip()
                self.root = self._record(block, 156)[0]
                return
            if block[0] == 255:
                break
        raise DiscError("the volume has no primary descriptor")

    @staticmethod
    def _record(data, at):
        length = data[at]
        sector, size = struct.unpack_from("<I4xI", data, at + 2)
        flags = data[at + 25]
        name_len = data[at + 32]
        name = data[at + 33:at + 33 + name_len].decode("latin-1")
        if ";" in name:
            name = name.split(";", 1)[0]
        if name.endswith("."):
            name = name[:-1]
        return Entry(name, sector, size, bool(flags & 2)), length

    def _list_entries(self, directory):
        key = directory.sector
        cached = self._dirs.get(key)
        if cached is not None:
            return cached
        data = self.read_sectors(directory.sector, (directory.size + BLOCK - 1) // BLOCK)
        entries = {}
        at = 0
        while at < directory.size:
            length = data[at]
            if length == 0:
                at = (at // BLOCK + 1) * BLOCK  # records never cross sectors
                continue
            entry, _ = self._record(data, at)
            if entry.name not in ("\x00", "\x01", ""):
                entries[entry.name.upper()] = entry
            at += length
        self._dirs[key] = entries
        return entries

    def entry(self, path):
        node = self.root
        for part in [p for p in path.replace("\\", "/").split("/") if p]:
            if not node.is_dir:
                return None
            node = self._list_entries(node).get(part.upper())
            if node is None:
                return None
        return node

    def exists(self, path):
        return self.entry(path) is not None

    def listdir(self, path=""):
        node = self.entry(path)
        if node is None or not node.is_dir:
            raise DiscError(f"no folder {path!r} on the disc")
        return sorted(e.name for e in self._list_entries(node).values())

    def read(self, path):
        node = self.entry(path)
        if node is None or node.is_dir:
            raise DiscError(f"no file {path!r} on the disc")
        data = self.read_sectors(node.sector, (node.size + BLOCK - 1) // BLOCK)
        return data[:node.size]

    def read_part(self, path, offset, size):
        """size bytes of a file from offset on, for one too big to read whole."""
        node = self.entry(path)
        if node is None or node.is_dir:
            raise DiscError(f"no file {path!r} on the disc")
        size = max(0, min(size, node.size - offset))
        first = offset // BLOCK
        data = self.read_sectors(node.sector + first, (offset + size + BLOCK - 1) // BLOCK - first)
        return data[offset - first * BLOCK:][:size]

    def ip_bin(self):
        """The boot header at the start of the high-density area."""
        return self.read_sectors(HIGH, 1)[:256]


def header(disc):
    """The product number, version and title in the disc's IP.BIN."""
    ip = disc.ip_bin()
    if ip[:16] != b"SEGA SEGAKATANA ":
        raise DiscError("this isn't a Dreamcast disc (no SEGA SEGAKATANA header)")
    return {
        "product": ip[0x40:0x4A].decode("latin-1").strip(),
        "version": ip[0x4A:0x50].decode("latin-1").strip(),
        "date": ip[0x50:0x58].decode("latin-1").strip(),
        "areas": ip[0x30:0x38].decode("latin-1").strip(),
        "title": ip[0x80:0x100].decode("latin-1").strip(),
    }
