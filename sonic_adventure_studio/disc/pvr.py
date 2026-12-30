# SPDX-License-Identifier: GPL-3.0-or-later
"""PVM archives and PVR textures, decoded as the decomp's engine/pc/pvr.cpp does."""

import struct

import numpy as np

ARGB1555, RGB565, ARGB4444, YUV422 = range(4)
NAME_SIZE = 28


class PVRError(Exception):
    pass


def _part(n, shift):
    """Spread the bits of 0..n-1 to every other bit."""
    v = np.arange(n, dtype=np.uint32)
    out = np.zeros(n, np.uint32)
    for bit in range(12):
        out |= ((v >> bit) & 1) << (2 * bit + shift)
    return out


def _twiddle(w, h):
    """Where each texel of a w by h image sits in twiddled data, as [y, x]."""
    n = min(w, h)
    x, y = np.arange(w), np.arange(h)
    square = (y // n)[:, None] if w < h else (x // n)[None, :]
    return (square * n * n + _part(n, 1)[x % n][None, :] + _part(n, 0)[y % n][:, None]).astype(np.intp)


def _colors(words, fmt):
    p = words.astype(np.uint32)
    if fmt == ARGB1555:
        r, g, b = (p >> 10) & 31, (p >> 5) & 31, p & 31
        parts = (r << 3 | r >> 2, g << 3 | g >> 2, b << 3 | b >> 2, (p >> 15) * 255)
    elif fmt == RGB565:
        r, g, b = (p >> 11) & 31, (p >> 5) & 63, p & 31
        parts = (r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2, np.full_like(p, 255))
    else:
        parts = tuple(((p >> s) & 15) * 17 for s in (8, 4, 0, 12))
    return np.stack(parts, axis=-1).astype(np.uint8)


def _yuv(words):
    """words [h, w], w even: U and Y0 then V and Y1 in each pair."""
    u = (words[:, 0::2] & 0xFF).astype(np.int32) - 128
    v = (words[:, 1::2] & 0xFF).astype(np.int32) - 128
    out = np.empty(words.shape + (4,), np.uint8)
    for i in range(2):
        y = (words[:, i::2] >> 8).astype(np.int32)
        rgb = (y + np.trunc(1.375 * v), y - np.trunc(0.34375 * u) - np.trunc(0.6875 * v), y + np.trunc(1.71875 * u))
        for k in range(3):
            out[:, i::2, k] = np.clip(rgb[k], 0, 255)
    out[..., 3] = 255
    return out


def decode(chunk):
    """RGBA rows, top first, as uint8 [h, w, 4], from a PVRT chunk."""
    if len(chunk) < 16 or chunk[:4] != b"PVRT":
        raise PVRError("not a PVRT chunk")
    fmt, layout = chunk[8], chunk[9]
    w, h = struct.unpack_from("<HH", chunk, 12)
    data = np.frombuffer(chunk, np.uint8, offset=16)
    if fmt > YUV422 or not w or not h or w > 1024 or h > 1024:
        raise PVRError("pixel format %d, %d by %d" % (fmt, w, h))
    small = layout in (0x10, 0x11)
    vq = small or layout in (0x03, 0x04)
    mips = layout in (0x02, 0x12, 0x04, 0x11)
    rows = layout in (0x09, 0x0B)
    if not (vq or rows or mips or layout in (0x01, 0x0D)):
        raise PVRError("data format %d" % layout)

    if vq:
        codes = 256
        if small:
            codes = 16 if w <= 16 else (64 if mips else 32) if w == 32 else 128 if w == 64 and not mips else 256
        start = codes * 8
        if mips:
            start += 1
            s = 2
            while s < w:
                start += (s // 2) ** 2
                s <<= 1
        need = start + (w // 2) * (h // 2)
        if need > len(data):
            raise PVRError("the texture ends early")
        book = data[:codes * 8].view("<u2").reshape(codes, 4)
        picked = book[data[start:need].astype(np.intp)[_twiddle(w // 2, h // 2)] % codes]
        words = np.empty((h, w), np.uint16)
        words[0::2, 0::2] = picked[..., 0]
        words[1::2, 0::2] = picked[..., 1]
        words[0::2, 1::2] = picked[..., 2]
        words[1::2, 1::2] = picked[..., 3]
    else:
        start = 0
        if mips:
            start = 2
            s = 1
            while s < w:
                start += s * s * 2
                s <<= 1
        need = start + w * h * 2
        if need > len(data):
            raise PVRError("the texture ends early")
        flat = np.frombuffer(chunk, "<u2", w * h, 16 + start)
        words = flat.reshape(h, w) if rows else flat[_twiddle(w, h)]
    return _yuv(words) if fmt == YUV422 else _colors(words, fmt)


def read_pvm(data):
    """[(name, RGBA array or None)] for each texture of a PVM (or lone PVR)."""
    names = []
    at = 0
    if data[:4] == b"PVMH":
        header, status, count = struct.unpack_from("<IHH", data, 4)
        at = 12
        for _ in range(count):
            at += 2
            name = ""
            if status & 1:
                name = data[at:at + NAME_SIZE].split(b"\0", 1)[0].decode("latin-1")
                at += NAME_SIZE
            at += (2 if status & 2 else 0) + (2 if status & 4 else 0) + (4 if status & 8 else 0)
            names.append(name)
        at = 8 + header
    elif data[:4] in (b"GBIX", b"PVRT"):
        names.append("")
    else:
        raise PVRError("not a PVM")
    out = []
    while at + 8 <= len(data) and len(out) < len(names):
        tag = data[at:at + 4]
        length = struct.unpack_from("<I", data, at + 4)[0]
        if tag == b"PVRT":
            try:
                image = decode(data[at:at + 8 + length])
            except PVRError:
                image = None
            out.append((names[len(out)], image))
        at += 8 + length
        if tag not in (b"PVRT", b"GBIX") and length == 0:
            break
    return out
