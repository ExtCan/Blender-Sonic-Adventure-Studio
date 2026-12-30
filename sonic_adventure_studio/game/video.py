# SPDX-License-Identifier: GPL-3.0-or-later
"""What the game sends the console's video chip besides models: its HUD, text, sprites, particles and lines.

The game's own library writes these as lists of polygons in screen space. The
native part keeps the lists (tiles.c) and this gives them their textures,
which the game loads into the chip's memory from its files.
"""

import ctypes as ct
import struct

import numpy as np

from ..disc import pvr
from . import cpu

CORNERS, BATCHES = 1 << 17, 1 << 13
LISTS = 5
LIST_BASE, LIST_SIZE = 0x10000000, 0x100000

#: a list's number: polygons with no alpha, blended ones, and ones cut out by their texture's
OPAQUE, TRANSLUCENT, PUNCH_THROUGH = 0, 2, 4

#: which function draws: straight on the screen, by a place in the world, or from corners in screen space for either
MARK_SCREEN, MARK_WORLD, MARK_EITHER = 1, 2, 3
#: and from here on, a model one can see through: the draw this many above it
MARK_GLASS = 256
MARKS = {
    MARK_SCREEN: "njDrawLine2D njDrawPolygon2D njDrawSprite2D",
    MARK_WORLD: "njDrawLine3D njDrawPolygon3D njDrawTriangle3D njDrawSprite3D sprite_draw_3d shadow_draw shadow_draw_at "
                "shadow_draw_at_height shadow_draw_found shadow_draw_slope",
    MARK_EITHER: "njDrawPolygon njDrawTexture njDrawTextureMemList",
}
#: nothing in the world is drawn nearer than Ninja's near clip, 3 units: its 1/z stays below
WORLD_NEAREST = 0.334

# blend factors in the header's third word
SRC_SHIFT, DST_SHIFT = 29, 26
ZERO, ONE, OTHER_COLOR, INV_OTHER_COLOR, SRC_ALPHA, INV_SRC_ALPHA, DST_ALPHA, INV_DST_ALPHA = range(8)

#: a texture surface (KMSURFACEDESC in kamui.h)
SURFACE = "8I"
SMALL_VQ = 3
MIPMAPS, TWIDDLED, VQ, STRIDE, PALETTE = 1, 4, 8, 16, 32
PIXEL_FORMAT_SHIFT = 27
ADDRESS_BITS = 0x1FFFFF
PALETTE_4BPP, PALETTE_8BPP = 5, 6
PALETTE_RAM = 0x9000  # in the chip's registers


class Texture:
    """A texture the game has put in video memory. Its pixels are decoded when something draws with it."""

    __slots__ = ("width", "height", "format", "flags", "small", "data", "version", "_pixels")

    def __init__(self, words):
        kind, _depth, form, self.width, self.height, size, self.flags, _at = words
        self.format = form >> PIXEL_FORMAT_SHIFT & 7
        self.small = kind & 0xFFFF == SMALL_VQ
        self.data = bytearray(size)
        self.version = 0
        self._pixels = None

    def load(self, data, offset=0):
        self.data[offset:offset + len(data)] = data
        self.version += 1
        self._pixels = None

    @property
    def layout(self):
        """The data format a PVR file would give it."""
        mips = self.flags & MIPMAPS
        if self.flags & VQ:
            return (0x11 if mips else 0x10) if self.small else (4 if mips else 3)
        if self.flags & STRIDE:
            return 0x0B
        if not self.flags & TWIDDLED:
            return 9
        return 2 if mips else 1 if self.width == self.height else 0x0D

    def pixels(self):
        """RGBA rows, top first, uint8. A checker where it can't be decoded."""
        if self._pixels is None:
            head = struct.pack("<4sIBBHHH", b"PVRT", len(self.data) + 8, self.format, self.layout, 0, self.width, self.height)
            try:
                self._pixels = pvr.decode(head + bytes(self.data))
            except pvr.PVRError:
                y, x = np.mgrid[:self.height, :self.width]
                self._pixels = np.full((self.height, self.width, 4), 255, np.uint8)
                self._pixels[((x ^ y) & 4) != 0, :3] = 128
        return self._pixels


class Picture:
    """What a step drew: corners (cpu.CORNER, three to a triangle) and batches of them (cpu.BATCH), in the order they
    cover each other. on_screen says which batches are flat on the screen."""

    __slots__ = ("corners", "batches", "on_screen")

    def __init__(self, corners, batches):
        self.corners = corners
        near = np.array([corners["at"][b["first"]:b["first"] + b["count"], 2].max() for b in batches], np.float64)
        mark = batches["mark"]
        flat = (mark == MARK_SCREEN) | (mark == MARK_EITHER) & (near > WORLD_NEAREST)
        # the chip draws opaque lists first, and sorts what it can see through by depth
        order = np.lexsort((np.arange(len(batches)), near, batches["list"] == TRANSLUCENT)) if len(batches) else []
        self.batches, self.on_screen = batches[order], flat[order]


class Video:
    """The machine's textures and lists."""

    def __init__(self, machine):
        self.m = machine
        self.textures = {}  # number, which stands for its address -> Texture
        self.next = 1
        self.pointers = machine.reserve(LISTS * 4)
        self._corners = np.zeros(CORNERS, cpu.CORNER)
        self._batches = np.zeros(BATCHES, cpu.BATCH)
        for name, serve in (("kmiTXalloc", lambda _c: self._place(machine.s.r[5])), ("kmiVQalloc", lambda _c: self._place(machine.s.r[4])),
                            ("kmLoadTexture", self._load), ("kmLoadTexturePart", self._load_part), ("kmFreeTexture", self._free)):
            machine.hook_host(machine[name], serve)
        for mark, names in MARKS.items():
            for name in names.split():
                if name in machine:
                    machine.hook_mark(machine[name], mark)
        machine.put("I", machine["_nj_vertex_buffer_"], self.pointers)
        self.clear()

    def clear(self):
        """Empty the lists, for a new step."""
        self.m.lib.tiles_clear(self.m.s.tiles)
        self.m.put("5I", self.pointers, *(LIST_BASE + LIST_SIZE * i for i in range(LISTS)))

    # the video library's textures
    def _place(self, surface):
        number = self.next
        self.next = self.next + 1 & ADDRESS_BITS >> 1 or 1
        while self.next in self.textures:
            self.next += 1
        self.m.put("I", surface + 28, number << 3)
        self.textures[number] = Texture(self.m.get(SURFACE, surface))
        return 0

    def _at(self, surface):
        return self.textures.get(self.m.get("I", surface + 28) >> 3)

    def of_list(self, texlist):
        """The textures of an NJS_TEXLIST in memory, None for those that aren't loaded."""
        names, count = self.m.get("2I", texlist | 0x80000000)
        out = []
        for i in range(min(count, 512)):
            held = self.m.get("I", names + 12 * i + 8)  # an NJS_TEXMEMLIST
            out.append(self._at(held + 24) if held >> 24 == 0x8C else None)
        return out

    def _load(self, _c):
        r = self.m.s.r
        t = self._at(r[4])
        if t is not None:
            t.load(self.m.read(r[5], len(t.data)))
        return 0

    def _load_part(self, _c):
        r = self.m.s.r
        t = self._at(r[4])
        if t is not None:
            t.load(self.m.read(r[5], r[7]), r[6])
        return 0

    def _free(self, _c):
        self.textures.pop(self.m.get("I", self.m.s.r[4] + 28) >> 3, None)
        return 0

    def picture(self):
        """The triangles sent since clear()."""
        n = ct.c_uint32()
        made = self.m.lib.tiles_build(self.m.s.tiles, self._corners.ctypes.data, CORNERS, self._batches.ctypes.data,
                                      BATCHES, ct.byref(n))
        batches = self._batches[:made]
        batches = batches[batches["count"] > 0].copy()
        batches["texture"] = np.where(batches["control"] & 8, batches["texture"] & ADDRESS_BITS, 0)
        return Picture(self._corners[:n.value].copy(), batches)
