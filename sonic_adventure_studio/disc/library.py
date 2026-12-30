# SPDX-License-Identifier: GPL-3.0-or-later
"""What SAS takes from an SA1 disc: which release it is, its files, and each
character's models, textures and actions. No Blender in here."""

import hashlib
import json
import os
import struct

from ..game import cpu
from . import gdi, mouth, ninja, prs, pvr

LINES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_lines.json")
EVENT_BASE = 0x0CB80000  # where the game loads an event's file
TABLES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sa1_tables.json")
RELEASES = {
    "jp": ("HDR-0001", "V1.007", "Japan 1.007"),
    "us": ("MK-51000", "V1.005", "US 1.005"),
    "eu": ("MK-51000", "V1.003", "Europe 1.003"),
}

_tables = None
_libraries = {}


def tables():
    global _tables
    if _tables is None:
        with open(TABLES_PATH, encoding="utf-8") as f:
            _tables = json.load(f)
    return _tables


class Action:
    """An NJS_ACTION of a character's table, with how the game plays it."""

    __slots__ = ("address", "symbol", "rows", "mode", "speed", "object", "motion", "name")


class Character:
    __slots__ = ("key", "label", "prefix", "memory", "root", "trees", "welds", "actions",
                 "textures", "node_names", "missing", "heads")


class Line:
    """What a voice says in the game's own event: its texts are bytes in each language, or None."""

    __slots__ = ("voice", "event", "texts", "mouth")


class Library:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self._images = {}
        self._raw = {}
        self._pvms = {}
        self._mouths = self._music = self._lines = None
        self._archives = {}
        with gdi.Disc(self.path) as disc:
            self.header = gdi.header(disc)
            if not disc.exists("1ST_READ.BIN"):
                raise gdi.DiscError("the disc has no 1ST_READ.BIN")
            boot = disc.read("1ST_READ.BIN")
        digest = hashlib.sha256(boot).hexdigest()
        self.region = None
        self.exact = False
        for region, info in tables()["regions"].items():
            if info["sha256"] == digest:
                self.region, self.exact = region, True
        if self.region is None:
            for region, (product, version, _label) in RELEASES.items():
                if self.header["product"].startswith(product) and self.header["version"] == version:
                    self.region = region  # patched, but laid out as that release
        if self.region is None:
            raise gdi.DiscError(
                "this disc is %s %s (%s). SAS reads Sonic Adventure %s" % (
                    self.header["title"] or "unknown", self.header["version"], self.header["product"],
                    ", ".join(r[2] for r in RELEASES.values())))
        self.info = tables()["regions"][self.region]
        self._images["1ST_READ.BIN"] = boot

    @property
    def label(self):
        return "Sonic Adventure, %s%s" % (RELEASES[self.region][2], "" if self.exact else " (modified)")

    # -- files -------------------------------------------------------------

    def file(self, path):
        """A file's bytes, decompressed when it is a .PRS."""
        data = self._images.get(path)
        if data is None:
            with gdi.Disc(self.path) as disc:
                data = disc.read(path)
            if path.upper().endswith(".PRS"):
                data = prs.decompress(data)
            self._images[path] = data
        return data

    def game_file(self, name):
        return self.file("%s/%s" % (self.info["dir"], name))

    def has_game_file(self, name):
        path = "%s/%s" % (self.info["dir"], name)
        if path in self._images:
            return True
        with gdi.Disc(self.path) as disc:
            return disc.exists(path)

    def play_file(self, name):
        """A file as the disc has it, for the game's own code to load. None if it isn't there."""
        path = "%s/%s" % (self.info["dir"], name)
        if path not in self._raw:
            with gdi.Disc(self.path) as disc:
                self._raw[path] = disc.read(path) if disc.exists(path) else None
        return self._raw[path]

    def voice(self, archive, number):
        """A file of an AFS archive on the disc: a voice's ADX. None if it has none by that number."""
        path = "%s/%s" % (self.info["dir"], archive)
        with gdi.Disc(self.path) as disc:
            table = self._archives.get(path)
            if table is None:
                table = []
                if disc.exists(path):
                    head = disc.read_part(path, 0, 8)
                    if head[:4] == b"AFS\0":
                        count = struct.unpack_from("<I", head, 4)[0]
                        words = struct.unpack("<%dI" % (count * 2), disc.read_part(path, 8, count * 8))
                        table = list(zip(words[::2], words[1::2]))
                self._archives[path] = table
            if not 0 <= number < len(table):
                return None
            return disc.read_part(path, *table[number])

    def voice_archive(self, language="english"):
        """The archive of the voices of a language. The Japanese disc has one."""
        return "EVENT_ADX.AFS" if language == "japanese" or self.region == "jp" else "EVENT_ADX_US.AFS"

    def voice_seconds(self, number, language="english"):
        """How long a voice takes, or None if the disc has none by that number."""
        data = self.voice(self.voice_archive(language), number)
        if not data or len(data) < 16 or data[0] != 0x80:
            return None
        rate, count = struct.unpack_from(">II", data, 8)
        return count / rate if rate else None

    def music_file(self, number):
        """The file that the game streams for a music by its number."""
        if self._music is None:
            self._music = ninja.Memory()
            self.add_image(self._music, "1st_read")
        at = self.info["game"]["names"]["music_files"]
        return self._music.string(self._music.u32(at + 4 * number), 32).upper()

    def lines(self):
        """[Line] of what the voices of the game's events say, by number. The first time reads all of the events."""
        if self._lines is None:
            with open(LINES_PATH, encoding="utf-8") as f:
                events = json.load(f).get(self.region, {})
            out = {}
            for event, rows in events.items():
                name = event.upper() + ".PRS"
                if not self.has_game_file(name):
                    continue
                memory = ninja.Memory()
                memory.add(event, EVENT_BASE, cpu.unpack(self.play_file(name)))
                for number, at in rows.items():
                    line = Line()
                    line.voice, line.event = int(number), event
                    texts = [memory.string(a, 1024).encode("latin-1") if a else None for a in at[:-1]]
                    line.texts = texts * 5 if len(texts) == 1 else texts
                    line.mouth = memory.string(at[-1], 1024) if at[-1] else ""
                    out[line.voice] = line
            self._lines = [out[n] for n in sorted(out)]
        return self._lines

    def pvm(self, name):
        """[(texture name, RGBA)] of a PVM by its name in the game."""
        out = self._pvms.get(name)
        if out is None:
            for ext in (".PRS", ".PVM", ".PVR"):
                if self.has_game_file(name + ext):
                    out = pvr.read_pvm(self.game_file(name + ext))
                    break
            else:
                raise gdi.DiscError("no texture file %s on the disc" % name)
            self._pvms[name] = out
        return out

    @property
    def super_at(self):
        """Where Super Sonic's model and texlist are once the game has his file in memory."""
        names = self.info["symbols"]["b_chaos7"]
        return names["super_sonic_object"], names["super_sonic_texlist"]

    def add_image(self, memory, image):
        path, base = self.info["images"][image]
        memory.add(image, base, self.file(path))

    def mouth_scripts(self):
        """The game's mouth scripts, which the letters of a talk command pick."""
        if self._mouths is None:
            memory = ninja.Memory()
            self.add_image(memory, "1st_read")
            self._mouths = mouth.read_scripts(memory, self.info["game"]["names"]["event_mouth_scripts"])
        return self._mouths

    # -- characters --------------------------------------------------------

    def file_of(self, key, address):
        """Which file one of a character's motions is in: the game keeps only the player's own in memory."""
        spec = tables()["characters"][key]
        at = address & ninja.ADDRESS_MASK
        for image in filter(None, (spec["motions"], spec["image"])):
            path, base = self.info["images"][image]
            if base & ninja.ADDRESS_MASK <= at < (base & ninja.ADDRESS_MASK) + len(self.file(path)):
                return image
        return "1st_read"

    def character(self, key):
        spec = tables()["characters"].get(key)
        if spec is None:
            raise gdi.DiscError("SAS doesn't know where %s is on the disc" % key)
        c = Character()
        c.key, c.label, c.prefix = key, spec["label"], spec["prefix"]
        c.node_names = spec["nodes"]
        c.memory = mem = ninja.Memory()
        table_image, table_prefix = spec["table"]
        images = [i for i in dict.fromkeys(("1st_read", spec["image"], table_image, spec["motions"])) if i]
        names = {}
        for image in images:
            self.add_image(mem, image)
            for name, addr in self.info["symbols"][image].items():
                names.setdefault(addr & ninja.ADDRESS_MASK, name)
        syms = self.info["symbols"][spec["image"]]
        c.root = syms[c.prefix + "_object"] & ninja.ADDRESS_MASK
        c.trees = {c.root: ninja.read_tree(mem, c.root)}
        tables_at = self.info["symbols"][table_image]
        table = tables_at[table_prefix + "_actions"]
        by_address = {}
        c.missing = []
        for i in range(spec.get("first", 0), spec["count"][self.region]):
            ptr, _nodes, mode, _next, _blend, speed = mem.unpack("<IBbHff", table + i * 16)
            row = spec["rows"].get(str(i), "")
            if not ptr:
                continue
            a = by_address.get(ptr)
            if a is not None:
                a.rows.append(row or "action_%d" % i)
                continue
            try:
                obj, motion = ninja.read_action(mem, ptr)
                obj &= ninja.ADDRESS_MASK
                if obj not in c.trees:
                    c.trees[obj] = ninja.read_tree(mem, obj)
                read = ninja.read_motion(mem, motion, c.trees[obj])
            except ninja.NinjaError:
                # snowboard, minecart and stage actions sit in files the
                # game only loads for those
                c.missing.append(row or "action_%d" % i)
                continue
            a = Action()
            a.address, a.object, a.motion = ptr, obj, read
            a.rows = [row or "action_%d" % i]
            a.mode, a.speed = mode, speed
            symbol = names.get(ptr & ninja.ADDRESS_MASK, "")
            a.symbol = symbol or "%s_%s_action" % (c.prefix, a.rows[0])
            if symbol.startswith("dat_"):
                a.name = "%s_%s" % (c.prefix, a.rows[0])
            else:
                a.name = a.symbol[:-7] if a.symbol.endswith("_action") else a.symbol
            by_address[ptr] = a
        c.actions = list(by_address.values())
        c.welds = ninja.read_welds(mem, tables_at[table_prefix + "_welds"])
        c.heads = mouth.read(mem, syms, c.prefix, c.trees)
        c.textures = ("%s" % spec["pvm"], self.pvm(spec["pvm"]))
        return c


def open_library(path):
    """The Library of a .gdi, kept while the file stays the same."""
    full = os.path.abspath(path)
    try:
        stamp = os.path.getmtime(full)
    except OSError:
        raise gdi.DiscError("no disc image at %s" % full) from None
    cached = _libraries.get(full)
    if cached is None or cached[0] != stamp:
        try:
            cached = (stamp, Library(full))
        except (OSError, IndexError, ValueError, KeyError) as exc:
            raise gdi.DiscError("can't read %s: %s" % (os.path.basename(full), exc)) from exc
        _libraries.clear()  # a boot file is 6 MB: keep one disc's
        _libraries[full] = cached
    return cached[1]


def forget():
    _libraries.clear()
