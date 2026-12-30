# SPDX-License-Identifier: GPL-3.0-or-later
"""An event session: the game playing one of SAS's cutscenes as an event of its own.

An event is a file of code the game loads for a cutscene. Here that file's
entry is a small loop which asks the host for the script's next call, makes it
on the event's own thread, and asks again. Everything the script calls is the
disc's: the event functions of its program, and the movers, fades and sound
loops that its events are linked with, which come from the file of one.
"""

import struct

from . import level as level_mod
from . import machine
from .session import ADDRESS, MOVER_CODE, STAGE_PLAY, Session

#: an event takes a step each two refreshes of the screen
STEPS_PER_SECOND = 30
EVENT_COUNT = 512
MODULE, MODULE_SIZE = 0x0CB80000, 0x80200  # as the largest on the disc
PHASE_LOAD, PHASE_PLAY, PHASE_END, PHASE_UNLOAD = range(4)
#: what a call to the loop's entry passes for the thread that shows the messages
TEXT_TRACK = 16
THREAD_DATA = 128  # more than a struct event_thread
TIKAL_PROG = 0x0CB00000

#: the addresses an event session needs besides a session's
NAMES = """
event_load event_start event_skip event_is_playing draw_off player_tasks event_wait event_pads_on event_pads_off event_take_control
event_message_show event_message_close event_place_actor event_place_task event_kill_task event_create_player event_kill_player
event_reset_player event_set_pos event_set_ang event_set_flags event_set_offset event_set_shadow event_play_action
event_play_motion event_clear_motions event_play_path event_look_at event_look_at_task event_look_clear event_run_to
event_run_to_speed event_turn_to event_talk_start event_talk_stop event_voice_play event_camera_take event_camera_release
event_camera_set_pos event_camera_set_ang event_camera_set_fov event_camera_look_at event_camera_look_at_task
event_camera_look_clear event_camera_follow event_camera_follow_heading event_camera_follow_local event_camera_follow_clear
sound_load_file thread_create_child thread_destroy thread_get_data loader_read_prs
""".split()

TASK_WORK = 32  # in struct task
WORK_ANG, WORK_POS, WORK_COLLISION, WORK_EVENT = 0x14, 0x20, 0x38, 0x3C  # in struct task_work
EVENT_MOUTH = 92  # in struct event_work


def loop_program(host):
    """An event's entry, as the game's processor runs it: make the calls the host names until there are none.

    The host is given what the entry was called with and the last call's result. It answers with a function's
    address, having set its arguments, those on the stack too."""
    code = struct.pack("<20H",
                       0x2F86, 0x2F96, 0x4F22,  # mov.l r8,@-r15; mov.l r9,@-r15; sts.l pr,@-r15
                       0x6843, 0xE000,          # mov r4,r8; mov #0,r0
                       0x69F3,                  # again: mov r15,r9
                       0x6483, 0x6503,          # mov r8,r4; mov r0,r5
                       0xD107, 0x410B, 0x0009,  # mov.l host,r1; jsr @r1; nop
                       0x2008, 0x8904,          # tst r0,r0; bt done
                       0x400B, 0x0009,          # jsr @r0; nop
                       0x6F93, 0xAFF3, 0x0009,  # mov r9,r15; bra again; nop
                       0x0009, 0x4F26)          # nop; done: lds.l @r15+,pr
    code += struct.pack("<4H", 0x69F6, 0x68F6, 0x000B, 0x0009)  # mov.l @r15+,r9; mov.l @r15+,r8; rts; nop
    return code + struct.pack("<I", host)


def pack_prs(data):
    """data as a .PRS, uncompressed: each byte as itself."""
    out = bytearray()
    data = bytes(data)
    for i in range(0, len(data), 8):
        part = data[i:i + 8]
        if len(part) == 8:
            out.append(0xFF)
            out += part
        else:
            # the literals, then the long copy of nothing that ends it
            out.append((1 << len(part)) - 1 | 2 << len(part) & 0xFF)
            out += part
            if len(part) == 7:
                out.append(1)  # its second bit opens the next control byte
            return bytes(out + b"\0\0")
    return bytes(out) + b"\x02\0\0"


def relocate(data, base, to):
    """A module of the disc's, which runs at base, as it would be at another address."""
    words = bytearray(data[:len(data) & ~3])
    size = len(words)
    for at in range(0, size, 4):
        w = struct.unpack_from("<I", words, at)[0]
        if (w & ADDRESS) - base in range(size):
            struct.pack_into("<I", words, at, w - base + (to & ADDRESS))
    return bytes(words)


class Pose:
    """Where an actor is, as its task has it: its place, angles and the height its collision's middle is at."""

    __slots__ = ("pos", "ang", "center", "work")


class EventSession(Session):
    """program to voice are a Session's. play() then has the game load and play a cutscene."""

    def __init__(self, library, level, character, with_super=False):
        """with_super is for an event with Super Sonic: his file is the last boss's stage's."""
        super().__init__(library.file("1ST_READ.BIN"), library.info["game"], library.play_file, level, character,
                         read_voice=library.voice, super_at=library.super_at, with_super=with_super)
        self.seams = self._super_seams() if with_super else []
        self.library = library
        self.data = level_mod.Memory((self.land_end + 31) & ~31, machine.LAND_END)
        self.loop_at = self.reserve(64)
        self.host_at = self.reserve(16)
        self.slots = {}     # name -> address
        self.made = {}      # name -> address, of what the cutscene brings along
        self.tracks = {}
        self.missing_names = []
        self.last_result = 0
        self.playing_event = False

    # where things are -----------------------------------------------------
    def _bring_helpers(self):
        """The functions that events are linked with, moved out of the way of the event itself."""
        h = self.library.info["helpers"]
        code = self.library.file(h["file"])
        to = self.data.add(bytes(len(code)), 32)
        self.data.patch(to, relocate(code, h["base"] & ADDRESS, to))
        for name, address in h["names"].items():
            self.made[name] = (address & ADDRESS) - (h["base"] & ADDRESS) + to

    def address(self, name):
        """The address of a C name, or 0 where SAS doesn't know it."""
        for where in (self.made, self.symbols, self.library.info["linked"], *self.library.info["symbols"].values()):
            if name in where:
                return where[name]
        if name not in self.missing_names:
            self.missing_names.append(name)
        return 0

    def add_text(self, data):
        return self.data.add(data + b"\0")

    # playing ----------------------------------------------------------------
    def prepare(self, number, slots, textures, base=None):
        """Lay the event's file out. slots are its task variables' names, textures its (PVM, texlist's address), and
        base the bytes of an event of the disc's whose models it uses."""
        self._bring_helpers()
        for name in slots:
            self.slots[name] = self.data.add(bytes(4))
        rows = [struct.pack("<II", self.add_text(name.encode("ascii", "replace")), at) for name, at in textures if at]
        table = self.data.add(b"".join(rows) + bytes(8))
        module = bytearray(base or bytes(64))
        struct.pack_into("<II", module, 0, self.loop_at, table)
        if len(module) > MODULE_SIZE:
            raise machine.GameError("This event's file is too large for the game")
        self.number = number if 0 <= number < EVENT_COUNT else 0x100
        self.overrides["EV%04X.PRS" % self.number] = pack_prs(module)

    def begin(self, play, text, end):
        """Have the game load the event and start it. play, text and end give (address, ints and floats in order,
        the slot its result goes to) for each call: of the script, of its messages' thread, and of its end."""
        self.write(self.data.base, bytes(self.data.data))
        self.write(self.loop_at, loop_program(self.host_at))
        self.hook_host(self.host_at, self._next)
        self.tracks = {PHASE_PLAY: [iter(play), None], PHASE_END: [iter(end), None], TEXT_TRACK: [iter(text), None]}
        self.run("event_load", self.number)
        self.run("event_start")
        self.ticks = 2
        self.playing_event = True

    def _next(self, _c):
        """The script's next call: puts its arguments where the game's compiler would."""
        track = self.tracks.get(self.s.r[4])
        if track is None:
            return 0
        self.last_result = self.s.r[5]
        if track[1]:
            self.put("I", track[1], self.last_result)
        found = next(track[0], None)
        if found is None:
            return 0
        address, args, track[1] = found
        ints, floats, stack = [], [], []
        for value in args:
            if isinstance(value, float):
                (floats if len(floats) < 8 else stack).append(value)
            else:
                (ints if len(ints) < 4 else stack).append(value & 0xFFFFFFFF)
        for i, v in enumerate(ints):
            self.s.r[4 + i] = v
        front = self.s.fr[self.s.front]
        for i, v in enumerate(floats):
            front.f[4 + i] = v
        for v in reversed(stack):
            self.s.r[15] -= 4
            self.put("f" if isinstance(v, float) else "I", self.s.r[15], v)
        return address

    def step(self):
        """A step of the event: a 30th of a second. Returns whether it goes on."""
        self._close_seams(self.seams)
        self._step()
        if self.playing_event and not self.run("event_is_playing", 0):
            self.playing_event = False
        return self.playing_event

    @property
    def dark(self):
        """Whether the game keeps the screen black, as it does while an event starts and ends."""
        return self.get("B", self["draw_off"]) != 0

    # who is where -------------------------------------------------------------
    def player_task(self, number):
        return self.get("I", self["player_tasks"] + 4 * number)

    def slot_task(self, name):
        return self.get("I", self.slots[name]) if name in self.slots else 0

    def pose(self, task, player):
        """Where a task is, or None when there is none."""
        work = self.get("I", task + TASK_WORK) if task else 0
        if not work:
            return None
        p = Pose()
        p.work = work
        p.ang, p.pos = self.get("3i", work + WORK_ANG), self.get("3f", work + WORK_POS)
        p.center = p.pos
        shapes = self.get("I", work + WORK_COLLISION) if player else 0
        if shapes:
            p.center = self.get("3f", self.get("I", shapes + 12) + 8)
        return p
