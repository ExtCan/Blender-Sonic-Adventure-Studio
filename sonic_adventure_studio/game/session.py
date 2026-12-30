# SPDX-License-Identifier: GPL-3.0-or-later
"""A play session: the game running a level from Blender as its own.

The level takes the place of the practice stage's act 0. The game loads and
runs it as it does its stages: its land, objects, camera, players and deaths
are all the game's code at work on the level's data.
"""

import ctypes
import struct

import numpy as np

from . import level as level_mod
from . import machine

STAGE, ACT = 0, 0
# stage_mode, what the stage is doing (src/stage/stage.c)
STAGE_FADE_IN, STAGE_MISS_FADE, STAGE_PLAY = 4, 6, 15
STAGE_END_MISS = 2

#: a character's number in the game, and how its names of theirs begin
CHARACTERS = {"SONIC": (0, "sonic"), "TAILS": (2, "tails"), "KNUCKLES": (3, "knuckles"), "AMY": (5, "amy"), "E102": (6, "e102"),
              "BIG": (7, "big"), "SUPER_SONIC": (0, "sonic")}
#: Super Sonic is Sonic in the last boss's stage, whose file has his model, his textures' list and his aura
SUPER_FILE, STAGE_FILE, SUPER_PVM = "B_CHAOS7.PRS", "STG00.PRS", "SUPERSONIC"
MODE_SUPER = 46  # PLAYER_MODE_SUPER
WELD_SIZE, WELD_KIND, WELD_TO_A = 24, 13, 2  # struct weld
SET_NAME = "SET0000"  # and the letter of the character it is for

#: the addresses a session needs of a release, besides machine.NAMES
NAMES = """
world_lands object_lists death_zones stage_steps sky_steps stage_set_stage_act stage_begin stage_end stage_mode
set_character world_add world_near_radius world_land_step draw_in_view frame_step_count _nj_view_matrix_
player_records event_mouth_scripts music_files event_flags
sonic_welds player_set_mode player_update_welds texture_load_pvm
sound_send_queue sdSysServer bitmap_flush_queue player_work player_motion rings lives time_minutes time_seconds time_frames
""".split() + [p + t for p in dict.fromkeys(p for _n, p in CHARACTERS.values()) for t in ("_starts", "_actions")] + [k[3] for k in level_mod.KINDS if k[3]]

#: a step of the game is a 60th of a second
STEPS_PER_SECOND = 60
#: a pad's stick reaches this far, and a centered axis still counts as a little
#: off it: the game takes its dead zone from both axes of a stick that is pushed
STICK_REACH, STICK_LEAN = 127, 12
TRIGGER_PULLED = 85

MOVER_CODE = machine.HOST + 0x4000
MOVER_HOST = machine.HOST + 0x4800
STRINGS = machine.HOST + 0x4C00
JOINTS, JOINT_COUNT = machine.HOST + 0x5000, 1024  # up to HOST + 0xf000
ADDRESS = 0x1FFFFFFF

# struct player_anim (src/player/player.h), which plays a player's actions
MOUTH_FACE, SIBLING = 16, 48  # in struct player_mouth and NJS_OBJECT
ANIM_SEARCH, ANIM_ACTIONS, ANIM_FRAME, ANIM_BLENDING = 0x800, 32, 16, 2
PLAYER_SPEED = 56  # in struct player
COLLISION_SHAPES, SHAPE_CENTER = 12, 8

RECORD = np.dtype([("tag", "<u4"), ("pc", "<u4"), ("pr", "<u4"), ("r", "<u4", 4), ("stack", "<u4", 2), ("f", "<f4", 4),
                   ("m", "<f4", (4, 4)), ("texlist", "<u4"), ("glass", "<u4")])


class Draws:
    """What a step drew: each model, its texlist, and the matrix (n, 4, 4) from its space to the world's. glass says which
    can be seen through or have a color the game gives them (tinted): the video chip's lists have those as triangles too. known are
    those of models that armatures show, and own the ones they do show: the rest are a trail's copies (puppet.sort_out). solid are the copies that nothing
    can be seen through (screen.Screen.take)."""

    __slots__ = ("models", "texlists", "matrices", "glass", "tinted", "known", "own", "solid")


class Camera:
    """The game's camera: its place, its right, up and back (rows), and half its horizontal view's tangent."""

    __slots__ = ("pos", "axes", "tangent")


class Player:
    """The player as the game has it, in SA's axes and units."""

    __slots__ = ("pos", "ang", "center", "speed", "mode", "flags", "action", "frame", "blending")


class Session(machine.Machine):
    def __init__(self, program, table, read_file, level, character="SONIC", name=None, read_voice=None, super_at=None,
                 with_super=False, flags=()):
        """super_at is where Super Sonic's model and texlist are in his file, for SUPER_SONIC. with_super has that file
        in memory for whoever turns super later. flags are the numbers of the game's event flags to have set."""
        super().__init__(program, table, read_file, name, read_voice)
        self.level = level
        self.character = character
        self.joints = 0
        self.steps_done = 0
        self.ticks = 1  # 60ths of a second that a step takes
        self.actions = self[CHARACTERS[character][1] + "_actions"]
        self.anim_offset = self.mouth_offset = None
        self.super_at, self.super_loaded = super_at, False
        self.set_pad(0)
        self.boot()
        memory, at = level.build(machine.LAND, machine.LAND_END, {k[3]: self[k[3]] for k in level_mod.KINDS if k[3]},
                                 MOVER_CODE)
        self.write(machine.LAND, bytes(memory.data))
        self.land_end = machine.LAND + len(memory.data)  # free from here on
        self.write(MOVER_CODE, level_mod.mover_program(MOVER_HOST, self["world_add"]))
        self.hook_host(MOVER_HOST, self._mover)
        self._set_reach(level.near_radius)
        slot = STAGE * 4
        # the first row of each table, and its first act
        self.put("I", self["world_lands"] + slot, at["land"])
        self.put("I", self["object_lists"] + slot, at["objects"])
        self.put("I", self["death_zones"] + slot, at["zones"])
        # the practice stage's own rules and sky stay out
        self.put("I", self["stage_steps"] + slot, 0)
        self.put("I", self["sky_steps"] + slot, 0)
        self.override_prefixes = {SET_NAME: level.set_file}
        if with_super or character == "SUPER_SONIC":
            self.overrides[STAGE_FILE] = self.read_file(SUPER_FILE)
        number, prefix = CHARACTERS[character]
        self.run("stage_set_stage_act", STAGE, ACT)
        self.run("set_character", number)
        # where the character starts this act
        self.write(self[prefix + "_starts"], struct.pack("<hh3fi", STAGE, ACT, *level.start, level.start_ang))
        for n in flags:
            self.put("B", self["event_flags"] + n, 1)
        self.run("stage_begin")

    def _go_super(self):
        """Have the game turn Sonic super, as the last boss's stage does once its fight starts."""
        if not self.super_loaded:
            self.super_loaded = True
            self.write(STRINGS, SUPER_PVM.encode() + b"\0")
            self.run("texture_load_pvm", STRINGS, self.super_at[1])
        self._close_seams(self._super_seams())
        motion = self.get("I", self["player_motion"])
        self.run("player_update_welds", self.player, motion, self.get("I", motion))
        self.run("player_set_mode", 0, MODE_SUPER)
        self._step()

    def _super_seams(self):
        """Where the game keeps the kind of each seam of Super Sonic's model."""
        out, weld = [], self["sonic_welds"]
        while self.get("I", weld):
            if (self.get("I", weld) ^ self.super_at[0]) & ADDRESS == 0:
                out.append(weld + WELD_KIND)
            weld += WELD_SIZE
        return out

    def _close_seams(self, seams):
        """Outside the last boss's stage Sonic's first step leaves the seams of Super Sonic's model open."""
        for at in seams:
            self.put("B", at, WELD_TO_A)

    def _set_reach(self, radius):
        """Have the game collect land this far around the player, not the usual 400.

        A stage's land starts by setting that reach, and what is near is turned into triangles once: with more than
        the game's store holds, a dense level would have holes around the player for as long as they stay. The
        number lies in the land task's code, ahead of the address it is written to."""
        usual, to = struct.unpack("<I", struct.pack("<f", level_mod.NEAR_RADIUS))[0], self["world_near_radius"]
        start = self["world_land_step"] & ~3
        for at in range(start, start + 0x400, 4):
            if self.get("I", at) == usual and (self.get("I", at + 4) ^ to) & 0x1FFFFFFF == 0:
                self.put("f", at, radius)
                return
        if radius != level_mod.NEAR_RADIUS:
            self.level.warnings.append("This release of the game can't be told to look less far for collision: "
                                       "a level this dense can have holes")

    def start(self):
        """Run the game up to where the player has control."""
        self.set_pad(0)
        self._run_until_play()
        self._begin_life()

    def _run_until_play(self):
        for _ in range(600):
            if self.playing:
                return
            self._step()
        raise machine.GameError("The game never got to play this level")

    # moving colliders -------------------------------------------------------
    def _mover(self, _cpu):
        """Where a collider is now: the step of its task asks."""
        task = self.s.r[4]
        work, place, force = self.get("I", task + 32), self.get("I", task + 28), self.get("I", task + 40)
        entry = self.get("I", place + 8)
        m = self.level.movers[int(self.get("f", entry + 20))]
        self.put("3f3i", m.object + 8, *m.pos, *m.ang)
        self.put("3f", work + 0x20, *m.pos)
        if force:
            self.put("I3i3f", force, 0, *m.turn, *m.speed)
        if self.get("b", work):
            return 0
        # a new task: the collider goes into the game's world, by the call that follows
        self.put("b", work, 1)
        self.s.r[4], self.s.r[5], self.s.r[6] = m.flags & 0xFFFFFFFF, task, m.object
        return 1

    def reshape(self, mover, corners):
        """Give a collider's mesh other places for its corners (n, 3, 3), of the same number."""
        points, radius = mover.reshape(corners)
        self.write(mover.points, points)
        self.put("f", mover.model + 36, radius)

    # playing ---------------------------------------------------------------
    def set_stick(self, x, y, held=0, left=0, right=0):
        """The pad: x right and y up, each from -1 to 1, and the buttons and triggers held."""
        if x or y:
            px = int(round(x * STICK_REACH)) + (STICK_LEAN if abs(x) < 0.99 else 0)
            py = int(round(-y * STICK_REACH)) + (STICK_LEAN if abs(y) < 0.99 else 0)
            px, py = max(-128, min(127, px)), max(-128, min(127, py))
        else:
            px = py = 0
        # the console's library also counts a trigger pulled this far as a button
        held |= machine.TRIGGER_L * (left > TRIGGER_PULLED) | machine.TRIGGER_R * (right > TRIGGER_PULLED)
        self.set_pad(0, held, px, py, left, right)

    def _step(self):
        self.run("timer_start")
        # one step at a time, each of them drawn
        self.put("I", self["frame_step_count"], 1)
        # reaching a level's end is up to the user: neither the lives nor Gamma's clock run out here
        self.put("b", self["lives"], 3)
        if self.character == "E102":
            self.put("b", self["time_minutes"], 3)
        self.s.record_count = 0
        self.video.clear()
        self.run("bitmap_flush_queue")  # the frame before ends with it: the textures of new text
        self.run("game_mode_step")
        self.run("sound_send_queue")
        for _ in range(self.ticks):
            self.run("sdSysServer")  # what the screen's refresh runs, which sends the driver its commands
            self.audio.step()
        self.steps_done += 1

    def step(self):
        """A step of the game: a 60th of a second, drawn. A fade back in after a death is over at once.

        Returns whether the act started again."""
        self._step()
        mode = self.get("b", self["stage_mode"])
        if mode in (STAGE_PLAY, STAGE_MISS_FADE):
            return False
        self._run_until_play()
        self._begin_life()
        return True

    def _begin_life(self):
        # a stage's title card starts the task that streams music and voices. the practice stage has none
        self.run("stream_reset")
        if self.character == "SUPER_SONIC":
            self._go_super()

    def respawn(self):
        """Lose a life, as the game would: back to the last checkpoint."""
        if self.playing:
            self.run("stage_end", STAGE_END_MISS)
            for _ in range(600):
                if self.step():
                    return

    @property
    def playing(self):
        """Whether the stage is in play, rather than fading in or out."""
        return self.get("b", self["stage_mode"]) == STAGE_PLAY

    @property
    def rings(self):
        return self.get("h", self["rings"])

    @property
    def clock(self):
        """Minutes, seconds and 60ths on the game's clock."""
        return tuple(self.get("b", self[n]) for n in ("time_minutes", "time_seconds", "time_frames"))

    @property
    def player(self):
        """The player's task work, or 0 while there is none."""
        return self.get("I", self["player_work"])

    def read_player(self):
        work = self.player
        if not work:
            return None
        p = Player()
        p.mode, p.flags = self.get("b", work), self.get("H", work + 4)
        p.ang, p.pos = self.get("3i", work + 0x14), self.get("3f", work + 0x20)
        shapes = self.get("I", self.get("I", work + 0x38) + COLLISION_SHAPES)
        p.center = self.get("3f", shapes + SHAPE_CENTER)
        record = self.get("I", self.get("I", self["player_motion"]))
        p.speed = self.get("3f", record + PLAYER_SPEED)
        anim = record + self._anim_offset(record)
        state, _weld, action, current = self.get("hhHH", anim)
        p.blending = state == ANIM_BLENDING
        p.action = self.get("I", self.actions + 16 * (current if p.blending else action)) & ADDRESS
        p.frame = self.get("f", anim + ANIM_FRAME)
        return p

    def _anim_offset(self, record):
        """Where a player's record keeps what it plays, by its pointer to the character's table of actions."""
        if self.anim_offset is None:
            words = np.frombuffer(self.read(record, ANIM_SEARCH), "<u4") & ADDRESS
            at = np.nonzero(words == self.actions & ADDRESS)[0]
            if not len(at):
                raise machine.GameError("SAS can't find what the player is doing in this disc's game")
            self.anim_offset = int(at[0]) * 4 - ANIM_ACTIONS
        return self.anim_offset

    def mouth(self, number):
        """(shape before, shape after, how far between) of a player's mouth as it talks, or None while it is still."""
        record = self.get("I", self["player_records"] + 4 * number)
        if not record:
            return None
        if self.mouth_offset is None:
            for at, w in enumerate(np.frombuffer(self.read(record, ANIM_SEARCH), "<u4").tolist()):
                # its mouth's record is the one that names a face, and what hangs from it
                if w >> 24 == 0x8C and not w & 3:
                    face, still, blend = self.get("3I", w + MOUTH_FACE)
                    if face >> 24 == still >> 24 == blend >> 24 == 0x8C and self.get("I", face + SIBLING) in (still, blend):
                        self.mouth_offset = 4 * at
                        break
            else:
                return None
        at = self.get("I", record + self.mouth_offset)
        if not at:
            return None
        face, _still, blend = self.get("3I", at + MOUTH_FACE)
        if not face or self.get("I", face + SIBLING) != blend:
            return None
        return (*self.get("2b", at), self.get("f", at + 4))

    # what it draws -----------------------------------------------------------
    def track_joints(self, nodes):
        """Have the game report the nodes that draw nothing as well.

        A joint has no model, so the game wouldn't tell where it is. Each
        gets an empty model of its own: SAS notes the call that would draw
        it, and nothing else sees it. Returns the model of each node."""
        out = []
        for n in nodes:
            at = n.address | 0x80000000
            model = self.get("I", at + 4)
            if not model:
                if self.joints >= JOINT_COUNT:
                    raise machine.GameError("This character has more joints than SAS can follow")
                model = JOINTS + 40 * self.joints
                self.joints += 1
                self.put("I", at, self.get("I", at) & ~0x8)  # NJD_EVAL_HIDE
                self.put("I", at + 4, model)
            out.append(model & ADDRESS)
        return out

    def draws(self):
        n = min(self.s.record_count, len(self.s.records))
        raw = np.frombuffer(ctypes.string_at(ctypes.addressof(self.s.records), n * RECORD.itemsize), RECORD, n)
        # the game draws in the camera's space: take the camera back out
        out = Draws()
        out.models = raw["r"][:, 0] & ADDRESS
        out.texlists = raw["texlist"] & ADDRESS
        out.glass, out.tinted = raw["glass"] != 0, raw["glass"] & 2 != 0
        out.known = out.own = out.solid = np.zeros(n, bool)
        out.matrices = (raw["m"].astype(np.float64) @ np.linalg.inv(self._view())).transpose(0, 2, 1)
        return out

    def _view(self):
        return np.array(self.get("16f", self["_nj_view_matrix_"]), np.float64).reshape(4, 4)

    def camera(self):
        view = self._view()
        out = Camera()
        out.pos = np.linalg.inv(view)[3, :3]
        # Ninja's screen has x right, y down and z away
        out.axes = np.stack([view[:3, 0], -view[:3, 1], -view[:3, 2]])
        dist, width = self.get("2f", self["_nj_screen_"])
        out.tangent = width * 0.5 / dist if dist > 0.0 else 0.7
        return out

    def screen(self):
        """How far the game's screen lies from its camera, in pixels, and the middle of it."""
        dist, _w, _h, x, y = self.get("5f", self["_nj_screen_"])
        return dist or 400.0, x, y

    # what it sounds like -------------------------------------------------------
    def music(self, number):
        """Play one of the game's tracks by its number, or stop with None."""
        if number is None:
            self.run("stream_stop_music")
        else:
            self.run("stream_request_music", number)

    def draw_everything(self, on):
        """Whether the game draws what its own camera doesn't see: another camera may."""
        if on:
            self.hook_return(self["draw_in_view"], 1)
