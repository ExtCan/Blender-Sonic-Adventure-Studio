# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender animation as the game's own motions: the way back from build.make_action.

An armature SAS made keeps which bone is which node of the game's model. Its
pose, whatever makes it (keys, constraints, a changed copy of one of the
game's motions), can then be written as an NJS_MOTION for that model.
"""

import json
import struct

import bpy
import numpy as np
from mathutils import Matrix

from ..core import compat
from . import build, ninja

RIG = "sas_rig"  # on the armature's data

#: how far a motion written may be from the pose it was taken from: SA units, 65536ths of a turn, and a scale
TOLERANCE = {'pos': 0.01, 'ang': 60.0, 'scl': 0.002}
BITS = (('pos', ninja.MTYPE_POS), ('ang', ninja.MTYPE_ANG), ('scl', ninja.MTYPE_SCL))


# --------------------------------------------------------------------------
# Which bone is which node
# --------------------------------------------------------------------------

class Model:
    """One of the game's model trees on an armature."""

    __slots__ = ("address", "symbol", "bones", "parents", "flags", "pos", "ang", "scl")

    @property
    def root(self):
        return self.bones[0]


def remember(armature, variants, offset, symbols=None):
    """Note the models of a new armature on its data."""
    symbols = symbols or {}
    armature.data[RIG] = json.dumps({
        "offset": offset,
        "models": [{
            "address": v.address, "symbol": symbols.get(v.address, ""), "bones": v.bones,
            "parents": [-1 if n.parent is None else n.parent.index for n in v.nodes], "flags": [n.flags for n in v.nodes],
            "pos": [list(n.pos) for n in v.nodes], "ang": [list(n.ang) for n in v.nodes], "scl": [list(n.scl) for n in v.nodes],
        } for v in variants]}, separators=(",", ":"))


class Rig:
    """An armature from the disc, as the game's models."""

    def __init__(self, armature, library=None):
        self.scale = armature.get("sas_scale", 1.0)
        raw = armature.data.get(RIG)
        if raw is None:
            raw = self._look_up(armature, library)
        held = json.loads(raw)
        self.offset = held["offset"]
        self.models = []
        bones = armature.data.bones
        for m in held["models"]:
            if not all(b in bones for b in m["bones"]):
                continue  # its bones were renamed or taken away
            out = Model()
            for k in Model.__slots__:
                setattr(out, k, m[k])
            self.models.append(out)
        if not self.models:
            raise ValueError("%s no longer has the bones of the game's model" % armature.name)

    @staticmethod
    def _look_up(armature, library):
        """The same for an armature of an SAS that didn't note it."""
        from . import characters
        key = armature.get("sas_character")
        if library is None or not key:
            raise ValueError("%s isn't one of the disc's characters" % armature.name)
        char = library.character(key)
        variants = characters.label_variants(char)
        for v, names in zip(variants, build.bone_names(variants, char.node_names)):
            v.bones = names
        remember(armature, variants, characters.draw_height(key), object_symbols(library))
        return armature.data[RIG]


def object_symbols(library):
    """{address: name} of the models the disc's tables name."""
    out = {}
    for table in library.info["symbols"].values():
        for name, address in table.items():
            if name.endswith("_object"):
                out.setdefault(address & ninja.ADDRESS_MASK, name)
    return out


def is_rig(obj):
    return obj is not None and obj.type == 'ARMATURE' and (RIG in obj.data or bool(obj.get("sas_character")))


# --------------------------------------------------------------------------
# Taking poses
# --------------------------------------------------------------------------

class Poses:
    """The armature's pose at steps, every bone's matrix in the armature's space."""

    def __init__(self, armature):
        self.name = armature.name
        self.index = {b.name: i for i, b in enumerate(armature.data.bones)}
        self.taken = {}

    def take(self, step, depsgraph):
        obj = bpy.data.objects[self.name].evaluated_get(depsgraph)
        bones = obj.pose.bones
        self.taken[step] = np.array([bones[n].matrix for n in self.index], np.float64)

    def __len__(self):
        return len(self.taken)

    def shown(self, rig, step):
        """The index of the model the armature shows at a step: its actions scale the others away."""
        m = self.taken[step]
        size = [float(np.abs(m[self.index[model.root]][:3, :3]).max()) for model in rig.models]
        best = max(range(len(size)), key=lambda i: size[i])
        return 0 if size[0] >= 0.05 and size[0] >= size[best] * 0.5 else best


def motion_of(rig, model, poses, picked, symbol, frames=None, at=None):
    """The poses of steps picked, as a Motion of a model, a frame each (or at the frames of at)."""
    m = np.stack([poses.taken[i] for i in picked])[:, [poses.index[b] for b in model.bones]]
    count = len(picked)
    at = np.arange(count, dtype=np.float64) if at is None else np.asarray(at, np.float64)
    turn = build.TO_BLENDER
    tracks = []
    for n in range(len(model.bones)):
        parent = model.parents[n]
        local = m[:, n] if parent < 0 else np.linalg.pinv(m[:, parent]) @ m[:, n]
        flat = turn.T @ local[:, :3, :3] @ turn
        size = np.sqrt((flat ** 2).sum(1))
        flat = flat / np.maximum(size, 1e-9)[:, None, :]
        pos = local[:, :3, 3] @ turn / rig.scale
        if parent < 0:
            pos = pos - np.array([0.0, rig.offset, 0.0])
        order = 'ZXY' if model.flags[n] & ninja.EVAL_ZXY_ANG else 'XYZ'
        ang = np.empty((count, 3))
        last = None
        for i in range(count):
            r = Matrix(flat[i].tolist())
            last = r.to_euler(order, last) if last is not None else r.to_euler(order)
            ang[i] = last
        # the turn that is nearest to the model's own, so that a still node needs no keys
        ang = np.round(ang * (32768.0 / np.pi))
        own = np.asarray(model.ang[n], np.float64)
        ang += np.round((own - ang[0]) / 65536.0) * 65536.0
        tracks.append({'pos': (at, pos), 'ang': (at, ang), 'scl': (at, size)})
    out = Motion(symbol, int(frames if frames is not None else at[-1] + 1))
    out.set_tracks(model, tracks)
    return out


# --------------------------------------------------------------------------
# Motions
# --------------------------------------------------------------------------

def thin(at, values, tolerance):
    """The keys (n,) and (n, 3) that a line between them can't stand for: first and last always stay."""
    n = len(at)
    if n < 3:
        return at, values
    keep = np.zeros(n, bool)
    keep[[0, n - 1]] = True
    spans = [(0, n - 1)]
    while spans:
        a, b = spans.pop()
        if b - a < 2:
            continue
        t = ((at[a + 1:b] - at[a]) / (at[b] - at[a]))[:, None]
        off = np.abs(values[a + 1:b] - (values[a] + (values[b] - values[a]) * t)).max(1)
        worst = int(off.argmax())
        if off[worst] > tolerance:
            worst += a + 1
            keep[worst] = True
            spans += [(a, worst), (worst, b)]
    return at[keep], values[keep]


class Motion:
    """A motion to give the game: the keys of each node that has any."""

    def __init__(self, symbol, frames):
        self.symbol = symbol
        self.frames = max(1, frames)
        self.tracks = []  # [{'pos'|'ang'|'scl': (frames, values)}] of the nodes that have a record
        self.kind = 0

    def set_tracks(self, model, tracks):
        """tracks is a {factor: (frames, values)} for each node of the model."""
        self.tracks, self.kind = [], ninja.MTYPE_POS | ninja.MTYPE_ANG
        for n, track in enumerate(tracks):
            if model.flags[n] & ninja.EVAL_SKIP:
                continue
            own = {'pos': model.pos[n], 'ang': model.ang[n], 'scl': model.scl[n]}
            out = {}
            for key, bit in BITS:
                if key not in track:
                    continue
                at, values = track[key]
                tolerance = TOLERANCE[key]
                if np.abs(values - values[0]).max() <= tolerance:
                    at, values = at[:1] * 0.0, values[:1]
                    if np.abs(values[0] - own[key]).max() <= tolerance:
                        continue
                at, values = thin(at, values, tolerance)
                out[key] = (at, values)
                self.kind |= bit
            self.tracks.append(out)

    @classmethod
    def copy(cls, symbol, motion, nodes):
        """One of the disc's motions, for where the game doesn't have it."""
        out = cls(symbol, motion.frames)
        out.kind = motion.type & (ninja.MTYPE_POS | ninja.MTYPE_ANG | ninja.MTYPE_SCL)
        out.tracks = [motion.tracks[n.index] for n in nodes if not n.flags & ninja.EVAL_SKIP]
        return out

    @property
    def factors(self):
        return [key for key, bit in BITS if self.kind & bit]

    @property
    def size(self):
        """In bytes, in the game's memory."""
        keys = sum(len(at) for t in self.tracks for at, _v in t.values())
        return keys * 16 + len(self.tracks) * 8 * len(self.factors) + 12

    def pack(self, put):
        """Write it with put(bytes), which returns the address. Returns the NJS_MOTION's."""
        records = []
        order = self.factors
        for t in self.tracks:
            where, count = [], []
            for key in order:
                if key not in t:
                    where.append(0)
                    count.append(0)
                    continue
                at, values = t[key]
                raw = np.zeros(len(at), [("frame", "<u4"), ("key", "<i4" if key == 'ang' else "<f4", (3,))])
                raw["frame"], raw["key"] = np.round(at), np.round(values) if key == 'ang' else values
                where.append(put(raw.tobytes()))
                count.append(len(at))
            records.append(struct.pack("<%dI" % (2 * len(order)), *where, *count))
        return put(struct.pack("<IIHH", put(b"".join(records)), self.frames, self.kind, len(order)))

    def c(self, number):
        """It in C, its keys first."""
        out, records = [], []
        base = self.symbol[:-len("_motion")] if self.symbol.endswith("_motion") else self.symbol
        order = self.factors
        n = 0
        for t in self.tracks:
            where, count = [], []
            for key in order:
                if key not in t:
                    where.append("NULL")
                    count.append("0")
                    continue
                at, values = t[key]
                name = "%s_keys_%d" % (base, n)
                n += 1
                out.append("static NJS_MKEY_%s %s[%d] = {" % ("A" if key == 'ang' else "F", name, len(at)))
                for f, v in zip(at, values):
                    parts = ["%d" % round(x) for x in v] if key == 'ang' else [number(float(x)) for x in v]
                    out.append("    {%d, {%s}}," % (round(f), ", ".join(parts)))
                out.append("};")
                where.append(name)
                count.append("%d" % len(at))
            records.append("    {{%s}, {%s}}," % (", ".join(where), ", ".join(count)))
        out.append("static NJS_MDATA%d %s_data[%d] = {" % (len(order), base, len(self.tracks)))
        out += records
        out.append("};")
        kind = " | ".join(n for n, bit in (("NJD_MTYPE_POS_0", ninja.MTYPE_POS), ("NJD_MTYPE_ANG_1", ninja.MTYPE_ANG),
                                           ("NJD_MTYPE_SCL_2", ninja.MTYPE_SCL)) if self.kind & bit)
        out.append("static NJS_MOTION %s = {" % self.symbol)
        out.append("    %s_data, %d," % (base, self.frames))
        out.append("    %s, %d," % (kind, len(order)))
        out.append("};")
        return out


# --------------------------------------------------------------------------
# Actions of the disc, and changed ones
# --------------------------------------------------------------------------

def is_changed(action):
    """Whether one of the disc's actions was edited since SAS made it."""
    was = action.get(build.SUM)
    return was is not None and was != build.add_up(action)


def is_original(action):
    return action is not None and bool(action.get("sas_symbol")) and not is_changed(action)


def keys_bones(obj):
    """Whether an object's own action, on top of its motions, keys bones."""
    ad = obj.animation_data if obj is not None else None
    if ad is None or ad.action is None or ad.action.get("sas_symbol"):
        return False
    return any(fc.data_path.startswith("pose.bones[") for fc in compat.action_fcurves(obj))


def take_action(context, armature, action, loop):
    """The pose of each frame of an action played by itself, constraints and all. Returns (Poses, its frames)."""
    first, last = compat.action_frame_range(action)
    count = max(1, int(round(last - first)) + (0 if loop else 1))
    poses = Poses(armature)
    ad = armature.animation_data or armature.animation_data_create()
    scene = context.scene
    before = scene.frame_current, scene.frame_subframe
    kept = ad.action, getattr(ad, "action_slot", None), ad.use_nla
    try:
        ad.use_nla = False
        ad.action = action
        if hasattr(ad, "action_slot") and len(action.slots):
            ad.action_slot = action.slots[0]
        for i in range(count):
            f = first + i
            whole = int(np.floor(f))
            scene.frame_set(whole, subframe=f - whole)
            poses.take(i, context.evaluated_depsgraph_get())
    finally:
        ad.use_nla = kept[2]
        ad.action = kept[0]
        if kept[0] is not None and kept[1] is not None:
            ad.action_slot = kept[1]
        scene.frame_set(before[0], subframe=before[1])
    return poses, count
