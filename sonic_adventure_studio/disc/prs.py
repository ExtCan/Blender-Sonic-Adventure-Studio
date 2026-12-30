# SPDX-License-Identifier: GPL-3.0-or-later
"""PRS decompression, as the decomp's engine/pc/disc.cpp decodes it.

Control bits come low first, from a byte read when the one before runs out.
A set bit copies the next byte. A clear bit then a set one is a long copy by
a little-endian word: a word of 0 ends the stream, its top 13 bits say how
far back, and its low 3 bits give the length (where they are 0, the next
byte does). Two clear bits are a short copy: two more control bits give its
length, and the next byte how far back it starts.
"""

MAX_OUTPUT = 64 << 20


class PRSError(Exception):
    pass


def decompress(data):
    src = memoryview(bytes(data))
    n = len(src)
    out = bytearray()
    at = 0
    control = 0
    bits = 0

    while True:
        # bit()
        if bits == 0:
            if at >= n:
                raise PRSError("the stream ends without its end mark")
            control = src[at]
            at += 1
            bits = 8
        b = control & 1
        control >>= 1
        bits -= 1
        if b:
            if at >= n:
                raise PRSError("a literal past the stream's end")
            out.append(src[at])
            at += 1
            continue

        if bits == 0:
            if at >= n:
                raise PRSError("the stream ends without its end mark")
            control = src[at]
            at += 1
            bits = 8
        b = control & 1
        control >>= 1
        bits -= 1

        if b:
            if at + 2 > n:
                raise PRSError("a long copy past the stream's end")
            word = src[at] | src[at + 1] << 8
            at += 2
            if word == 0:
                return bytes(out)
            distance = (word >> 3) - 0x2000
            length = word & 7
            if length == 0:
                if at >= n:
                    raise PRSError("a long copy's length past the stream's end")
                length = src[at] + 1
                at += 1
            else:
                length += 2
        else:
            pair = 0
            for _ in range(2):
                if bits == 0:
                    if at >= n:
                        raise PRSError("the stream ends without its end mark")
                    control = src[at]
                    at += 1
                    bits = 8
                pair = pair << 1 | (control & 1)
                control >>= 1
                bits -= 1
            if at >= n:
                raise PRSError("a short copy past the stream's end")
            length = pair + 2
            distance = src[at] - 0x100
            at += 1

        start = len(out) + distance
        if start < 0 or len(out) + length > MAX_OUTPUT:
            raise PRSError("a copy from before the start")
        if -distance >= length:
            out += out[start:start + length]
        else:
            for i in range(length):
                out.append(out[start + i])
