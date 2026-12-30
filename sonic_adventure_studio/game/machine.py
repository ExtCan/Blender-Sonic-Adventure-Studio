# SPDX-License-Identifier: GPL-3.0-or-later
"""Sonic Adventure's program, booted from the disc.

The game's code runs as it is. What it asks of the console's hardware is
served here: files come from the disc and pads from the host, its sound driver
runs on an emulated sound chip (audio.py), and memory cards and the like do
nothing. The models it draws are kept as a list with the matrix each was drawn
in, and the rest, its HUD and sprites, as the triangles it sends the video
chip (video.py).
"""

import struct

from . import audio, cpu, video

PROGRAM = 0x8C010000
STACK = 0x8D000000
#: the host's own memory, past the console's 16 MB
HOST = 0x8D000000
PADS = HOST + 0x1000
RESERVED, RESERVED_END = HOST + 0x2000, HOST + 0x4000
HEAP = HOST + 0x10000
HEAP_END = 0x8E000000
LAND = 0x8E000000
LAND_END = 0x90000000

BUTTON_C, BUTTON_B, BUTTON_A, BUTTON_START = 1, 2, 4, 8
PAD_UP, PAD_DOWN, PAD_LEFT, PAD_RIGHT = 0x10, 0x20, 0x40, 0x80
BUTTON_Y, BUTTON_X = 0x200, 0x400
TRIGGER_R, TRIGGER_L = 0x10000, 0x20000

GAME_MODE_ACTION, GAME_MODE_TRIAL = 4, 9

#: calls that only the hardware needs, by what each returns
SILENT = {
    0: """
    ADXT_ExecServer ADXT_Init ADXT_SetSvrFreq ADXT_SetAutoRcvr ADXT_ConfigVsyncSvr ADXT_StartMem ADXT_EntryErrFunc
    vmu_init vmu_frame_update vmu_draw card_init card_finish card_frame_update card_notice_busy save_read
    vibration_start vibration_stop
    njWaitVSync njSetVSyncFunction njSetTextureMemorySize njInitTextureBuffer njInitVertexBuffer njInitSystem
    njGarbageTexture njSetBorderColor njSetBackColor njUserClipping njPrintC njPrintD njPrintH njPrintF njPrintB njPrint
    draw_models_begin draw_models_end sdMemBlkSetTransferMode
    frame_wait frame_wait_step frame_vsync loader_poll_drive
    host_serve_request host_init host_snapshot_each_step
    """,
    1: "",
}
#: calls that draw a model, whose first argument is the model
DRAWS = """
draw_model draw_model_nested draw_model_unculled njDrawModel njDrawModelSub njEasyDrawModel
njSimpleDrawModel njSimpleDrawModelSub
""".split()
#: families of such calls
SILENT_PREFIXES = ("km", "ADX", "mwPly", "bu", "pdVib", "pdVms", "syCfg", "syRtc", "syCbl", "syBt", "syG2Dma", "syG2Sys",
                   "syHw", "syCache", "syChain", "vmu_", "vibration_")
#: and the calls of those that only work on memory, which run
RUNNING = """
kmSetVertexRenderState kmProcessVertexRenderState kmCreateTextureSurface kmiConvertUVnum kmiCreateGlobalParameter kmiPutGlobalParam
kmSetPaletteData kmSetPaletteBankData kmSetPaletteMode kmSetFogTable kmSetFogTableColor kmSetFogVertexColor kmSetFogDensity
""".split()
RUNNING_PREFIXES = ("kmChangeContext",)


#: what the host itself calls, hooks or reads
NAMES = """
_INITSCT stream_reset _nj_screen_ njInitGlobal system_boot_init boot_new_game boot_init menu_begin game_mode timer_start game_mode_step
texture_load_pvm _nj_current_texlist _nj_vertex_buffer_ kmiTXalloc kmiVQalloc kmLoadTexture kmLoadTexturePart kmFreeTexture
_nj_control_3d_flag_ _nj_constant_attr_and_ _nj_constant_attr_or_ _nj_constant_material_ prs_decompress stream_request_music stream_stop_music stream_request_voice stream_stop_voice
""".split()
#: and what only some releases have: the Japanese game has one language
SOME_NAMES = ["text_language", "voice_language"]


def game_table(symbols, code, names):
    """What Machine needs of a release: {"names", "silent", "draws"}, from all of its symbols.

    code holds the names that are functions. names are those the caller wants besides."""
    silent = {}
    for name, a in symbols.items():
        if (name in code and name.startswith(SILENT_PREFIXES) and name not in RUNNING
                and not name.startswith(RUNNING_PREFIXES)):
            silent[a] = 0
    for value, those in SILENT.items():
        silent.update((symbols[n], value) for n in those.split() if n in symbols and n in code)
    marked = " ".join(video.MARKS.values()).split()
    served = [n for n in (*SERVED, *ANSWERS, *audio.SERVED, *marked) if n in symbols and n in code]
    for n in (*served, *DRAWS):
        silent.pop(symbols.get(n), None)
    keep = [*NAMES, *names]
    missing = [n for n in keep if n not in symbols]
    if missing:
        raise KeyError("no address for " + ", ".join(missing))
    return {"names": {n: symbols[n] for n in (*keep, *served, *(n for n in SOME_NAMES if n in symbols))},
            "silent": {str(v): sorted(a for a, w in silent.items() if w == v) for v in (0, 1)},
            "draws": [symbols[n] for n in DRAWS if n in symbols]}


#: the calls the host serves, by the method that does
SERVED = {
    "gdFsOpen": "_open", "gdFsGetFileSize": "_size", "gdFsRead": "_read", "gdFsReqRd": "_read", "gdFsClose": "_close",
    "gdFsSeek": "_seek", "syMalloc": "_malloc", "malloc": "_malloc", "syFree": "_free", "free": "_free",
    "calloc": "_calloc", "syCalloc": "_calloc", "njGetPeripheral": "_pad", "pdGetPeripheral": "_pad",
    "syCfgGetSoundMode": "_stereo", "syCfgGetLanguage": "_language",
}
#: and those that always answer the same
ANSWERS = {"gdFsGetStat": 1, "gdFsGetDrvStat": 1, "gdFsStopRd": 0, "gdFsReqDrvStat": 0, "gdFsChangeDir": 0, "gdFsInit": 0,
           "gdFsEntryErrFuncAll": 0}


class GameError(Exception):
    """The game can't run, in words for the user."""


class Machine(cpu.Cpu):
    """The console after power-on, with the game's program in memory."""

    def __init__(self, program, table, read_file, name=None, read_voice=None):
        """program is the disc's 1ST_READ.BIN, table its game_table, read_file(name) gives a file of the disc or None,
        and read_voice(archive, number) one of an archive's."""
        super().__init__(name)
        self.symbols = table["names"]
        self.read_file = read_file
        self.files = {}  # open file handle -> [bytes, sector]
        self.overrides = {}  # file name in capitals -> bytes, in place of the disc's
        self.override_prefixes = {}  # the same, by how the name starts
        self.missing = []
        self.pvms = {}  # texlist address -> the name of the PVM the game loaded for it
        self.next_handle = 1
        self.language = 1  # of the console: English
        self.pads = [[0, 0, 0, 0, 0] for _ in range(4)]  # held buttons, x, y, left, right
        self.heap_blocks, self.heap_free = {}, {}
        self.heap_at = HEAP
        self.reserved_at = RESERVED
        self.write(PROGRAM, program)
        self.s.r[15] = STACK
        self.run("_INITSCT")
        self._serve(table)
        self.video = video.Video(self)
        self.audio = audio.Audio(self, read_voice)
        self.s.r[15] = STACK

    def close(self):
        if self.state:
            self.audio.close()
        super().close()

    def reserve(self, size):
        """Memory for the host's own, for good."""
        at = self.reserved_at
        self.reserved_at += (size + 31) & ~31
        if self.reserved_at > RESERVED_END:
            raise GameError("SAS's own memory in the game ran out")
        return at

    # names -----------------------------------------------------------------
    def __getitem__(self, name):
        try:
            return self.symbols[name]
        except KeyError:
            raise GameError("SAS doesn't know where %s is in this disc's game" % name) from None

    def __contains__(self, name):
        return name in self.symbols

    def run(self, name, *ints, **kw):
        return self.call(self[name], *ints, **kw)

    def boot(self):
        """Start the game as main does, up to where it would show its menus."""
        # njInitSystem sets the video hardware up, then the screen's size and Ninja's globals from it
        self.put("2f", self["_nj_screen_"] + 4, 640.0, 480.0)
        self.run("njInitGlobal")
        for f in ("system_boot_init", "boot_new_game", "boot_init", "menu_begin"):
            self.run(f)
        self.put("I", self["game_mode"], GAME_MODE_ACTION)

    def frame(self):
        """Run a frame of the game: two steps of a sixtieth of a second, as main's loop does."""
        self.run("timer_start")
        return self.run("game_mode_step")

    # the console -----------------------------------------------------------
    def _serve(self, table):
        for value, addresses in table["silent"].items():
            for a in addresses:
                self.hook_return(a, int(value))
        for i, a in enumerate(table["draws"]):
            self.hook_log(a, i)
        self.s.texlist_pointer = self["_nj_current_texlist"]
        self.s.glass_mark = video.MARK_GLASS
        self.s.attr_at[:] = [self[n] for n in ("_nj_control_3d_flag_", "_nj_constant_attr_and_", "_nj_constant_attr_or_")]
        self.s.tint_at = self["_nj_constant_material_"]
        self.hook_watch(self["texture_load_pvm"], self._load_pvm)
        self.hook_host(self["prs_decompress"], self._unpack)
        for n, method in SERVED.items():
            if n in self:
                self.hook_host(self[n], getattr(self, method))
        for n, v in ANSWERS.items():
            if n in self:
                self.hook_return(self[n], v)

    # files
    def _open(self, _c):
        name = self.text(self.s.r[4]).upper()
        data = self.overrides.get(name)
        if data is None:
            data = next((d for start, d in self.override_prefixes.items() if name.startswith(start)), None)
        if data is None:
            data = self.read_file(name)
        if data is None:
            self.missing.append(name)
            return 0
        handle = 0x70000000 + self.next_handle
        self.next_handle += 1
        self.files[handle] = [data, 0]
        return handle

    def _size(self, _c):
        f = self.files.get(self.s.r[4])
        if f is None:
            return 0
        self.put("I", self.s.r[5], len(f[0]))
        return 1

    def _read(self, _c):
        f = self.files.get(self.s.r[4])
        if f is None:
            return -1 & 0xFFFFFFFF
        start, size = f[1] * 2048, self.s.r[5] * 2048
        self.write(self.s.r[6], f[0][start:start + size])
        f[1] += self.s.r[5]
        return 0

    def _seek(self, _c):
        f = self.files.get(self.s.r[4])
        if f is not None:
            f[1] = self.s.r[5] + (f[1] if self.s.r[6] == 1 else 0)
        return 0

    def _close(self, _c):
        self.files.pop(self.s.r[4], None)
        return 0

    # Shinobi's heap, which holds what the game loads
    def alloc(self, size):
        size = (max(size, 1) + 31) & ~31
        spare = self.heap_free.get(size)
        if spare:
            a = spare.pop()
        else:
            a = self.heap_at
            if a + size > HEAP_END:
                return 0
            self.heap_at += size
        self.heap_blocks[a] = size
        return a

    def _malloc(self, _c):
        return self.alloc(self.s.r[4])

    def _calloc(self, _c):
        size = self.s.r[4] * self.s.r[5]
        a = self.alloc(size)
        if a:
            self.write(a, bytes(size))
        return a

    def _free(self, _c):
        a = self.s.r[4]
        size = self.heap_blocks.pop(a, None)
        if size is not None:
            self.heap_free.setdefault(size, []).append(a)
        return 0

    def _load_pvm(self, _c):
        self.pvms[self.s.r[5] & 0x1FFFFFFF] = self.text(self.s.r[4])

    def _unpack(self, _c):
        """The game's own unpacking, only quicker."""
        source, to = self.at(self.s.r[4]), self.at(self.s.r[5])
        if not self.lib.prs_unpack(self.s.ram + source, cpu.RAM_SIZE - source, self.s.ram + to, cpu.RAM_SIZE - to):
            raise GameError("A file on the disc is damaged")
        return 0

    # the console's settings
    def _stereo(self, _c):
        self.put("I", self.s.r[4], 0)
        return 0

    def _language(self, _c):
        self.put("I", self.s.r[4], self.language)
        return 0

    # pads
    def _pad(self, _c):
        port = {0: 0, 6: 1, 12: 2, 18: 3}.get(self.s.r[4], self.s.r[4] & 3)
        return PADS + port * 64

    def set_pad(self, port, held=0, x=0, y=0, left=0, right=0):
        """The pad as its port's next read gives it. x and y are -128 to 127, down is positive."""
        at = PADS + port * 64
        old = self.get("I", at + 8)
        changed = old ^ held
        self.put("IIIIIIHHhhhhIIII", at, 1 << 24, 0x000F06FE | 0xFFFF0000 & 0x000F0000, held, ~held & 0xFFFFFFFF,
                 held & changed, old & changed, right, left, x, y, 0, 0, 0, 0, old, 0)
