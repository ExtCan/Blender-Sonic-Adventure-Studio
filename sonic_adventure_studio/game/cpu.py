# SPDX-License-Identifier: GPL-3.0-or-later
"""The SH-4 in native/sh4.c, from Python: its memory, hooks and calls."""

import ctypes as ct
import os
import struct
import sys

import numpy as np

U32 = ct.c_uint32
RETURNED, HOOK, STEPS, ILLEGAL, BAD_ADDRESS = range(5)
KIND_RETURN, KIND_LOG, KIND_HOST, KIND_END, KIND_WATCH, KIND_MARK = range(1, 7)
HOOKS, LOG_SIZE, TRACE_SIZE = 4096, 65536, 64
RAM_SIZE = 0x4000000
#: where a call returns to: a word below the program that the console keeps
RETURN_ADDRESS = 0x8C000040


class Bank(ct.Union):
    _fields_ = [("u", U32 * 16), ("f", ct.c_float * 16)]


class Hook(ct.Structure):
    _fields_ = [(n, U32) for n in ("address", "kind", "value", "tag", "original", "count")]


class Record(ct.Structure):
    _fields_ = [("tag", U32), ("pc", U32), ("pr", U32), ("r", U32 * 4), ("stack", U32 * 2),
                ("f", ct.c_float * 4), ("m", ct.c_float * 16), ("texlist", U32), ("glass", U32)]


class State(ct.Structure):
    _fields_ = [
        ("r", U32 * 16), ("bank_r", U32 * 8),
        ("pc", U32), ("npc", U32), ("pr", U32), ("gbr", U32), ("vbr", U32), ("mach", U32), ("macl", U32),
        ("sr", U32), ("ssr", U32), ("spc", U32), ("sgr", U32), ("dbr", U32), ("fpscr", U32), ("fpul", U32),
        ("fr", Bank * 2), ("front", U32), ("stop", U32), ("stop_info", U32), ("steps", ct.c_uint64),
        ("sq", U32 * 16), ("qacr", U32 * 2), ("timers", U32 * 12), ("texlist_pointer", U32),
        ("record_count", U32), ("bad_reads", U32), ("bad_writes", U32), ("bad_last", U32), ("bad_last_pc", U32),
        ("strict", U32), ("hook_count", U32), ("trace_at", U32), ("trace", U32 * TRACE_SIZE),
        ("hooks", Hook * HOOKS), ("records", Record * LOG_SIZE), ("ocram", ct.c_uint8 * 0x2000),
        ("ram", ct.c_void_p), ("vram", ct.c_void_p), ("aram", ct.c_void_p), ("pvr_regs", ct.c_void_p),
        ("tiles", ct.c_void_p), ("sound", ct.c_void_p), ("resume", U32), ("glass_mark", U32), ("attr_at", U32 * 3),
        ("tint_at", U32),
    ]


#: a corner of a triangle the game sent the video chip, and a run of triangles drawn alike (tiles.c)
CORNER = np.dtype([("at", "<f4", 3), ("uv", "<f4", 2), ("color", "u1", 4), ("offset", "u1", 4)])
BATCH = np.dtype([(n, "<u4") for n in ("list", "control", "depth", "blend", "texture", "mark", "order", "first", "count")])


class CpuError(Exception):
    """The game's code went somewhere it can't."""


def library_path():
    name = {"win32": "sas_sh4_win64.dll", "darwin": "sas_sh4_macos.dylib"}.get(sys.platform, "sas_sh4_linux.so")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", name)


_lib = None


def _load():
    global _lib
    if _lib is None:
        path = library_path()
        if not os.path.exists(path):
            raise CpuError("SAS has no CPU core for this system (%s is missing)" % os.path.basename(path))
        try:
            lib = ct.CDLL(path)
        except OSError as exc:
            raise CpuError("SAS's CPU core doesn't load on this system: %s" % exc) from exc
        lib.sh4_create.restype = ct.POINTER(State)
        lib.sh4_run.argtypes = [ct.POINTER(State), U32, ct.c_uint64]
        lib.sh4_hook.argtypes = [ct.POINTER(State), U32, U32, U32, U32]
        lib.sh4_destroy.argtypes = [ct.POINTER(State)]
        lib.sh4_destroy.restype = None
        lib.sh4_size.restype = U32
        p, n, f = ct.c_void_p, ct.c_int, ct.c_float
        for name, result, arguments in (
                ("tiles_clear", None, [p]), ("tiles_build", U32, [p, p, U32, p, U32, ct.POINTER(U32)]),
                ("prs_unpack", U32, [p, U32, p, U32]), ("sound_run", None, [p, U32, p]),
                ("sound_volumes", None, [p, f, f]), ("sound_stat", U32, [p, U32]),
                ("sound_stream_start", n, [p, U32, p, U32]), ("sound_stream_stop", None, [p, U32]),
                ("sound_stream_state", n, [p, U32]), ("sound_stream_time", U32, [p, U32]),
                ("sound_stream_volume", None, [p, U32, n]), ("sound_stream_pause", None, [p, U32, n]),
                ("adx_decode", U32, [p, U32, p, U32, ct.POINTER(U32), ct.POINTER(U32)]),
                ("output_open", p, []), ("output_close", None, [p]), ("output_put", None, [p, p, U32]),
                ("output_waiting", n, [p]), ("output_late", n, [p])):
            function = getattr(lib, name)
            function.restype, function.argtypes = result, arguments
        if lib.sh4_size() != ct.sizeof(State):
            raise CpuError("The CPU core is another version than SAS")
        _lib = lib
    return _lib


def library():
    """The native library, for what needs no machine: unpack() and audio.decode()."""
    return _load()


def unpack(data, room=0x100000):
    """What a .PRS holds. Much faster than disc.prs."""
    out = ct.create_string_buffer(room)
    size = _load().prs_unpack(data, len(data), out, room)
    if not size:
        raise CpuError("This file isn't compressed as the game's are")
    return out.raw[:size]


_open = [0]  # how many machines there are


def unload():
    """Let go of the library's file, so an update of SAS can replace it."""
    global _lib
    if _lib is None or _open[0]:
        return
    handle, _lib = _lib._handle, None
    if sys.platform == "win32":
        free = ct.WinDLL("kernel32").FreeLibrary
        free.argtypes = [ct.c_void_p]
        free(handle)


class Cpu:
    """One machine. Addresses can be any of RAM's (0x0c, 0x8c or 0xac)."""

    def __init__(self, names=None):
        self.lib = _load()
        self.state = self.lib.sh4_create()
        if not self.state:
            raise CpuError("Not enough memory for the game")
        _open[0] += 1
        self.s = self.state.contents
        self.ram = memoryview((ct.c_uint8 * RAM_SIZE).from_address(self.s.ram)).cast("B")
        self.names = names  # address -> name, for messages
        self.host = {}
        self.limit = 400_000_000
        self.lib.sh4_hook(self.state, RETURN_ADDRESS, KIND_END, 0, 0)

    def close(self):
        if self.state:
            self.ram.release()
            self.ram = None
            self.lib.sh4_destroy(self.state)
            self.state = self.s = None
            _open[0] -= 1

    # memory ----------------------------------------------------------------
    @staticmethod
    def at(address):
        return address & (RAM_SIZE - 1)

    def write(self, address, data):
        a = address & (RAM_SIZE - 1)
        self.ram[a:a + len(data)] = data

    def read(self, address, size):
        a = address & (RAM_SIZE - 1)
        return bytes(self.ram[a:a + size])

    def get(self, fmt, address):
        v = struct.unpack_from("<" + fmt, self.ram, address & (RAM_SIZE - 1))
        return v[0] if len(v) == 1 else v

    def put(self, fmt, address, *values):
        struct.pack_into("<" + fmt, self.ram, address & (RAM_SIZE - 1), *values)

    def text(self, address, most=256):
        return self.read(address, most).split(b"\0", 1)[0].decode("shift_jis", "replace")

    # hooks -----------------------------------------------------------------
    def hook_return(self, address, value=0):
        self.lib.sh4_hook(self.state, address, KIND_RETURN, value & 0xFFFFFFFF, 0)

    def hook_log(self, address, tag, value=0):
        self.lib.sh4_hook(self.state, address, KIND_LOG, value & 0xFFFFFFFF, tag)

    def hook_host(self, address, function):
        """Serve calls of address with function(cpu), whose result is r0."""
        tag = len(self.host)
        self.host[tag] = function
        self.lib.sh4_hook(self.state, address, KIND_HOST, 0, tag)

    def hook_watch(self, address, function):
        """Have function(cpu) see each call of address, which then runs as it is."""
        tag = len(self.host)
        self.host[tag] = function
        self.lib.sh4_hook(self.state, address, KIND_WATCH, 0, tag)

    def hook_mark(self, address, mark):
        """Note mark with what gets drawn from a call of address on."""
        self.lib.sh4_hook(self.state, address, KIND_MARK, mark, 0)

    # calls -----------------------------------------------------------------
    def call(self, address, *ints, floats=(), stack=()):
        s = self.s
        keep = (s.r[15], s.pr)
        for i, v in enumerate(ints):
            s.r[4 + i] = v & 0xFFFFFFFF
        front = s.fr[s.front]
        for i, v in enumerate(floats):
            front.f[4 + i] = v
        for v in reversed(stack):
            s.r[15] -= 4
            self.put("I", s.r[15], v & 0xFFFFFFFF)
        s.pr = RETURN_ADDRESS
        pc = address
        while True:
            why = self.lib.sh4_run(self.state, pc, self.limit)
            if why == RETURNED:
                break
            if why == HOOK:
                if s.resume:
                    # only watched: let it run
                    pc = s.resume
                    self.host[s.stop_info](self)
                    continue
                pr = s.pr
                s.r[0] = int(self.host[s.stop_info](self) or 0) & 0xFFFFFFFF
                pc = pr
                continue
            raise CpuError(self.explain(why))
        s.r[15], s.pr = keep
        return s.r[0]

    @property
    def matrix(self):
        """Ninja's current matrix, which it keeps in XMTRX."""
        return self.s.fr[self.s.front ^ 1].f

    def name(self, address):
        if not self.names:
            return "%08x" % address
        return self.names(address)

    def explain(self, why):
        s = self.s
        what = {STEPS: "ran too long", ILLEGAL: "met opcode %x" % s.stop_info,
                BAD_ADDRESS: "went to address %08x" % s.stop_info}[why]
        last = [s.trace[(s.trace_at - 1 - i) % TRACE_SIZE] for i in range(min(12, s.trace_at))]
        return "The game's code %s at %s (pr %s); last calls from: %s" % (
            what, self.name(s.pc - 2), self.name(s.pr), ", ".join(self.name(a) for a in last))
