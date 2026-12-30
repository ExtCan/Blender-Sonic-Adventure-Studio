# SPDX-License-Identifier: GPL-3.0-or-later
"""Motions keyed on Blender's timeline.

A character's Motion is a property like any other: each key on it starts one of
its motions, from the disc or your own. SAS lays them out as NLA strips, so
Blender shows and renders them by itself, and the event script plays them with
the game's own calls.

The strips follow what event_motions_draw (src/event/event.c) does with an
actor's queue of motions, a step at a time.
"""

import math

import bpy
from bpy.props import CollectionProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty

from ..core import compat, sa1
from ..disc import motions as disc_motions
from ..disc import mouth
from . import timeline

BASE_TRACK = "SAS Preview Base"
TRACKS = ("SAS Preview", "SAS Preview 2")
#: who plays the armatures themselves right now: the strips are left alone while there is one
HOLD = set()
NONE = 0  # the value of a key that stops
#: strips that touch show the first of them in the frame they share
GAP = 0.01
PATHS = ("motion", "play", "speed", "blend")

PLAY_ITEMS = (
    ('AUTO', "As Made", "Over and over if it is made to, else once and hold its end"),
    ('LOOP', "Loop", "Over and over until the next key"),
    ('HOLD', "Once, Hold", "Once, then keep its last pose"),
    ('ONCE', "Once", "Once, then stand (a player) or vanish (anything else), as the game has it"),
)

_items = {}  # object name -> the menu's items: Blender needs their strings kept
_dirty = {"timer": False}


# --------------------------------------------------------------------------
# Properties
# --------------------------------------------------------------------------

def label(action):
    """An action's name as a menu shows it: sonic_full_speed is Full Speed."""
    name = action.name
    key = action.get("sas_character")
    prefix = next((c[2][:-5] for c in sa1.CHARACTERS if c[0] == key), "") if key else ""
    if prefix and name.lower().startswith(prefix + "_"):
        name = name[len(prefix) + 1:]
    return name.replace("_", " ").title() if action.get("sas_symbol") else name


def motion_items(self, _context):
    owner = self.id_data.name if self.id_data is not None else ""
    out = [("0", "None", "Stop: a player stands, anything else vanishes", 'X', NONE)]
    out += [(str(m.uid), label(m.action), m.action.name, 'ACTION', m.uid) for m in self.motions if m.action is not None]
    _items[owner] = out
    return out


def _picked(self, _context):
    """A motion was chosen by hand."""
    obj = self.id_data
    if obj is not None:
        make_room(obj)
    tag()


def _changed(_self, _context):
    tag()


class SAS_Motion(bpy.types.PropertyGroup):
    """A motion an object can be keyed to play."""

    name: StringProperty()
    action: PointerProperty(type=bpy.types.Action)
    uid: IntProperty()


def _faces(self, _context):
    from . import faces
    return faces.items(self.id_data)


def _face(self):
    from . import faces
    return faces.shown(bpy.context, self.id_data) or 0


def _set_face(self, value):
    from . import faces
    faces.put(bpy.context, self.id_data, value, self.face_ease)


class SAS_ObjectMotions(bpy.types.PropertyGroup):
    motions: CollectionProperty(type=SAS_Motion)
    next_uid: IntProperty(default=1)
    signature: StringProperty(options={'HIDDEN'})
    motion: EnumProperty(
        name="Motion",
        description="What it plays. Keyframe it: each key starts a motion there",
        items=motion_items, update=_picked)
    play: EnumProperty(name="Play", description="What happens at the motion's end", items=PLAY_ITEMS, default='AUTO', update=_changed)
    speed: FloatProperty(name="Speed", description="Motion frames a step: 1 is how it was made, 30 frames a second",
                         default=1.0, min=0.01, soft_max=4.0, update=_changed)
    blend: IntProperty(name="Blend", description="Steps spent going over from the pose before", default=4, min=0, max=120, update=_changed)
    face: EnumProperty(name="Face", description="Its face at the current frame. Click for all of them", items=_faces, options={'SKIP_SAVE'},
                       get=_face, set=_set_face)
    face_ease: IntProperty(name="Ease", description="Steps (1/30 s) it takes to go to a face you pick. 0: at once", default=5, min=0, max=126)

    def find(self, uid):
        return next((m.action for m in self.motions if m.uid == uid), None)

    def add(self, action):
        """The number of an action in the menu, putting it there if it isn't."""
        for m in self.motions:
            if m.action == action:
                return m.uid
        m = self.motions.add()
        m.name, m.action, m.uid = action.name, action, self.next_uid
        self.next_uid += 1
        return m.uid


def fill(obj, actions):
    """Give an object the motions made for it."""
    for a in sorted(actions, key=lambda a: a.name):
        obj.sas_motion.add(a)


def fill_from_file(obj):
    """The same for a character loaded before its motions could be keyed."""
    key = obj.get("sas_character")
    if key and not len(obj.sas_motion.motions):
        fill(obj, [a for a in bpy.data.actions if a.get("sas_character") == key])
        if obj.get("sas_base_action") is None:
            stand = next((m.action for m in obj.sas_motion.motions if "stand" in m.action.get("sas_rows", "").split()), None)
            if stand is not None:
                obj["sas_base_action"], obj["sas_base_plays"] = stand, True


def make_room(obj):
    """Take one of the disc's actions off an object: it would play over the strips, and be keyed by mistake."""
    ad = obj.animation_data
    if ad is not None and ad.action is not None and ad.action.get("sas_symbol"):
        ad.action = None


# --------------------------------------------------------------------------
# What plays when
# --------------------------------------------------------------------------

class Play:
    """A motion started at a step, by a key or by a command."""

    __slots__ = ("step", "action", "frames", "speed", "repeat", "blend", "cut", "hold", "command")

    def __init__(self, step, action=None, speed=1.0, repeat=False, blend=0, cut=False, hold=False, command=None):
        self.step, self.action, self.speed, self.repeat, self.blend = step, action, max(speed, 1e-3), repeat, blend
        self.cut, self.hold, self.command = cut, hold, command
        self.frames = motion_frames(action, repeat)


def motion_frames(action, repeat):
    """How many frames the game's motion for an action has."""
    if action is None:
        return 60
    held = action.get("sas_frames")
    if held and not disc_motions.is_changed(action):
        return held
    first, last = compat.action_frame_range(action)
    return max(1, int(round(last - first)) + (0 if repeat else 1))


def loops(action, play):
    """(over and over, hold the end) for a way to play an action."""
    if play == 'AUTO':
        play = 'LOOP' if action is not None and action.use_cyclic else 'HOLD'
    return play == 'LOOP', play == 'HOLD'


def curves(obj):
    """{property: its F-Curve} of the motion keys on an object."""
    out = {}
    for fc in compat.action_fcurves(obj):
        if fc.data_path.startswith("sas_motion."):
            out[fc.data_path[len("sas_motion."):]] = fc
    return out


def picked(m):
    """The number of the motion set on an object."""
    try:
        return int(m.motion or NONE)
    except ValueError:
        return NONE


def is_used(obj):
    """Whether anything of an object's motions is set or keyed."""
    m = getattr(obj, "sas_motion", None)
    return m is not None and len(m.motions) > 0 and (bool(picked(m)) or "motion" in curves(obj))


def keyed(scene, cs, obj):
    """The Plays of an object's own keys."""
    m = obj.sas_motion
    found = curves(obj)
    main = found.get("motion")

    def value(name, frame):
        fc = found.get(name)
        if fc is None:
            return PLAY_ITEMS[_play_index(m)][0] if name == "play" else getattr(m, name)
        v = fc.evaluate(frame)
        return PLAY_ITEMS[max(0, min(len(PLAY_ITEMS) - 1, int(round(v))))][0] if name == "play" else v

    if main is None:
        uid = picked(m)
        starts = [(timeline.step_to_frame(scene, cs, 0), uid)] if uid else []
    else:
        starts = [(k.co.x, int(round(k.co.y))) for k in main.keyframe_points if not main.mute]
    out = {}
    for frame, uid in starts:
        step = max(0, timeline.frame_to_step(scene, cs, frame))
        action = m.find(uid)
        if action is None:
            out[step] = Play(step, cut=True)
            continue
        repeat, hold = loops(action, value("play", frame))
        out[step] = Play(step, action, float(value("speed", frame)), repeat, int(round(value("blend", frame))), True, hold)
    return [out[s] for s in sorted(out)]


def _play_index(m):
    return next(i for i, item in enumerate(PLAY_ITEMS) if item[0] == m.play)


def commanded(cs, actor_name):
    """The Plays of a cutscene's commands for an actor."""
    out = []
    for c in cs.commands:
        if not c.enabled or c.actor != actor_name:
            continue
        if c.type == 'CLEAR_MOTIONS':
            out.append(Play(c.step, cut=True, command=c))
        elif c.type in ('PLAY_ACTION', 'PLAY_MOTION'):
            out.append(Play(c.step, c.action, c.speed, c.flags_repeat, c.blend, command=c))
    return sorted(out, key=lambda p: p.step)


def plays(scene, cs, obj, actor_name=None):
    """All that an object is to play, in the order the script starts it."""
    out = keyed(scene, cs, obj) if obj is not None and len(obj.sas_motion.motions) else []
    if actor_name:
        out += commanded(cs, actor_name)
    out.sort(key=lambda p: p.step)
    return out


class Span:
    """A run of steps that shows one thing: a Play moving on from a frame, one of its frames held, or the way from one
    pose to another."""

    __slots__ = ("kind", "step", "steps", "play", "frame", "before", "before_frame")

    def __init__(self, kind, step, play, frame=0.0, before=None, before_frame=0.0):
        self.kind, self.step, self.steps, self.play, self.frame = kind, step, 0, play, frame
        self.before, self.before_frame = before, before_frame


def follow(events, length):
    """The Spans of a script's motions, a step at a time as the game draws them. Where there is none it stands."""
    spans = []
    queue = []
    previous = None  # (Play, frame) a queued motion blends from
    frame = 0.0
    at = 0
    span = None

    def show(kind, play, shown, before=None, before_frame=0.0):
        nonlocal span
        if span is None or span.kind != kind or span.play is not play or span.step + span.steps != step:
            span = Span(kind, step, play, shown, before, before_frame)
            spans.append(span)
        span.steps += 1

    for step in range(length + 1):
        while at < len(events) and events[at].step <= step:
            e = events[at]
            at += 1
            if e.cut:
                was = None
                if queue:
                    kind, play = queue[0][:2]
                    was = (play, 0.0) if kind == 'WAY' else (play, play.frames - 1.0) if kind == 'HOLD' else (play, frame)
                queue, previous, frame, span = [], None, 0.0, None
                if e.action is None and e.command is None or e.command is not None and e.command.type == 'CLEAR_MOTIONS':
                    continue
                if e.blend:
                    queue.append(('WAY', e, was))
            queue.append(('PLAY', e))
            if e.hold:
                queue.append(('HOLD', e))
        if not queue:
            span = None
            continue
        kind, play = queue[0][:2]
        if kind == 'WAY':
            was = queue[0][2]
            show('BLEND', play, 0.0, *(was or (None, 0.0)))
            frame += 1.0
            if frame >= play.blend:
                queue.pop(0)
                frame = 0.0
        elif kind == 'HOLD':
            show('HOLD', play, play.frames - 1.0)
        elif previous is not None and play.blend and not play.cut:
            show('BLEND', play, 0.0, *previous)
            frame += 1.0
            if frame >= play.blend:
                previous, frame = None, 0.0
        else:
            show('PLAY', play, frame)
            frame += play.speed
            ended = False
            if play.repeat:
                if frame >= play.frames:
                    ended = len(queue) > 1
                    if not ended:
                        frame -= play.frames
            elif frame >= play.frames - 1.0:
                ended = True
            if ended:
                previous = (play, 0.0 if play.repeat else play.frames - 1.0)
                queue.pop(0)
                frame = 0.0
    return spans


# --------------------------------------------------------------------------
# Strips
# --------------------------------------------------------------------------

def _slot(strip, action):
    slots = getattr(action, "slots", None)
    if slots and hasattr(strip, "action_slot"):
        try:
            strip.action_slot = slots[0]
        except (TypeError, AttributeError, RuntimeError):
            pass


def _strip(track, name, action, first, last):
    """A strip from a frame to just before another."""
    strip = track.strips.new(name, int(round(first)), action)
    _slot(strip, action)
    strip.extrapolation = 'NOTHING'
    strip.blend_type = 'REPLACE'
    return strip


def _line(strip, path, points):
    curve = strip.fcurves.find(path)
    while len(curve.keyframe_points):
        curve.keyframe_points.remove(curve.keyframe_points[0], fast=True)
    for frame, value in points:
        curve.keyframe_points.insert(frame, value).interpolation = 'LINEAR'
    curve.update()


def _held(track, name, action, frame, first, last, weights=None):
    """A strip that keeps one frame of an action, by weights if given."""
    strip = _strip(track, name, action, first, last)
    a0, a1 = compat.action_frame_range(action)
    strip.use_animated_time = True
    _line(strip, "strip_time", [(first, min(a0 + frame, a1))])
    if weights is not None:
        strip.use_animated_influence = True
        _line(strip, "influence", weights)
    strip.frame_end = last - GAP
    return strip


def _playing(track, name, play, frame, first, last, fps):
    strip = _strip(track, name, play.action, first, last)
    a0, a1 = compat.action_frame_range(play.action)
    scale = fps / (sa1.EVENT_STEPS_PER_SECOND * play.speed)
    room = last - first - GAP
    whole = play.frames if play.repeat else max(a1 - a0, 1.0)
    strip.action_frame_start = a0 + frame
    if play.repeat and room > whole * scale:
        strip.action_frame_end = a0 + whole
        strip.scale = scale
        strip.repeat = room / (whole * scale)
    else:
        strip.action_frame_end = a0 + frame + room / scale
        strip.scale = scale
    return strip


def _base(track, scene, cs, obj, action, fps):
    """What an object shows between motions: a player stands, anything else keeps its first pose."""
    first = timeline.step_to_frame(scene, cs, 0)
    last = timeline.step_to_frame(scene, cs, cs.length) + 1
    if obj.get("sas_base_plays"):
        play = Play(0, action, action.get("sas_rate", 0.5) * 1.0, True)
        strip = _playing(track, action.name, play, 0.0, first, last, fps)
    else:
        strip = _held(track, action.name, action, 0.0, first, last)
    strip.extrapolation = 'HOLD'


def lay_out(scene, cs, obj, spans):
    """Make the NLA strips that show an object's Spans, in place of those made before. Returns how many."""
    ad = obj.animation_data or obj.animation_data_create()
    for track in list(ad.nla_tracks):
        if track.name.split(".")[0] in (BASE_TRACK, *TRACKS):
            ad.nla_tracks.remove(track)
    base = obj.get("sas_base_action")
    spans = [s for s in spans if s.play.action is not None]
    if base is None and not spans:
        return 0
    fps = timeline.scene_fps(scene)
    if base is not None:
        track = ad.nla_tracks.new()
        track.name = BASE_TRACK
        _base(track, scene, cs, obj, base, fps)
    if not spans:
        return 0
    tracks = []
    for name in TRACKS:
        track = ad.nla_tracks.new()
        track.name = name
        tracks.append(track)
    on = 0
    made = 0
    for s in spans:
        first, last = (timeline.step_to_frame(scene, cs, x) for x in (s.step, s.step + s.steps))
        first, last = round(first), round(last)
        if last <= first:
            continue
        name = "%s %d" % (label(s.play.action), s.step)
        if s.kind == 'BLEND':
            step = (last - first) / s.steps
            up = [(first, 1.0 / (s.play.blend + 1)), (last - step, s.steps / (s.play.blend + 1.0))]
            if s.before is None or s.before.action is None:
                _held(tracks[on], name, s.play.action, 0.0, first, last, up)
            else:
                old, on = on, 1 - on
                down = [(f, 1.0 - w) for f, w in up]
                _held(tracks[old], name + " from", s.before.action, s.before_frame, first, last, down if old else None)
                _held(tracks[on], name + " to", s.play.action, 0.0, first, last, up if on else None)
                made += 1
        elif s.kind == 'HOLD':
            _held(tracks[on], name + " end", s.play.action, s.frame, first, last)
        else:
            _playing(tracks[on], name, s.play, s.frame, first, last, fps)
        made += 1
    return made


class _SceneRange:
    """Stands in for a cutscene where there is none: the scene's own range."""

    def __init__(self, scene):
        self.start_frame = scene.frame_start
        fps = timeline.scene_fps(scene)
        self.length = max(1, int(round((scene.frame_end - scene.frame_start) * sa1.EVENT_STEPS_PER_SECOND / fps)))
        self.commands = ()
        self.actors = ()


def cutscene_of(scene, obj):
    """(the active cutscene or a stand-in for one, the object's actor in it or None)."""
    from . import preview
    cs = preview.active_cutscene(scene)
    if cs is None:
        return _SceneRange(scene), None
    return cs, next((a for a in cs.actors if a.object == obj), None)


def update(scene, cs, obj, actor, force=False):
    """Make an object's strips anew if what they are made of changed. Returns how many there are, or None."""
    events = plays(scene, cs, obj, actor.name if actor is not None else None)
    base = obj.get("sas_base_action")
    m = obj.sas_motion
    if not events and not m.signature:
        if base is None or not force:
            return None
    sign = "|".join([str(cs.start_frame), str(cs.length), "%.4f" % timeline.scene_fps(scene), base.name if base else ""] + [
        "%d %s %d %.4f %d %d %d %d" % (e.step, e.action.name if e.action else "", e.frames, e.speed, e.repeat, e.blend, e.cut, e.hold)
        for e in events])
    if sign == m.signature and not force:
        return None
    m.signature = sign
    return lay_out(scene, cs, obj, follow(events, cs.length))


def update_all(scene, force=False):
    """Bring the strips of all that plays motions up to date. Returns how many were made."""
    made = 0
    for obj in scene.objects:
        m = getattr(obj, "sas_motion", None)
        if m is None or not (len(m.motions) or m.signature):
            continue
        cs, actor = cutscene_of(scene, obj)
        made += update(scene, cs, obj, actor, force) or 0
    return made


# --------------------------------------------------------------------------
# Keeping the strips up to date
# --------------------------------------------------------------------------

def tag():
    """Have the strips looked at soon."""
    if not _dirty["timer"] and not bpy.app.background and not HOLD:
        _dirty["timer"] = True
        bpy.app.timers.register(_late, first_interval=0.05)


def _late():
    _dirty["timer"] = False
    try:
        update_all(bpy.context.scene)
    except (AttributeError, RuntimeError):
        pass  # Blender is busy, such as with a render: the next change asks again
    return None


@bpy.app.handlers.persistent
def _depsgraph_updated(scene, depsgraph):
    if _dirty["timer"] or bpy.app.background or HOLD:
        return
    screen = bpy.context.screen
    if screen is not None and screen.is_animation_playing:
        return
    if depsgraph.id_type_updated('ACTION') or depsgraph.id_type_updated('SCENE'):
        tag()


@bpy.app.handlers.persistent
def _loaded(_path):
    _items.clear()
    for obj in bpy.data.objects:
        if obj.type == 'ARMATURE' and obj.get("sas_character"):
            fill_from_file(obj)


# --------------------------------------------------------------------------
# Operators
# --------------------------------------------------------------------------

def key(obj, uid=None, frame=None, **values):
    """Key a motion on an object at a frame."""
    m = obj.sas_motion
    make_room(obj)
    if uid is not None:
        m.motion = str(uid)
    for name, v in values.items():
        setattr(m, name, v)
    for name in PATHS:
        m.keyframe_insert(name, frame=bpy.context.scene.frame_current if frame is None else frame)
    for name in PATHS:
        curve = curves(obj).get(name)
        if curve is not None:
            for k in curve.keyframe_points:
                k.interpolation = 'CONSTANT'


def _performer(context):
    """The object the motion tools work on: the active one, a mesh's armature, or the active actor's."""
    obj = context.active_object
    if obj is not None and obj.type == 'MESH' and obj.parent is not None and disc_motions.is_rig(obj.parent):
        obj = obj.parent
    if obj is not None and len(obj.sas_motion.motions):
        return obj
    from . import preview
    cs = preview.active_cutscene(context.scene)
    if cs is not None and 0 <= cs.active_actor < len(cs.actors):
        other = cs.actors[cs.active_actor].object
        if other is not None and len(other.sas_motion.motions):
            return other
    return obj


class _Performer:
    @classmethod
    def poll(cls, context):
        obj = _performer(context)
        if obj is None:
            cls.poll_message_set("Select a character")
            return False
        return True


def _choices(_self, context):
    obj = _performer(context)
    return motion_items(obj.sas_motion, context) if obj is not None else []


class SAS_OT_motion_key(_Performer, bpy.types.Operator):
    """Choose a motion for the character to start at the current frame, and key it"""

    bl_idname = "sas.motion_key"
    bl_label = "Key Motion"
    bl_options = {'REGISTER', 'UNDO'}
    bl_property = "motion"

    motion: EnumProperty(name="Motion", items=_choices)

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        obj = _performer(context)
        key(obj, int(self.motion))
        update_all(context.scene)
        action = obj.sas_motion.find(int(self.motion))
        self.report({'INFO'}, "%s: %s at frame %d" % (obj.name, label(action) if action else "None", context.scene.frame_current))
        return {'FINISHED'}


class SAS_OT_motion_key_current(_Performer, bpy.types.Operator):
    """Key the motion as it is set here, with its speed, blend and way to play, at the current frame"""

    bl_idname = "sas.motion_key_current"
    bl_label = "Key As Set"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        key(_performer(context))
        update_all(context.scene)
        return {'FINISHED'}


class SAS_OT_motion_key_remove(_Performer, bpy.types.Operator):
    """Remove the motion key at the current frame"""

    bl_idname = "sas.motion_key_remove"
    bl_label = "Remove Motion Key"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj, frame = _performer(context), context.scene.frame_current
        gone = 0
        for name, fc in curves(obj).items():
            if any(abs(k.co.x - frame) < 0.5 for k in fc.keyframe_points):
                obj.sas_motion.keyframe_delete(name, frame=frame)
                gone += 1
        if not gone:
            self.report({'WARNING'}, "No motion key at frame %d" % frame)
            return {'CANCELLED'}
        update_all(context.scene)
        return {'FINISHED'}


class SAS_OT_motion_key_go(_Performer, bpy.types.Operator):
    """Go to this motion key"""

    bl_idname = "sas.motion_key_go"
    bl_label = "Go To Key"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    frame: IntProperty()

    def execute(self, context):
        context.scene.frame_set(self.frame)
        return {'FINISHED'}


class _HasFace(_Performer):
    @classmethod
    def poll(cls, context):
        obj = _performer(context)
        return obj is not None and obj.type == 'ARMATURE' and bool(mouth.held(obj)["heads"])


class SAS_OT_face_pose(_HasFace, bpy.types.Operator):
    """Give the character the head the game has it talk with, to mix its faces with the sliders below, or its still one back"""

    bl_idname = "sas.face_pose"
    bl_label = "Pose The Face"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = _performer(context)
        mouth.show(obj, None if mouth.is_talking(obj) else (0, 0, 0.0))
        return {'FINISHED'}


class SAS_OT_face_key(_HasFace, bpy.types.Operator):
    """Key the face as it is at the current frame"""

    bl_idname = "sas.face_key"
    bl_label = "Key Face"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        for o in mouth.talkers(_performer(context)):
            keys = o.data.shape_keys
            ad = keys.animation_data
            if ad is not None and ad.action is not None and ad.action.get("sas_preview"):
                del ad.action["sas_preview"]  # it is the user's own from here on
            for b in keys.key_blocks[1:]:
                b.keyframe_insert("value", frame=context.scene.frame_current)
        return {'FINISHED'}


def key_list(obj):
    """[(frame, action or None)] of the motion keys on an object."""
    curve = curves(obj).get("motion")
    m = obj.sas_motion
    return [(int(round(k.co.x)), m.find(int(round(k.co.y)))) for k in curve.keyframe_points] if curve is not None else []


def _actions(_self, _context):
    out = [(a.name, a.name, "", 'ACTION', i) for i, a in enumerate(bpy.data.actions)]
    _items["*actions"] = out
    return out


class SAS_OT_motion_add(_Performer, bpy.types.Operator):
    """Put an action of your own in the character's menu of motions"""

    bl_idname = "sas.motion_add"
    bl_label = "Add Your Action"
    bl_options = {'REGISTER', 'UNDO'}
    bl_property = "action"

    action: EnumProperty(name="Action", items=_actions)

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        obj = _performer(context)
        action = bpy.data.actions.get(self.action)
        if action is None:
            return {'CANCELLED'}
        obj.sas_motion.motion = str(obj.sas_motion.add(action))
        self.report({'INFO'}, "%s can play %s: key it with Key As Set" % (obj.name, action.name))
        return {'FINISHED'}


class SAS_OT_motion_edit(_Performer, bpy.types.Operator):
    """Make a copy of the current motion to change, and have the character's keys play the copy. The game plays it as changed"""

    bl_idname = "sas.motion_edit"
    bl_label = "Edit A Copy"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = _performer(context)
        m = obj.sas_motion
        uid = picked(m)
        source = m.find(uid)
        if source is None:
            self.report({'WARNING'}, "Choose a motion first")
            return {'CANCELLED'}
        copy = source.copy()
        copy.name = "%s edit" % label(source)
        for k in ("sas_symbol", "sas_sum", "sas_frames", "sas_rows"):
            if k in copy:
                del copy[k]
        copy.use_fake_user = True
        new = m.add(copy)
        main = curves(obj).get("motion")
        if main is None:
            m.motion = str(new)
        else:
            for k in main.keyframe_points:
                if int(round(k.co.y)) == uid:
                    k.co.y = new
            main.update()
        update_all(context.scene, True)
        # open it on the armature, to be posed over the strips
        self.report({'INFO'}, "The keys now play %s. Open it in the Action Editor to change it" % copy.name)
        return {'FINISHED'}


classes = (
    SAS_Motion,
    SAS_ObjectMotions,
    SAS_OT_motion_key,
    SAS_OT_motion_key_current,
    SAS_OT_motion_key_remove,
    SAS_OT_motion_key_go,
    SAS_OT_face_pose,
    SAS_OT_face_key,
    SAS_OT_motion_add,
    SAS_OT_motion_edit,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.sas_motion = PointerProperty(type=SAS_ObjectMotions)
    bpy.app.handlers.depsgraph_update_post.append(_depsgraph_updated)
    bpy.app.handlers.load_post.append(_loaded)


def unregister():
    bpy.app.handlers.load_post.remove(_loaded)
    bpy.app.handlers.depsgraph_update_post.remove(_depsgraph_updated)
    if bpy.app.timers.is_registered(_late):
        bpy.app.timers.unregister(_late)
    del bpy.types.Object.sas_motion
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
