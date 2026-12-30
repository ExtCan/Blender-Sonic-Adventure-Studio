# SPDX-License-Identifier: GPL-3.0-or-later
"""A cutscene played by the game: its compiled calls run as an event of the disc's program.

The scene is the level, as in play mode, and its actors are the event's. What
the game makes of them each step (poses, places, camera, effects, text, sound)
is shown on the scene's own objects, which are put back at the end.
"""

import json
import math
import struct

import bpy
import numpy as np
from mathutils import Matrix, Vector

from ..core import sa1
from ..disc import build
from ..disc import motions as disc_motions
from ..disc.gdi import DiscError
from ..game import event, level, machine
from ..game.session import SUPER_PVM
from ..play import bend, puppet, runner, screen, stage
from . import c_lines, calls, motions, presence, timeline
from .compile import compile_cutscene
from .import_c import c_string_bytes

FAILURES = runner.FAILURES
#: the ground SAS puts under a cast that has none: its half size, and that of the piece under an actor at another height
FLOOR, STEP_FLOOR = 4000.0, 60.0
#: where a player waits whom the cutscene has no part for
AWAY = (0.0, 0.0, 30000.0)
GONE = Matrix.Diagonal((0.0, 0.0, 0.0, 1.0))


# --------------------------------------------------------------------------
# The script, for the game
# --------------------------------------------------------------------------

class Script:
    """A compiled cutscene's calls with their arguments as the game takes them."""

    def __init__(self, session, compiled, language, names=None):
        self.session = s = session
        self.compiled = compiled
        self.fade = "%s_fade" % compiled.event
        self.face_function = calls.face_function(compiled.event)
        self.started = None  # the session's step when the script's step 0 began
        self.play = calls.play(compiled, self.fade, "")
        self.end = calls.end(compiled, self.fade)
        self.texts = calls.texts(compiled, self.fade, "") if "text_thread" in compiled.uses else []
        s.made.update(compiled.addresses)
        put = s.data.add
        for name, m in compiled.motions.items():
            s.made[name] = m.pack(put)
        for name, points in compiled.paths.items():
            rows = b"".join(struct.pack("<3bx3f", *((int(a) + 128 & 255) - 128 for a in p[:3]), *p[3]) for p in points)
            s.made[name] = put(struct.pack("<iI", len(points), put(rows)))
        for name, keys in compiled.faces.items():
            s.made[name] = put(b"".join(struct.pack("<2b", *k) for k in keys) + bytes(2))
        encoding = sa1.TEXT_ENCODINGS[language]
        self.messages = []
        for m in compiled.messages:
            text = m[language] or m[1] or next((t for t in m if t), "")
            self.messages.append(s.add_text(text.encode(encoding, "replace")))
        self.strings = {}
        self.left_out = []
        self.took = {}  # Custom C command -> the steps the game was busy with it
        self.names = names or {"at": {}, "is": {}, "macros": {}}
        for name, at in self.names["at"].items():
            s.made.setdefault(name, at | 0x80000000)
        self.runner = c_lines.Runner(s, self.names["is"], self._address, self._new_text)

    def slots(self):
        names = list(dict.fromkeys(self.compiled.slots))
        names.append(self.fade)
        names.append(self.fade[:-len("_fade")] + "_text")
        return names

    def _address(self, name):
        found = self.session.address(name)
        if not found:
            self.session.missing_names.remove(name)  # it is said of the line instead
        return found

    def _new_text(self, text):
        """A string of a C line's, made while the game runs."""
        data = c_string_bytes('"%s"' % text) or b""
        if data not in self.strings:
            self.strings[data] = at = self.session.add_text(data)
            self.session.write(at, data + b"\0")
        return self.strings[data]

    def string(self, text):
        """A string's address. The script's are laid out before it runs."""
        if text not in self.strings:
            self.strings[text] = self.session.add_text(text.encode("latin-1", "replace"))
        return self.strings[text]

    def lay_out(self):
        for c in (*self.play, *self.texts, *self.end):
            for a in getattr(c, "args", ()):
                if a.kind == 'text':
                    self.string(a.value)
                elif a.kind == 'symbol' and self._expression(a.value) is None and c.name.startswith("event_message"):
                    # a text of the original event's that SAS can't find: show what it is called
                    self.string(a.value)

    def _expression(self, text):
        """The value of an argument written in C, or None."""
        if text.isidentifier():
            return self._address(text) or self.names["is"].get(text)
        try:
            tree = c_lines.parse(text + ";")[0][1]
            if self.runner.lacks(tree):
                return None
            next(self.runner.value(tree))
        except StopIteration as done:
            return done.value[0]
        except (c_lines.Unread, machine.GameError):
            pass
        return None

    def _custom(self, lines):
        """The calls of a Custom C command's lines."""
        code = "\n".join(lines)
        try:
            made = c_lines.parse(c_lines.expand(code, self.names["macros"]))
            lacks = self.runner.lacks(made)
            if lacks:
                raise c_lines.Unread(lacks)
            yield from self.runner.run(made)
        except c_lines.Unread as exc:
            code = " ".join(code.split())
            self._leave_out("Only the exported script runs this Custom C (%s): %s" % (exc, code[:90] + ("..." if len(code) > 90 else "")))

    def _value(self, a):
        """What the game gets for an argument, or None when SAS can't tell."""
        s, k = self.session, a.kind
        if k == 'float':
            return float(a.value)
        if k in ('int', 'address'):
            return int(a.value)
        if k == 'player':
            return s.player_task(a.value)
        if k == 'slot':
            return s.slot_task(a.value)
        if k == 'slot_at':
            return s.slots.get(a.value)
        if k == 'message':
            return self.messages[a.value]
        if k == 'text':
            return self.string(a.value)
        if k == 'loop':
            return s.loop_at
        if k == 'track':
            return event.TEXT_TRACK
        value = self._expression(a.value)
        return self.strings.get(a.value) if value is None else value

    def run(self, made):
        """(address, arguments, the slot its result goes to) of each call, as the game asks for them."""
        s = self.session
        for c in made:
            if c is calls.START:
                self.started = s.steps_done
                continue
            if isinstance(c, calls.Lines):
                if not c.comment and c.lines:
                    before = s.steps_done
                    yield from self._custom(c.lines)
                    if c.command is not None:
                        self.took[c.command] = s.steps_done - before
                continue
            values = [self._value(a) for a in c.args]
            if None in values:
                name = next(a.value for a, v in zip(c.args, values) if v is None)
                self._leave_out("%s: SAS doesn't know where %s is on the disc" % (c.name, name))
                continue
            if c.name == "thread_destroy" and not values[0]:
                continue
            absent = next((a for a, v in zip(c.args, values) if a.kind in ('player', 'slot') and not v), None)
            if absent is not None:
                self._leave_out("%s: %s isn't there at that step" % (c.name, absent.text))
                continue
            if c.name == self.face_function:
                self.face(*values)
                continue
            yield s.address(c.name), values, s.slots.get(c.out) if c.out else None

    def face(self, task, keys, at_once):
        """What the exported script's own function does (export_c.FACE_FUNCTION). The game's mouth code goes on from there."""
        s = self.session
        at = s.get("I", s.get("I", task + event.TASK_WORK) + event.WORK_EVENT) + event.EVENT_MOUTH
        shape, after, steps, timer = s.get("2b2h", at)
        if not steps:
            shape = after = 0
        elif timer * 2 < steps:
            after = shape
        if at_once:
            after = s.get("2b", keys)[1]
        s.put("2b2h", at, shape, after, 1, 0)
        s.put("2I", at + 8, 0, keys)

    def run_texts(self):
        s = self.session
        # the thread's data comes as it lay in memory: an event thread's starts out empty
        yield s["thread_get_data"], [0], None
        s.write(s.last_result, bytes(event.THREAD_DATA))
        yield from self.run(self.texts)
        while True:
            yield s["event_wait"], [1], None

    def _leave_out(self, text):
        if text not in self.left_out:
            self.left_out.append(text)


# --------------------------------------------------------------------------
# The cast
# --------------------------------------------------------------------------

class _Held:
    """An object as it was. What animates it is off while the game moves it."""

    def __init__(self, obj):
        self.name = obj.name
        presence.hold_all(obj, presence.LIVE, True)
        self.constraints = []
        for owner, kind in [(obj, None)] + [(b, b.name) for b in (obj.pose.bones if obj.type == 'ARMATURE' else ())]:
            for c in owner.constraints:
                if not c.mute:
                    c.mute = True
                    self.constraints.append((kind, c.name))
        self.model = runner._ModelState(obj) if obj.type == 'ARMATURE' else None
        self.matrix = obj.matrix_world.copy()
        self.action = self.slot = None
        self.tracks = []
        ad = obj.animation_data
        if self.model is None and ad is not None:
            self.action, self.slot = ad.action, getattr(ad, "action_slot", None)
            self.tracks = [t.name for t in ad.nla_tracks if not t.mute]
            ad.action = None
            for t in ad.nla_tracks:
                t.mute = True

    def put_back(self):
        obj = bpy.data.objects.get(self.name)
        if obj is None:
            return
        presence.hold_all(obj, presence.LIVE, False)
        if self.model is not None:
            self.model.put_back(obj, True)
        else:
            ad = obj.animation_data
            if ad is not None:
                for name in self.tracks:
                    if name in ad.nla_tracks:
                        ad.nla_tracks[name].mute = False
                if self.action is not None:
                    ad.action = self.action
                    if self.slot is not None:
                        ad.action_slot = self.slot
            obj.matrix_world = self.matrix
        for bone, name in self.constraints:
            owner = obj if bone is None else obj.pose.bones.get(bone)
            c = owner.constraints.get(name) if owner is not None else None
            if c is not None:
                c.mute = False


class Member:
    """An actor, and what of the scene stands for it."""

    __slots__ = ("actor", "object", "player", "slot", "puppet", "size", "pose", "matrix")

    def task(self, session):
        return session.player_task(self.player) if self.player is not None else session.slot_task(self.slot)


def turned(ang):
    """The turn the game draws a task's model with, for a model in SA's axes."""
    unit = math.pi / 32768.0
    return Matrix.Rotation(ang[2] * unit, 3, 'Z') @ Matrix.Rotation(ang[0] * unit, 3, 'X') @ \
        Matrix.Rotation((0x8000 - ang[1]) * unit, 3, 'Y')


class Theater:
    """The game with a cutscene of the scene's in it. step() plays it on, show() puts what it drew in the scene."""

    def __init__(self, context, library, cs, progress=False):
        scene = context.scene
        self.scale = scene.sas.unit_scale
        self.name = cs.name
        self.length = cs.length
        self.library = library
        self.frame_before = scene.frame_current, scene.frame_subframe
        self.session = self.scenery = self.screen = None
        self.held, self.members, self.warnings = [], [], []
        self.step_now = -1
        self.going = True
        self.follow_scene = True  # have the scene's own timeline go along
        self.drawn = None
        motions.HOLD.add(self)
        try:
            self.compiled = compile_cutscene(context, cs, progress, library)
            scene.frame_set(int(timeline.step_to_frame(scene, cs, 0)))
            self.start_frame, self.per_step = cs.start_frame, timeline.step_to_frame(scene, cs, 1) - cs.start_frame
            self._set_stage(context, cs)
            self._begin(context, cs)
        except Exception:
            self.finish(context)
            raise
        self.warnings = list(dict.fromkeys(self.compiled.warnings + self.warnings + self.stage.level.warnings))

    # setting up -----------------------------------------------------------------
    def _set_stage(self, context, cs):
        skip = set()
        for a in cs.actors:
            if a.object is not None:
                skip |= {a.object.name} | {o.name for o in a.object.children_recursive}
        self.stage = stage.Stage(context, skip=skip)
        # an event has no use for the scene's rings, springs and death zones
        self.stage.level.placed.clear()
        self.stage.level.zones.clear()
        lead = next((a for a in cs.actors if a.kind == 'PLAYER' and a.player_index == 0), None)
        land = self.stage.level
        feet = [self.stage.point(a.object.matrix_world.translation) for a in cs.actors if a.object is not None]
        if lead is not None and lead.object is not None:
            m = lead.object.matrix_world
            land.start = self.stage.point(m.translation)
            land.start_ang = level.signed(sa1.heading_from_matrix(m, lead.forward_axis) & 0xFFFF)
        else:
            land.start, land.start_ang = AWAY, 0
            self._add_floor(AWAY, STEP_FLOOR)
        if not self.stage.colliders and feet:
            first = land.start if lead is not None and lead.object is not None else feet[0]
            self._add_floor(first, FLOOR)
            for p in feet:
                if p[1] - first[1] > 0.5:
                    self._add_floor(p, STEP_FLOOR)
            self.warnings.append("Nothing here is collidable, so the cast stands on a floor SAS put under it. "
                                 "In the game they stand on the level's own ground")
        self.lead = lead.character if lead is not None else "SONIC"

    def _add_floor(self, at, size):
        x, y, z = at
        q = [(x - size, y, z - size), (x - size, y, z + size), (x + size, y, z + size), (x + size, y, z - size)]
        self.stage.level.add_land(np.array([(q[0], q[1], q[2]), (q[0], q[2], q[3])]), sa1.WORLD_SOLID, True)

    def _begin(self, context, cs):
        scene, library = context.scene, self.library
        with_super = self._has_super(cs)
        # Super Sonic starts out as Sonic: the script turns him super
        lead = "SONIC" if self.lead == "SUPER_SONIC" else self.lead
        s = self.session = event.EventSession(library, self.stage.level, lead, with_super)
        s.draw_everything(True)
        s.start()
        language = sa1.TEXT_LANGUAGES.index(cs.preview_language)
        for name, value in (("text_language", language), ("voice_language", 0 if cs.voice_language == 'japanese' else 1)):
            if name in s:
                s.put("I", s[name], value)
        if any('TIKAL' in (a.character_key(), a.character) for a in cs.actors):
            s.write(event.TIKAL_PROG | 0x80000000, library.game_file("TIKAL_PROG.PRS"))
            s.made["tikal_player_step"] = event.TIKAL_PROG | 0x80000000  # its first function
        for name, address in self.compiled.files.items():
            s.write(address | 0x80000000, library.game_file(name))
        self.script = script = Script(s, self.compiled, language, json.loads(cs.disc_names) if cs.disc_names else None)
        base = None
        if self.compiled.disc_event:
            try:
                base = library.game_file(self.compiled.disc_event.upper() + ".PRS")
            except (DiscError, KeyError) as exc:
                self.warnings.append("No models of %s: %s" % (self.compiled.disc_event.upper(), exc))
        textures = [(n, t.lstrip("&")) for n, t in self.compiled.textures if t]
        if with_super and "super_sonic_texlist" not in [t for _n, t in textures]:
            textures.append((SUPER_PVM, "super_sonic_texlist"))  # the last boss's stage loads them
        s.prepare(cs.event_id, script.slots(), [(n, s.address(t)) for n, t in textures], base)
        script.lay_out()
        s.begin(script.run(script.play), script.run_texts(), script.run(script.end))
        for a in cs.actors:
            self._cast(a)
        self.scenery = puppet.Scenery(s, library, self.scale)
        self.screen = screen.Screen(s, self.scale)
        p = scene.sas.play
        s.audio.volumes(p.effects_volume, p.music_volume)

    def _has_super(self, cs):
        """Whether the event needs Super Sonic's file, which only the last boss's stage has in memory."""
        c = self.compiled
        return ("super" in c.uses or any('SUPER_SONIC' in (a.character_key(), a.character) for a in cs.actors)
                or any(n.startswith("super_sonic_") for n in c.externs)
                or any("PLAYER_MODE_SUPER" in line for o in c.ops if o.kind == "custom" for line in o.args["lines"]))

    def _cast(self, a):
        obj = a.object
        if obj is None:
            return
        m = Member()
        m.actor, m.object = a.name, obj.name
        m.player = a.player_index if a.kind in sa1.PLAYER_KINDS else None
        m.slot = None if m.player is not None else a.symbol(self.compiled.event)
        m.puppet = m.pose = m.matrix = None
        m.size = obj.matrix_world.to_scale()
        if disc_motions.is_rig(obj):
            m.puppet = puppet.Puppet.of_rig(obj, disc_motions.Rig(obj, self.library), self.session)
            if not m.puppet.trees:
                self.warnings.append("%s: its model isn't in the game's memory" % a.name)
                m.puppet = None
        self.held.append(_Held(obj))
        self.members.append(m)

    # playing --------------------------------------------------------------------
    @property
    def known(self):
        """The models the cast's armatures show."""
        return set().union(*(m.puppet.known for m in self.members if m.puppet is not None))

    @property
    def dark(self):
        return self.session.dark

    def step(self, context):
        """A step of the event, a 30th of a second. Returns whether the event goes on."""
        s = self.session
        started = self.script.started
        now = -1 if started is None else s.steps_done - started
        if self.follow_scene and (started is None or 0 <= now <= self.length):
            # the scene goes along: its other objects may be animated, and be ground
            frame, part = self._frame(max(0, now))
            context.scene.frame_set(frame, subframe=part)
            self.stage.move(context, s)
        self.going = s.step()
        self.step_now = -1 if self.script.started is None else s.steps_done - 1 - self.script.started
        self._look()
        return self.going

    def _frame(self, step):
        f = self.start_frame + step * self.per_step
        return int(math.floor(f + 1e-4)), max(0.0, f - math.floor(f + 1e-4))

    def _look(self):
        """Take in what the game has just drawn."""
        s = self.session
        self.drawn = d = s.draws()
        models = d.models.tolist()
        places = {}
        for m in self.members:
            m.pose = m.matrix = None
            p = s.pose(m.task(s), m.player is not None)
            if p is not None:
                places[m] = p
                if m.puppet is None:
                    turn = stage.TO_SA.transposed() @ turned(p.ang) @ stage.TO_SA
                    m.matrix = Matrix.LocRotScale(stage.TO_SA.transposed() @ Vector(p.pos) * self.scale, turn, m.size)
        # whose each model is: the same character can be there twice
        claims = {}
        for m, p in places.items():
            if m.puppet is None:
                continue
            for tree, found, span in m.puppet.walks(models):
                root = found[found >= 0]
                if not len(root):
                    continue
                away = float(np.linalg.norm(d.matrices[root[0]][:3, 3] - np.asarray(p.center)))
                key = int(root[0])
                if key not in claims or away < claims[key][0]:
                    claims[key] = (away, m, tree, found, span)
        by_member = {}
        for _away, m, tree, found, span in claims.values():
            mine = by_member.setdefault(m, {})
            if tree not in mine or _away < mine[tree][0]:
                mine[tree] = (_away, found, span)
        puppet.sort_out(d, self.known, [span for mine in by_member.values() for _a, _f, span in mine.values()])
        for m, mine in by_member.items():
            p = places[m]
            found = {t: f for t, (_a, f, _s) in mine.items()}
            if m.player is not None:
                m.pose = m.puppet.pose(d, found, p.ang, center=p.center)
                m.pose.mouth = m.puppet.mouth(m.player)
            else:
                m.pose = m.puppet.pose(d, found, p.ang, foot=p.pos)

    def show(self):
        for m in self.members:
            obj = bpy.data.objects.get(m.object)
            if obj is None:
                continue
            if m.pose is not None:
                m.puppet.show(m.pose)
            else:
                obj.matrix_world = m.matrix if m.matrix is not None else GONE
        self.screen.take(self.drawn)
        self.scenery.show(self.drawn)

    def camera(self):
        """(place, rotation, tangent of half its horizontal view) of the game's camera, in Blender's axes."""
        c = self.session.camera()
        turn = Matrix((build.TO_BLENDER @ c.axes.T).tolist())
        return Vector(build.TO_BLENDER @ c.pos * self.scale), turn.to_quaternion(), c.tangent

    @property
    def left_out(self):
        return self.script.left_out + ["SAS doesn't know where %s is on the disc" % n for n in self.session.missing_names]

    @property
    def took(self):
        return self.script.took

    # leaving --------------------------------------------------------------------
    def finish(self, context):
        motions.HOLD.discard(self)
        if self.scenery is not None:
            self.scenery.remove()
            self.scenery = None
        for h in self.held:
            h.put_back()
        self.held = []
        context.scene.frame_set(self.frame_before[0], subframe=self.frame_before[1])
        if self.session is not None:
            self.session.close()
            self.session = None


def measure(theater, context):
    """Play a cutscene without showing it. Yields how much of it is done."""
    theater.follow_scene = False
    most = 2 * theater.length + 1800  # should a script wait for what never comes
    for n in range(most):
        if not theater.step(context):
            return
        if n % 8 == 0:
            yield min(1.0, max(0, theater.step_now) / max(1, theater.length))


def set_times(cs, took):
    """Give Custom C commands the steps they took ({command: steps}), moving what comes after. Returns how many changed."""
    waits = sorted((cs.commands[i].step, i, steps - cs.commands[i].duration) for i, steps in took.items()
                   if i < len(cs.commands) and cs.commands[i].type == 'CUSTOM')
    waits = [w for w in waits if w[2]]
    if not waits:
        return 0

    def later(step, index):
        return sum(more for at, i, more in waits if (at, i) < (step, index))

    moved = [later(c.step, i) for i, c in enumerate(cs.commands)]
    for a in cs.actors:
        a.spawn_step = max(0, a.spawn_step + later(a.spawn_step, -1))
        if a.despawn_step > 0:
            a.despawn_step = max(0, a.despawn_step + later(a.despawn_step, -1))
    cs.length = max(1, cs.length + sum(w[2] for w in waits))
    for _at, i, more in waits:
        cs.commands[i].duration += more
    for c, by in zip(cs.commands, moved):
        c.step = max(0, c.step + by)
    return len(waits)
