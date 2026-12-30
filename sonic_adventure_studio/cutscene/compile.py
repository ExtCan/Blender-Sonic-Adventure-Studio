# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn a cutscene into a timed list of SA1 event operations.

The result (Compiled) is what the C exporter writes and what the JSON
exporter saves. It is built by sampling the scene once per step, so any
animation, constraint, rig or driver ends up in the script as it plays.
"""

import json
import math

import bpy
from mathutils import Matrix, Vector

from ..core import compat, sa1
from ..disc import characters, mouth
from ..disc import motions as disc_motions
from ..disc.gdi import DiscError
from ..disc.library import tables
from . import calls, motions, timeline
from .props import MOUTH_TYPES

#: steps a voice takes to start and to be known to be over
VOICE_LAG = 2

# priorities inside one step: setup first, then motion, then text and sound
PRIO_SPAWN = 0
PRIO_SETUP = 1
PRIO_CAMERA = 2
PRIO_MOVE = 3
PRIO_MOTION = 4
PRIO_COMMAND = 5
PRIO_KILL = 9


class Op:
    __slots__ = ("step", "prio", "order", "kind", "args")

    def __init__(self, step, prio, kind, order=0, **args):
        self.step = int(step)
        self.prio = prio
        self.order = order
        self.kind = kind
        self.args = args

    def to_dict(self):
        out = {"step": self.step, "kind": self.kind}
        for k, v in self.args.items():
            if isinstance(v, Vector):
                v = [round(c, 5) for c in v]
            elif isinstance(v, (tuple, list)):
                v = [round(c, 5) if isinstance(c, float) else c for c in v]
            elif isinstance(v, (TaskRef, ModelRef)):
                v = str(v)
            out[k] = v
        return out


class Compiled:
    def __init__(self, cs):
        self.event = cs.event_name()
        self.cs_name = cs.name
        self.description = cs.description
        self.length = cs.length
        self.ops = []
        self.paths = {}       # symbol -> [(ang8 x, y, z, Vector pos)]
        self.faces = {}       # symbol -> [(steps, shape)], mouth scripts that hold a face
        self.motions = {}     # symbol -> disc.motions.Motion, for what the game doesn't have as it is
        self.made = {}        # what each of those was made of -> (its symbol, the model it is for)
        self.lead = "SONIC"   # who player 0 is: the only one whose own motions are in the game's memory
        self.messages = []    # [5-tuple of strings]
        self.externs = {}     # symbol -> C type
        self.functions = {}   # symbol -> prototype
        self.slots = []       # static struct task * variables
        self.new_players = []
        self.addresses = {}   # symbol -> its address in the disc's files, for the game's own run in Blender
        self.files = {}       # the other files of the disc that its models are in -> where the game loads each
        self.disc_event = ""  # the event of the disc whose models it uses
        self.lengths = {}     # voice -> the steps it takes
        self.lead_in = cs.lead_in
        self.imported = cs.source_path.lower().endswith(".c")
        self.uses = set()
        self.warnings = []
        self.needs = []       # what the game must be like for the script to work there
        self.textures = [(t.name, t.texlist) for t in cs.textures if t.name]
        self.addresses.update((t.texlist.lstrip("&"), t.address) for t in cs.textures if t.address)
        self.declarations = ""
        self.locals = []
        self.settings = {
            "take_control": cs.take_control,
            "reset_player": cs.reset_player,
            "sound_bank": cs.sound_bank,
            "sound_slots": cs.sound_slots,
        }

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def need(self, text):
        if text not in self.needs:
            self.needs.append(text)

    def add(self, op):
        op.order = len(self.ops)
        self.ops.append(op)
        return op

    def sorted_ops(self):
        return sorted(self.ops, key=lambda o: (o.step, o.prio, o.order))

    def message_index(self, texts):
        key = tuple(texts)
        for i, m in enumerate(self.messages):
            if m == key:
                return i
        self.messages.append(key)
        return len(self.messages) - 1


# --------------------------------------------------------------------------
# Sampling
# --------------------------------------------------------------------------

class Samples:
    """World matrices of objects and the scene camera, at every step."""

    def __init__(self):
        self.matrices = {}   # name -> [Matrix per step]
        self.poses = {}      # name -> disc.motions.Poses, at the steps someone wants
        self.camera = []     # [(name, matrix, hfov)] per step

    def matrix(self, name, step):
        seq = self.matrices.get(name)
        if not seq:
            return None
        return seq[max(0, min(step, len(seq) - 1))]


def sample_scene(context, cs, objects, want_camera, progress=True, want_poses=None):
    """want_poses is {armature: steps} to take whole poses at."""
    scene = context.scene
    wm = context.window_manager
    samples = Samples()
    names = [o.name for o in objects if o is not None]
    for n in names:
        samples.matrices[n] = []
    want_poses = want_poses or {}
    for o in want_poses:
        samples.poses[o.name] = disc_motions.Poses(o)
    frame_before = scene.frame_current
    sub_before = scene.frame_subframe
    cam_before = scene.camera
    total = cs.length + 1
    if progress:
        wm.progress_begin(0, total)
    try:
        for step in range(total):
            timeline.set_step(scene, cs, step)
            for n in names:
                obj = scene.objects.get(n) or bpy.data.objects.get(n)
                samples.matrices[n].append(obj.matrix_world.copy() if obj else Matrix.Identity(4))
            for o, steps in want_poses.items():
                if step in steps:
                    samples.poses[o.name].take(step, context.evaluated_depsgraph_get())
            if want_camera:
                cam = _shot_camera(scene, cs)
                if cam is not None and cam.type == 'CAMERA':
                    samples.camera.append((cam.name, cam.matrix_world.copy(), sa1.horizontal_fov(cam.data, scene)))
                else:
                    samples.camera.append(None)
            if progress and step % 20 == 0:
                wm.progress_update(step)
    finally:
        if progress:
            wm.progress_end()
        scene.camera = cam_before
        scene.frame_set(frame_before, subframe=sub_before)
    return samples


def _shot_camera(scene, cs):
    if cs.camera_source == 'OBJECT':
        return cs.camera_object
    if cs.camera_source == 'MARKERS':
        return scene.camera
    return None


# --------------------------------------------------------------------------
# Camera
# --------------------------------------------------------------------------

def _camera_ops(compiled, cs, samples, scene, scale):
    cams = samples.camera
    if not cams or all(c is None for c in cams):
        if cs.camera_source != 'NONE':
            compiled.warn("No camera to export: set a scene camera or pick a camera object")
        return
    n = len(cams)
    pos = []
    ang = []
    fov = []
    for c in cams:
        if c is None:
            pos.append(None)
            ang.append(None)
            fov.append(None)
            continue
        _name, m, hfov = c
        p, a = sa1.camera_matrix_to_sa(m, scale)
        pos.append(p)
        ang.append(a)
        fov.append(hfov * sa1.ANGLE_TURN / sa1.TAU)

    # shots: runs of steps with the same camera and no jump
    shots = []
    start = None
    for i in range(n):
        if cams[i] is None:
            if start is not None:
                shots.append((start, i - 1))
                start = None
            continue
        if start is None:
            start = i
            continue
        cut = cams[i][0] != cams[i - 1][0]
        if not cut:
            jump = (pos[i] - pos[i - 1]).length
            prev_jump = (pos[i - 1] - pos[i - 2]).length if i - 2 >= start else 0.0
            if jump > 20.0 and jump > 8.0 * max(prev_jump, 0.5):
                cut = True
        if cut:
            shots.append((start, i - 1))
            start = i
    if start is not None:
        shots.append((start, n - 1))

    pos_tol = max(cs.camera_tolerance, 0.001)
    last_fov = None
    for lo, hi in shots:
        p = pos[lo:hi + 1]
        a = timeline.unwrap_angles(ang[lo:hi + 1])
        f = fov[lo:hi + 1]
        length = hi - lo
        compiled.add(Op(lo, timeline_prio(), "camera_pos", ease='LINEAR', steps=0, pos=p[0]))
        compiled.add(Op(lo, timeline_prio(), "camera_ang", ease='LINEAR', steps=0, ang=_wrap3(a[0])))
        if cs.camera_fov and (last_fov is None or abs(f[0] - last_fov) > 8):
            compiled.add(Op(lo, timeline_prio(), "camera_fov", ease='LINEAR', steps=1, fov=int(round(f[0]))))
            last_fov = f[0]
        if length <= 0:
            continue
        if cs.camera_sample == 'KEYS':
            breaks = _key_breaks(scene, cs, cams[lo][0], lo, hi)
            merge = False
        else:
            every = max(1, cs.camera_every)
            breaks = list(range(0, length, every)) + [length]
            merge = True
        breaks = sorted(set(b for b in breaks if 0 <= b <= length) | {0, length})
        moves = timeline.fit_moves(p, a, breaks, pos_tol, 0.35, merge=merge)
        for s0, s1, ease in moves:
            steps = s1 - s0
            moved = (p[s1] - p[s0]).length > pos_tol * 0.5
            turned = any(abs(timeline.ang_delta(x, y)) > 2 for x, y in zip(a[s0], a[s1]))
            if moved:
                compiled.add(Op(lo + s0, timeline_prio(), "camera_pos", ease=ease, steps=steps, pos=p[s1]))
            if turned:
                compiled.add(Op(lo + s0, timeline_prio(), "camera_ang", ease=ease, steps=steps, ang=_wrap3(a[s1])))
        if cs.camera_fov:
            fbreaks = sorted(set([0, length] + [b for b in breaks if 0 <= b <= length]))
            for s0, s1, ease in timeline.fit_scalar(f, fbreaks, 8.0):
                if abs(f[s1] - f[s0]) > 8:
                    compiled.add(Op(lo + s0, timeline_prio(), "camera_fov", ease=ease, steps=max(1, s1 - s0),
                                    fov=int(round(f[s1]))))
                    last_fov = f[s1]


def timeline_prio():
    return PRIO_CAMERA


def _wrap3(a):
    return tuple(int(round(x)) & 0xFFFF for x in a)


def _key_breaks(scene, cs, cam_name, lo, hi):
    cam = bpy.data.objects.get(cam_name)
    frames = set()
    obj = cam
    while obj is not None:
        frames.update(compat.keyframe_frames(obj))
        obj = obj.parent
    if cam is not None and cam.data is not None:
        frames.update(compat.keyframe_frames(cam.data))
    out = []
    for fr in frames:
        s = timeline.frame_to_step(scene, cs, fr)
        if lo <= s <= hi:
            out.append(s - lo)
    return out


# --------------------------------------------------------------------------
# Actors
# --------------------------------------------------------------------------

class TaskRef:
    """Whom an operation is for: a player by number, or the task in one of the event's slots."""

    __slots__ = ("player", "slot")

    def __init__(self, player=None, slot=None):
        self.player, self.slot = player, slot

    def __str__(self):
        return self.slot if self.player is None else "event_get_player(%d)" % self.player


def task_ref(compiled, actor):
    if actor.kind in sa1.PLAYER_KINDS:
        return TaskRef(player=actor.player_index)
    return TaskRef(slot=actor.symbol(compiled.event))


def actor_angles(actor, matrix):
    """The task angles (as the task holds them) for an actor's object."""
    if actor.kind in sa1.PLAYER_KINDS:
        return (0, sa1.heading_from_matrix(matrix, actor.forward_axis), 0)
    return sa1.actor_matrix_to_task_angles(matrix)


def _forward_fix(actor):
    """Rotation that turns an SA1 player model (facing local -X) so it faces
    the actor's forward axis: object matrix @ fix is the model's matrix."""
    f = sa1.FORWARD_AXES.get(actor.forward_axis, sa1.FORWARD_AXES['-X'])
    return Matrix.Rotation(math.atan2(f.y, f.x) - math.pi, 4, 'Z')


def _bring_textures(compiled, key):
    """The event loads the textures of a character who isn't the one the game is played with."""
    spec = tables()["characters"].get(key)
    if spec is None or compiled.imported:
        return
    if key == 'SUPER_SONIC':
        # that stage has his textures loaded, too
        compiled.need("Super Sonic's model and aura are in B_CHAOS7.PRS, which the game only has in memory in the last "
                      "boss's stage (STAGE_CHAOS7): play the exported script there")
        return
    if key == compiled.lead:
        return
    if key == 'TIKAL':
        compiled.need("Tikal's model is in TIKAL_PROG.PRS, which the game only has in memory in the past and in the last "
                      "boss's stage (STAGE_PAST, STAGE_CHAOS7): play the exported script there")
    texlist = spec["prefix"] + "_texlist"
    if not any(t.lstrip("&") == texlist for _n, t in compiled.textures):
        compiled.textures.append((spec["pvm"], texlist))


def _actor_ops(compiled, cs, actor, samples, scene, scale):
    obj = actor.object
    expr = task_ref(compiled, actor)
    spawn, end = life(cs, actor)
    m0 = samples.matrix(obj.name, spawn) if obj is not None else Matrix.Identity(4)
    p0 = sa1.to_sa(m0.translation, scale)
    a0 = actor_angles(actor, m0)
    kind = actor.kind
    if kind == 'ACTOR':
        compiled.slots.append(actor.symbol(compiled.event))
        compiled.add(Op(spawn, PRIO_SPAWN, "place_actor", slot=expr.slot, pos=p0, ang=a0))
    elif kind == 'TASK':
        compiled.slots.append(actor.symbol(compiled.event))
        if actor.custom_spawn:
            return
        if not actor.create_symbol:
            compiled.warn("Actor %s is a Task without a create function" % actor.name)
            return
        compiled.functions[actor.create_symbol] = "struct task *%s(void);" % actor.create_symbol
        compiled.add(Op(spawn, PRIO_SPAWN, "place_task", slot=expr.slot, create=actor.create_symbol, pos=p0, ang=a0))
    elif kind == 'NEW_PLAYER':
        step_fn = sa1.CHARACTER_BY_KEY.get(actor.character, sa1.CHARACTERS[0])[2]
        compiled.functions[step_fn] = "void %s(struct task *task);" % step_fn
        compiled.new_players.append(actor.player_index)
        compiled.add(Op(spawn, PRIO_SPAWN, "create_player", player=actor.player_index, step_fn=step_fn,
                        pos=p0, ang=a0))
    elif actor.transform_export != 'NONE':
        compiled.add(Op(spawn, PRIO_SETUP, "set_pos", task=expr, pos=p0))
        compiled.add(Op(spawn, PRIO_SETUP, "set_ang", task=expr, ang=a0))
    if kind == 'SUPER':
        compiled.uses.add("super")
        if not compiled.imported:
            compiled.add(Op(spawn, PRIO_SETUP, "clear_motions", task=expr))
        compiled.add(Op(spawn, PRIO_SETUP, "go_super", player=actor.player_index))
    elif kind in sa1.PLAYER_KINDS and actor.character == 'SUPER_SONIC':
        # he is Sonic until the game turns him super, which it can from the step after his first
        compiled.uses.add("super")
        compiled.add(Op(spawn + 1, PRIO_SETUP, "go_super", player=actor.player_index))
    ours = obj is not None and obj.get("sas_character")
    if kind in ('NEW_PLAYER', 'SUPER') or kind == 'PLAYER' and actor.player_index == 0 or kind == 'ACTOR' and ours:
        _bring_textures(compiled, actor.character_key())
    if kind == 'ACTOR' and ours:
        # a character's model hangs from its middle, and its armature stands on its feet
        lift = characters.draw_height(obj["sas_character"])
        compiled.add(Op(spawn, PRIO_SETUP, "set_offset", task=expr, offset=(0.0, lift, 0.0)))
    if actor.ground != 'DEFAULT':
        compiled.add(Op(spawn, PRIO_SETUP, "set_flags", task=expr, ground=actor.ground))
    if kind in ('ACTOR', 'TASK') and actor.shadow > 0.0:
        compiled.add(Op(spawn, PRIO_SETUP, "set_shadow", task=expr, size=actor.shadow))

    mode = actor.transform_export
    if obj is not None and mode in ('KEYS', 'MOVE', 'RUN'):
        keys = []
        o = obj
        while o is not None:
            keys += compat.keyframe_frames(o)
            o = o.parent
        steps = sorted(set(s for s in (timeline.frame_to_step(scene, cs, f) for f in keys) if spawn <= s <= end))
        if spawn not in steps:
            steps.insert(0, spawn)
        if mode == 'KEYS':
            for s in steps[1:]:
                m = samples.matrix(obj.name, s)
                compiled.add(Op(s, PRIO_MOVE, "set_pos", task=expr, pos=sa1.to_sa(m.translation, scale)))
                compiled.add(Op(s, PRIO_MOVE, "set_ang", task=expr, ang=actor_angles(actor, m)))
        elif mode == 'MOVE':
            for s0, s1 in zip(steps, steps[1:]):
                ma, mb = samples.matrix(obj.name, s0), samples.matrix(obj.name, s1)
                pa, pb = sa1.to_sa(ma.translation, scale), sa1.to_sa(mb.translation, scale)
                aa, ab = actor_angles(actor, ma), actor_angles(actor, mb)
                if any(abs(timeline.ang_delta(x, y)) > 16 for x, y in zip(aa, ab)):
                    compiled.add(Op(s0, PRIO_MOVE, "move_turn", task=expr, pos=pa, to=pb, ang=aa, to_ang=ab,
                                    steps=s1 - s0))
                elif (pb - pa).length > 1e-3:
                    compiled.add(Op(s0, PRIO_MOVE, "move", task=expr, pos=pa, to=pb, steps=s1 - s0))
            compiled.uses.add("move")
        else:
            if kind not in sa1.PLAYER_KINDS:
                compiled.warn("Actor %s: Run Between Keys works on players only" % actor.name)
            for s0, s1 in zip(steps, steps[1:]):
                mb = samples.matrix(obj.name, s1)
                compiled.add(Op(s0, PRIO_MOVE, "run_to", task=expr, pos=sa1.to_sa(mb.translation, scale)))
    elif obj is not None and mode == 'PATH':
        pts = []
        fix = _forward_fix(actor) if kind in sa1.PLAYER_KINDS else Matrix.Identity(4)
        for s in range(spawn, end + 1):
            m = samples.matrix(obj.name, s)
            ang8 = sa1.object_matrix_to_sa_angles8(m @ fix)
            pts.append((ang8[0], ang8[1], ang8[2], sa1.to_sa(m.translation, scale)))
        # a path that ends leaves the task where it stopped: drop the still tail
        while len(pts) > 2 and pts[-1][:3] == pts[-2][:3] and (pts[-1][3] - pts[-2][3]).length < 1e-4:
            pts.pop()
        if len(pts) >= 2:
            sym = "%s_path" % actor.symbol(compiled.event)
            compiled.paths[sym] = pts
            compiled.add(Op(spawn, PRIO_MOVE, "play_path", task=expr, path=sym, speed=actor.path_speed))

    if actor.despawn_step >= 0 and actor.despawn_step <= cs.length:
        if kind in ('ACTOR', 'TASK'):
            compiled.add(Op(actor.despawn_step, PRIO_KILL, "kill_task", slot=expr.slot))
        elif kind == 'NEW_PLAYER':
            compiled.add(Op(actor.despawn_step, PRIO_KILL, "kill_player", player=actor.player_index))


# --------------------------------------------------------------------------
# Motions
# --------------------------------------------------------------------------

class ModelRef:
    """One of the game's models, for a motion of SAS's making: by name, or through an action that has it."""

    __slots__ = ("address", "text", "symbol")

    def __init__(self, address, text, symbol):
        self.address, self.text, self.symbol = address, text, symbol

    def __str__(self):
        return self.text


class Actor:
    """What compiling needs to know of an actor that plays motions."""

    __slots__ = ("actor", "object", "rig", "bake", "plays", "wanted")


def _model_ref(compiled, model, actions):
    """model's NJS_OBJECT in C."""
    if model.symbol:
        compiled.externs[model.symbol] = "NJS_OBJECT"
        return ModelRef(model.address, "&" + model.symbol, model.symbol)
    # a model without a name of its own: one of the game's actions points at it
    for a in actions:
        if a.get("sas_symbol") and a.get("sas_model") == "%08x" % model.address:
            compiled.externs[a["sas_symbol"]] = "NJS_ACTION"
            return ModelRef(model.address, a["sas_symbol"] + ".object", "")
    return ModelRef(model.address, "(NJS_OBJECT *)0x%08x" % (model.address | 0x80000000), "")


def is_loaded(compiled, action):
    """Whether the game has one of the disc's motions in memory while the event plays."""
    key = action.get("sas_character")
    if not key:
        return True  # the event's own
    specs = tables()["characters"]
    where = action.get("sas_file") or specs[key]["motions"] or specs[key]["image"]
    return where not in {s["motions"] for s in specs.values()} or where == specs.get(compiled.lead, {}).get("motions")


def _add_motion(compiled, motion, key, model):
    compiled.motions[motion.symbol] = motion
    compiled.made[key] = (motion.symbol, model)
    return compiled.made[key]


def _symbol(compiled, name):
    base = "%s_%s_motion" % (compiled.event, sa1.c_identifier(name.lower(), "actor"))
    out, n = base, 1
    while out in compiled.motions:
        n += 1
        out = "%s_%d_motion" % (base[:-len("_motion")], n)
    return out


def _own_motion(context, compiled, info, action, repeat, library, frames=None):
    """(symbol, model) of a motion SAS writes for an action the game doesn't have as it is, or None. frames picks some."""
    rig, obj = info.rig, info.object
    if rig is None:
        return None
    key = (obj.name, action.name, repeat, frames)
    if key in compiled.made:
        return compiled.made[key]
    name = "%s_%s" % (info.actor.name, motions.label(action))
    if disc_motions.is_original(action) and frames is None and library is not None and action.get("sas_character"):
        char = library.character(action["sas_character"])
        a = next((a for a in char.actions if a.symbol == action["sas_symbol"]), None)
        model = next((m for m in rig.models if a is not None and m.address == a.object), None)
        if model is not None:
            motion = disc_motions.Motion.copy(_symbol(compiled, name), a.motion, char.trees[a.object])
            return _add_motion(compiled, motion, key, model)
    poses, count = disc_motions.take_action(context, obj, action, repeat)
    picked = range(count) if frames is None else [min(f, count - 1) for f in frames]
    shown = rig.models[poses.shown(rig, picked[0])]
    motion = disc_motions.motion_of(rig, shown, poses, picked, _symbol(compiled, name))
    return _add_motion(compiled, motion, key, shown)


def _play_op(context, compiled, info, play, prio, library, texlist="", symbol="", blend=0):
    """Have the game play an action, by its name if the game has it as it is."""
    actor, action = info.actor, play.action
    expr = task_ref(compiled, actor)
    tex = texlist or actor.default_texlist()
    compiled.externs[tex] = "NJS_TEXLIST"
    own = None
    if action is not None and (disc_motions.is_changed(action) or not action.get("sas_symbol") and not symbol
                               or action.get("sas_symbol") and not is_loaded(compiled, action)):
        own = _own_motion(context, compiled, info, action, play.repeat, library)
        if own is None and action.get("sas_symbol") and not is_loaded(compiled, action):
            compiled.warn("%s: %s isn't in the game's memory while %s is the player" % (
                actor.name, action.name, sa1.CHARACTER_BY_KEY[compiled.lead][1]))
    if own is not None:
        _play_own(compiled, info, play.step, prio, own, tex, play.speed, play.repeat, blend)
        return
    name = symbol or (action.get("sas_symbol", sa1.c_identifier(action.name)) if action is not None else "")
    if not name:
        compiled.warn("Step %d: Play Action without an action symbol" % play.step)
        return
    compiled.externs[name] = "NJS_ACTION"
    compiled.add(Op(play.step, prio, "play_action", task=expr, action=name, texlist=tex, speed=play.speed,
                    repeat=play.repeat, blend=blend))


def _play_own(compiled, info, step, prio, own, tex, speed, repeat, blend=0):
    symbol, model = own
    ref = _model_ref(compiled, model, [m.action for m in info.object.sas_motion.motions if m.action is not None])
    compiled.add(Op(step, prio, "play_motion", task=task_ref(compiled, info.actor), model=ref, motion=symbol, texlist=tex,
                    speed=speed, repeat=repeat, blend=blend))


def _read_actor(context, compiled, cs, actor, library):
    """What an actor plays, and the steps its pose is wanted at."""
    info = Actor()
    info.actor, info.object, info.rig, info.bake, info.plays, info.wanted = actor, actor.object, None, False, [], set()
    obj = actor.object
    if actor.create_symbol and actor.create_address:
        compiled.addresses[actor.create_symbol] = actor.create_address
    if obj is None:
        return info
    event = obj.get("sas_event")
    if event:
        if compiled.disc_event and compiled.disc_event != event:
            compiled.warn("%s is from %s and another actor from %s: the game holds one event's models at a time" % (
                actor.name, event.upper(), compiled.disc_event.upper()))
        compiled.disc_event = compiled.disc_event or event
        compiled.files.update(obj.get("sas_files") or {})
        for name, address in (obj.get("sas_addresses") or {}).items():
            compiled.addresses[name] = address
    if disc_motions.is_rig(obj):
        try:
            info.rig = disc_motions.Rig(obj, library)
        except (ValueError, DiscError) as exc:
            compiled.warn(str(exc))
    if info.rig is not None:
        info.bake = actor.pose_export == 'BAKE' or actor.pose_export == 'AUTO' and disc_motions.keys_bones(obj)
    if len(obj.sas_motion.motions):
        motions.make_room(obj)
    motions.update(context.scene, cs, obj, actor, info.bake)
    info.plays = motions.keyed(context.scene, cs, obj) if len(obj.sas_motion.motions) else []
    # it appears in the middle of what it plays by then, and has nothing to play once it is gone
    first, last = life(cs, actor)
    early = [p for p in info.plays if p.step < first]
    info.plays = [p for p in info.plays if first <= p.step and (p.step < last or last == cs.length)]
    if early and not any(p.step == first for p in info.plays):
        early[-1].step = first
        info.plays.insert(0, early[-1])
    if info.bake:
        spawn, end = life(cs, actor)
        info.wanted = set(range(spawn, end + 1))
    elif info.rig is not None:
        for p in info.plays:
            if p.blend and p.action is not None:
                info.wanted.update((p.step, min(p.step + p.blend, cs.length)))
    return info


def life(cs, actor):
    """The steps an actor is there for: its first and its last."""
    end = cs.length if actor.despawn_step < 0 else min(actor.despawn_step, cs.length)
    if actor.kind in ('PLAYER', 'NEW_PLAYER'):
        form = next((a for a in cs.actors if a.kind == 'SUPER' and a.player_index == actor.player_index), None)
        if form is not None:
            end = min(end, form.spawn_step)
    return max(0, actor.spawn_step), end


def _motion_ops(context, compiled, cs, info, samples, library):
    """An actor's motion keys, or its pose baked whole, as calls."""
    actor, rig = info.actor, info.rig
    tex = actor.default_texlist()
    expr = task_ref(compiled, actor)
    if info.bake:
        _bake_ops(compiled, cs, info, samples, tex)
        return
    base = info.object.get("sas_base_action") if info.object is not None else None

    def stand(step):
        """What it does with nothing to play. The game has a new player stand by itself, but only with the motions of
        the character it is played with in memory."""
        if (actor.kind in ('NEW_PLAYER', 'SUPER') and rig is not None and base is not None
                and not is_loaded(compiled, base)):
            _play_op(context, compiled, info, motions.Play(step, base, 1.0, True), PRIO_MOTION, library)

    spawn = life(cs, actor)[0]
    if not motions.commanded(cs, actor.name) and not any(p.step <= spawn for p in info.plays):
        stand(spawn)
    for p in info.plays:
        compiled.add(Op(p.step, PRIO_MOTION, "clear_motions", task=expr))
        if p.action is None:
            stand(p.step)
            continue
        way = p.blend if rig is not None and p.step + p.blend <= cs.length else 0
        if way:
            # the game blends only from a motion that ran out: go over by a motion made of the two poses
            poses = samples.poses[info.object.name]
            model = rig.models[poses.shown(rig, p.step + way)]
            if poses.shown(rig, p.step) == poses.shown(rig, p.step + way):
                motion = disc_motions.motion_of(rig, model, poses, (p.step, p.step + way), _symbol(compiled, actor.name + "_way"),
                                                way + 1, (0, way))
                own = _add_motion(compiled, motion, (info.object.name, "way", p.step), model)
                compiled.externs[tex] = "NJS_TEXLIST"
                _play_own(compiled, info, p.step, PRIO_MOTION, own, tex, 1.0, False)
        _play_op(context, compiled, info, p, PRIO_MOTION, library)
        if p.hold and rig is not None:
            own = _own_motion(context, compiled, info, p.action, False, library, (p.frames - 1,))
            _play_own(compiled, info, p.step, PRIO_MOTION, own, tex, 1.0, True)
        elif not p.repeat:
            stand(p.step)
    if actor.kind == 'ACTOR' and rig is not None and base is not None and not info.plays and not motions.commanded(cs, actor.name):
        # an actor that plays nothing isn't drawn
        _play_op(context, compiled, info, motions.Play(max(0, actor.spawn_step), base, 1.0, True), PRIO_MOTION, library)


def _bake_ops(compiled, cs, info, samples, tex):
    """The armature's pose at every step, as one motion for each model it shows."""
    rig, actor = info.rig, info.actor
    poses = samples.poses[info.object.name]
    spawn, end = life(cs, actor)
    compiled.externs[tex] = "NJS_TEXLIST"
    compiled.add(Op(spawn, PRIO_MOTION, "clear_motions", task=task_ref(compiled, actor)))
    first = spawn
    size = 0
    while first <= end:
        shown = poses.shown(rig, first)
        last = first
        while last + 1 <= end and poses.shown(rig, last + 1) == shown:
            last += 1
        # a motion is over a frame before its last: that one is the next model's first step, or a pose more
        picked = list(range(first, last + 1)) + [last]
        motion = disc_motions.motion_of(rig, rig.models[shown], poses, picked, _symbol(compiled, actor.name))
        size += motion.size
        own = _add_motion(compiled, motion, (info.object.name, "bake", first), rig.models[shown])
        _play_own(compiled, info, spawn, PRIO_MOTION, own, tex, 1.0, False)
        first = last + 1
    motion = disc_motions.motion_of(rig, rig.models[shown], poses, [end], _symbol(compiled, actor.name + "_end"))
    own = _add_motion(compiled, motion, (info.object.name, "bake end"), rig.models[shown])
    _play_own(compiled, info, spawn, PRIO_MOTION, own, tex, 1.0, True)
    if size > 150000:
        compiled.warn("%s's baked poses take %d KB of the 288 KB the game has for an event" % (actor.name, size // 1024))


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def _point(cmd, samples, scale, step, which="vec"):
    if cmd.use_object and cmd.target_object is not None:
        m = samples.matrix(cmd.target_object.name, step)
        if m is not None:
            return sa1.to_sa(m.translation, scale)
        return sa1.to_sa(cmd.target_object.matrix_world.translation, scale)
    return sa1.to_sa(Vector(getattr(cmd, which)), scale)


def _mouth_orders(cs, cmd):
    """The commands for the same mouth before and after one, or None for each."""
    own = sorted((c for c in cs.commands if c.enabled and c.actor == cmd.actor and c.type in MOUTH_TYPES), key=lambda c: c.step)
    at = own.index(cmd)
    return own[at - 1] if at else None, own[at + 1] if at + 1 < len(own) else None


#: steps a face is held for past the cutscene's end, for a script that takes longer than planned
FACE_ROOM = 900


def _face_op(compiled, cs, cmd, actor, expr):
    rig = mouth.held(actor.object)
    if not rig["heads"]:
        if actor.object is not None and actor.object.get("sas_character"):
            compiled.warn("%s has no talking head on the disc, so no faces to pick" % actor.name)
            return
    elif cmd.ivalue >= rig["shapes"]:
        compiled.warn("Step %d: %s has no face %d" % (cmd.step, actor.name, cmd.ivalue))
        return
    after = _mouth_orders(cs, cmd)[1]
    until = after.step if after is not None else compiled.length
    keys = mouth.face_keys(cmd.ivalue, cmd.duration, until - cmd.step + FACE_ROOM)
    name = next((n for n, k in compiled.faces.items() if k == keys), None)
    if name is None:
        name = "%s_face_%d" % (compiled.event, len(compiled.faces) + 1)
        compiled.faces[name] = keys
    compiled.uses.add("face")
    compiled.add(Op(cmd.step, PRIO_COMMAND, "face", task=expr, keys=name, once=cmd.duration <= 0, shape=cmd.ivalue, steps=cmd.duration))


def _command_ops(context, compiled, cs, cmd, samples, scale, actors, library):
    # commands keep their list order inside a step: they all share one priority
    P = PRIO_COMMAND
    t = cmd.type
    s = cmd.step
    actor = cs.actor(cmd.actor) if cmd.actor else None
    if t in ('SET_POS', 'SET_ANG', 'MOVE', 'RUN_TO', 'TURN_TO', 'PLAY_ACTION', 'PLAY_MOTION', 'CLEAR_MOTIONS',
             'LOOK_AT', 'LOOK_ACTOR', 'LOOK_CLEAR', *MOUTH_TYPES, 'SET_GROUND', 'SET_SHADOW',
             'CAMERA_LOOK_ACTOR', 'CAMERA_FOLLOW') and actor is None:
        compiled.warn("Step %d: %s needs an actor" % (s, t))
        return
    expr = task_ref(compiled, actor) if actor is not None else None
    if t == 'CAMERA_POS':
        compiled.add(Op(s, P, "camera_pos", ease=cmd.ease, steps=cmd.duration, pos=_point(cmd, samples, scale, s)))
    elif t == 'CAMERA_ANG':
        if cmd.use_object and cmd.target_object is not None:
            m = samples.matrix(cmd.target_object.name, s)
            _p, ang = sa1.camera_matrix_to_sa(m, scale)
        else:
            ang = tuple(sa1.rad_to_ang(a) for a in cmd.sa_angles)
        compiled.add(Op(s, P, "camera_ang", ease=cmd.ease, steps=cmd.duration, ang=ang))
    elif t == 'CAMERA_FOV':
        compiled.add(Op(s, P, "camera_fov", ease=cmd.ease, steps=max(1, cmd.duration),
                        fov=sa1.rad_to_ang(cmd.fov)))
    elif t == 'CAMERA_LOOK_AT':
        compiled.add(Op(s, P, "camera_look_at", ease=cmd.ease, steps=cmd.duration,
                        pos=_point(cmd, samples, scale, s), roll=sa1.rad_to_ang(cmd.roll)))
    elif t == 'CAMERA_LOOK_ACTOR':
        compiled.add(Op(s, P, "camera_look_task", ease=cmd.ease, steps=cmd.duration, task=expr,
                        offset=tuple(cmd.offset), roll=sa1.rad_to_ang(cmd.roll)))
    elif t == 'CAMERA_LOOK_CLEAR':
        compiled.add(Op(s, P, "camera_look_clear"))
    elif t == 'CAMERA_FOLLOW':
        compiled.add(Op(s, P, "camera_follow", task=expr, mode=cmd.follow_mode))
    elif t == 'CAMERA_FOLLOW_CLEAR':
        compiled.add(Op(s, P, "camera_follow_clear"))
    elif t == 'SET_POS':
        compiled.add(Op(s, P, "set_pos", task=expr, pos=_point(cmd, samples, scale, s)))
    elif t == 'SET_ANG':
        if cmd.use_object and cmd.target_object is not None:
            ang = actor_angles(actor, samples.matrix(cmd.target_object.name, s))
        else:
            ang = tuple(sa1.rad_to_ang(a) for a in cmd.sa_angles)
        compiled.add(Op(s, P, "set_ang", task=expr, ang=ang))
    elif t == 'MOVE':
        frm = _point(cmd, samples, scale, s)
        to = sa1.to_sa(Vector(cmd.vec2), scale)
        if cmd.use_object and cmd.target_object is not None:
            to = _point(cmd, samples, scale, s + cmd.duration)
            obj = actor.object
            frm = sa1.to_sa(samples.matrix(obj.name, s).translation, scale) if obj is not None else frm
        compiled.add(Op(s, P, "move", task=expr, pos=frm, to=to, steps=max(1, cmd.duration)))
        compiled.uses.add("move")
    elif t == 'RUN_TO':
        compiled.add(Op(s, P, "run_to", task=expr, pos=_point(cmd, samples, scale, s)))
    elif t == 'TURN_TO':
        compiled.add(Op(s, P, "turn_to", task=expr, ang=sa1.rad_to_ang(cmd.sa_angles[1])))
    elif t == 'PLAY_ACTION':
        info = actors[actor.name]
        if not info.bake:
            _play_op(context, compiled, info, motions.Play(s, cmd.action, cmd.speed, cmd.flags_repeat, command=cmd), P, library,
                     cmd.texlist, cmd.symbol, cmd.blend)
    elif t == 'PLAY_MOTION':
        if actors[actor.name].bake:
            return
        if not cmd.symbol or not cmd.symbol2:
            compiled.warn("Step %d: Play Motion needs a model and a motion symbol" % s)
            return
        tex = cmd.texlist or actor.default_texlist()
        compiled.externs[cmd.symbol] = "NJS_MOTION"
        compiled.externs[cmd.symbol2] = "NJS_OBJECT"
        compiled.externs[tex] = "NJS_TEXLIST"
        compiled.add(Op(s, P, "play_motion", task=expr, model=cmd.symbol2, motion=cmd.symbol, texlist=tex,
                        speed=cmd.speed, repeat=cmd.flags_repeat, blend=cmd.blend))
    elif t == 'CLEAR_MOTIONS':
        if actors[actor.name].bake:
            return
        compiled.add(Op(s, P, "clear_motions", task=expr))
    elif t == 'LOOK_AT':
        compiled.add(Op(s, P, "look_at", task=expr, pos=_point(cmd, samples, scale, s)))
    elif t == 'LOOK_ACTOR':
        target = cs.actor(cmd.target_actor)
        if target is None:
            compiled.warn("Step %d: Look At Actor needs a target" % s)
            return
        compiled.add(Op(s, P, "look_task", task=expr, target=task_ref(compiled, target), offset=tuple(cmd.offset)))
    elif t == 'LOOK_CLEAR':
        compiled.add(Op(s, P, "look_clear", task=expr))
    elif t == 'FACE':
        _face_op(compiled, cs, cmd, actor, expr)
    elif t == 'TALK_START':
        before = _mouth_orders(cs, cmd)[0]
        if before is not None and before.type == 'FACE':
            compiled.add(Op(s, P, "face", task=expr, keys=None, once=False))
            compiled.uses.add("face")
        if cmd.text_symbol:
            compiled.add(Op(s, P, "talk_start", task=expr, symbol=cmd.text_symbol))
        else:
            compiled.add(Op(s, P, "talk_start", task=expr, text=cmd.mouth or "A"))
    elif t == 'TALK_STOP':
        compiled.add(Op(s, P, "talk_stop", task=expr))
    elif t == 'SET_GROUND':
        compiled.add(Op(s, P, "set_flags", task=expr, ground=cmd.ground))
    elif t == 'SET_SHADOW':
        compiled.add(Op(s, P, "set_shadow", task=expr, size=cmd.fvalue))
    elif t == 'MESSAGE':
        if cmd.text_symbol:
            compiled.add(Op(s, P, "message", symbol=cmd.text_symbol))
        else:
            texts = [sa1.message_text(cmd.text_for(l), cmd.align) for l in sa1.TEXT_LANGUAGES]
            if not any(texts):
                compiled.warn("Step %d: empty message" % s)
                return
            idx = compiled.message_index(texts)
            compiled.add(Op(s, P, "message", index=idx))
        end = calls.closes_at(cs, cmd)
        if end is not None:
            compiled.add(Op(end, P, "message_close"))
    elif t == 'MESSAGE_CLOSE':
        compiled.add(Op(s, P, "message_close"))
    elif t == 'VOICE':
        compiled.add(Op(s, P, "voice", voice=cmd.ivalue, after=cmd.after_voice))
        if cmd.ivalue not in compiled.lengths and library is not None:
            steps = voice_steps(library, cmd.ivalue, cs.voice_language)
            if steps:
                compiled.lengths[cmd.ivalue] = steps
            else:
                compiled.warn("Step %d: the disc has no voice %d" % (s, cmd.ivalue))
    elif t == 'SOUND':
        compiled.add(Op(s, P, "sound", se=cmd.ivalue, volume=cmd.ivalue2, pan=cmd.ivalue3, pitch=cmd.ivalue4))
    elif t == 'SOUND_START':
        compiled.add(Op(s, P, "sound_start", slot=cmd.ivalue3, se=cmd.ivalue, steps=max(1, cmd.duration or 1800)))
    elif t == 'SOUND_VOLUME':
        compiled.add(Op(s, P, "sound_volume", slot=cmd.ivalue3, volume=cmd.ivalue2, steps=max(1, cmd.duration)))
    elif t == 'SOUND_STOP':
        compiled.add(Op(s, P, "sound_stop", slot=cmd.ivalue3))
    elif t == 'MUSIC':
        compiled.add(Op(s, P, "music", music=cmd.music))
        compiled.uses.add("music")
    elif t == 'FADE':
        compiled.uses.add("fade")
        c = tuple(cmd.color)
        d = max(0, cmd.duration)
        if cmd.fade_mode == 'CLEAR':
            compiled.add(Op(s, P, "fade_kill"))
        elif cmd.fade_mode == 'IN':
            # alpha climbs 1/d a step from 0, and holds at 1
            compiled.add(Op(s, P, "fade", steps=d, direction=1 if d else 0, alpha=0.0 if d else 1.0, color=c))
        elif cmd.fade_mode == 'OUT':
            compiled.add(Op(s, P, "fade", steps=d, direction=-1 if d else 0, alpha=1.0 if d else 0.0, color=c))
        else:
            compiled.add(Op(s, P, "fade", steps=0, direction=0, alpha=1.0, color=c))
    elif t == 'WAIT':
        compiled.add(Op(s, P, "wait", steps=max(0, cmd.duration)))
    elif t == 'COMMENT':
        compiled.add(Op(s, P, "comment", text=cmd.note or cmd.code))
    elif t == 'CUSTOM':
        lines = []
        if cmd.code:
            lines.append(cmd.code)
        if cmd.text_block is not None:
            lines += cmd.text_block.as_string().splitlines()
        compiled.add(Op(s, P, "custom", lines=lines, holds=cmd.duration, command=command_index(cs, cmd)))


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def command_index(cs, cmd):
    return next(i for i, c in enumerate(cs.commands) if c == cmd)


def voice_steps(library, number, language="english"):
    """How many steps a voice keeps event_voice_wait waiting, or 0 when the disc has none by that number."""
    seconds = library.voice_seconds(number, language)
    return 0 if seconds is None else math.ceil(seconds * sa1.EVENT_STEPS_PER_SECOND) + VOICE_LAG


def _disc(context):
    from ..disc import ops as disc_ops
    try:
        return disc_ops.get_library(context)
    except DiscError:
        return None


def compile_cutscene(context, cs, progress=True, library=None):
    """library is the disc's, for motions the game needs a copy of. By default the one SAS is set to."""
    scene = context.scene
    scale = scene.sas.unit_scale
    compiled = Compiled(cs)
    if cs.disc_names:
        names = json.loads(cs.disc_names)
        compiled.disc_event = names.get("event", "")
        compiled.files.update(names.get("files", {}))
    if cs.declarations is not None:
        compiled.declarations = cs.declarations.as_string()
    compiled.locals = [d.strip() + ";" for d in cs.local_declarations.split(";") if d.strip()]

    names = set()
    for a in cs.actors:
        ident = sa1.c_identifier(a.name, "actor")
        if ident in names:
            compiled.warn("Two actors are named %s" % ident)
        names.add(ident)
        if a.object is None and a.transform_export != 'NONE':
            compiled.warn("Actor %s has no object" % a.name)

    library = library or _disc(context)
    lead = next((a for a in cs.actors if a.kind == 'PLAYER' and a.player_index == 0), None)
    if lead is not None:
        compiled.lead = lead.character
    actors = {a.name: _read_actor(context, compiled, cs, a, library) for a in cs.actors}

    objects = {a.object for a in cs.actors if a.object is not None}
    for cmd in cs.commands:
        if cmd.enabled and cmd.use_object and cmd.target_object is not None:
            objects.add(cmd.target_object)
    want_camera = cs.camera_source != 'NONE'
    samples = sample_scene(context, cs, list(objects), want_camera, progress,
                           {i.object: i.wanted for i in actors.values() if i.wanted})

    if want_camera:
        _camera_ops(compiled, cs, samples, scene, scale)
    for a in cs.actors:
        _actor_ops(compiled, cs, a, samples, scene, scale)
        _motion_ops(context, compiled, cs, actors[a.name], samples, library)
    for cmd in cs.commands:
        if cmd.enabled and cmd.step <= cs.length:
            _command_ops(context, compiled, cs, cmd, samples, scale, actors, library)
    return compiled
