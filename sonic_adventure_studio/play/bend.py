# SPDX-License-Identifier: GPL-3.0-or-later
"""Parts the game bends point by point: Tails' tails and hair, Sonic's quills and toes.

For these the game gives a node another model, whose points it works out
anew at each step. SAS moves the same points of its own mesh there, with a
shape key.
"""

import json

import bpy
import numpy as np

from ..disc import build, mouth, ninja

PARTS = build.PARTS
KEY = "Bent"
#: how many shapes a take may keep of one mesh, and how far off they may be, in SA units
MOST_SHAPES, NEAR = 32, 0.01


def parts_of(obj):
    raw = obj.get(PARTS) if obj.type == 'MESH' else None
    return json.loads(raw) if raw else None


def _edges(model):
    return {(min(i, j), max(i, j)) for f in model.faces for i, j in zip(f[0], f[0][1:] + f[0][:1])}


class Bends:
    """What a tree's nodes draw in place of their own models."""

    def __init__(self, session, armature, nodes, models, names):
        self.session = session
        self.models = models
        self.slots = np.array([(n.address & 0x3FFFFFF) + 4 >> 2 for n in nodes])
        self.first = self._now()
        self.swapped = {}  # model -> (node, whether it is the node's own mesh in another shape)
        self.mesh = None
        root = nodes[0].address & ninja.ADDRESS_MASK
        for obj in armature.children:
            held = parts_of(obj)
            if held is not None and held["tree"] == root:
                self.mesh = obj.name
                self.parts = {int(k): (v[0], v[1], np.array(v[2], np.int64)) for k, v in held["parts"].items()}
                for k, v in held["parts"].items():
                    # the game may have given a node another model already
                    self.first[int(k)] = v[3] | 0x80000000
                break
        if self.mesh is None:
            return
        self.rest = [np.array(armature.data.bones[n].matrix_local, np.float64) for n in names]
        self.scale = build.variant_scale(armature)

    def _now(self):
        return np.frombuffer(self.session.ram, "<u4")[self.slots]  # a copy: the memory goes when the session ends

    def notice(self, memory, skip):
        """Look for nodes with other models. Returns {model: node} of the new ones."""
        now = self._now()
        out = {}
        for node in np.nonzero((now ^ self.first) & ninja.ADDRESS_MASK)[0].tolist():
            model = int(now[node]) & ninja.ADDRESS_MASK
            if not model or model in self.swapped or model in skip:
                continue
            self.swapped[model] = node, self._same(memory, model, int(self.first[node]) & ninja.ADDRESS_MASK, node)
            out[model] = node
        return out

    def _same(self, memory, model, own, node):
        if self.mesh is None or node not in self.parts:
            return False
        try:
            a, b = ninja.read_model(memory, model), ninja.read_model(memory, own)
        except (ninja.NinjaError, ValueError, IndexError):
            return False
        first, end, _shared = self.parts[node]
        if a is None or b is None or not len(a.points) == len(b.points) == end - first:
            return False
        # some are cut into other strips of triangles, with the same points
        ea, eb = _edges(a), _edges(b)
        return len(ea & eb) >= 0.8 * max(len(ea), len(eb))

    def taken(self, node):
        """Whether SAS shows what a node draws itself, so that nothing else has to."""
        return any(n == node and same for n, same in self.swapped.values())

    def points(self, model):
        """Where a bent part's points are, as its mesh has them, or None for a part drawn in place of the mesh's."""
        node, same = self.swapped[model]
        if not same:
            return None
        s = self.session
        at, _normals, count = s.get("3I", model | 0x80000000)
        p = np.frombuffer(s.read(at, 12 * count), "<f4").reshape(-1, 3).astype(np.float64)
        rest = self.rest[node]
        return ((p @ build.TO_BLENDER.T * self.scale) @ rest[:3, :3].T + rest[:3, 3]).astype(np.float32)

    def places(self, bent, base):
        """All of the mesh's points, with those of bent parts moved. bent is {node: points or None}."""
        out = base.copy()
        for node, points in bent.items():
            if node not in self.parts:
                continue
            first, end, shared = self.parts[node]
            if points is None:
                out[first:end] = base[first:end].mean(0)
                continue
            kept = out[first:end][shared].copy()  # points of a joint go with the bones of both its sides
            out[first:end] = points
            out[first:end][shared] = kept
        return out


# --------------------------------------------------------------------------
# On the mesh, while the game runs
# --------------------------------------------------------------------------

def _basis(obj):
    keys = obj.data.shape_keys
    if keys is None:
        obj.shape_key_add(name="Basis", from_mix=False)
        keys = obj.data.shape_keys
    co = np.empty(len(obj.data.vertices) * 3, np.float32)
    keys.reference_key.data.foreach_get("co", co)
    return co.reshape(-1, 3)


def show(bends, bent):
    """Shape a tree's mesh as the game has it at a step."""
    obj = bpy.data.objects.get(bends.mesh) if bends.mesh else None
    if obj is None:
        return
    keys = obj.data.shape_keys
    block = keys.key_blocks.get(KEY) if keys is not None else None
    if not bent:
        if block is not None and block.value:
            block.value = 0.0
        return
    base = _basis(obj)
    if block is None:
        block = obj.shape_key_add(name=KEY, from_mix=False)
    block.data.foreach_set("co", bends.places(bent, base).ravel())
    block.value = 1.0
    obj.data.update_tag()


class Faces:
    """The shape keys of an armature's meshes as they were. Their actions are off while the game has them."""

    def __init__(self, armature):
        self.held = []
        for obj in armature.children:
            keys = obj.data.shape_keys if obj.type == 'MESH' else None
            row = {"object": obj.name, "keys": keys is not None, "values": {}, "action": None, "slot": None}
            if keys is not None:
                row["values"] = {b.name: b.value for b in keys.key_blocks}
                ad = keys.animation_data
                if ad is not None and ad.action is not None:
                    row["action"], row["slot"] = ad.action.name, getattr(ad, "action_slot_handle", None)
                    ad.action = None
            if obj.type == 'MESH':
                self.held.append(row)

    def put_back(self):
        for row in self.held:
            obj = bpy.data.objects.get(row["object"])
            keys = obj.data.shape_keys if obj is not None else None
            if keys is None:
                continue
            if not row["keys"]:
                obj.shape_key_clear()
                continue
            block = keys.key_blocks.get(KEY)
            if block is not None and KEY not in row["values"]:
                obj.shape_key_remove(block)
            for name, value in row["values"].items():
                if name in keys.key_blocks:
                    keys.key_blocks[name].value = value
            action = bpy.data.actions.get(row["action"]) if row["action"] else None
            if action is not None:
                keys.animation_data.action = action
                slot = next((s for s in getattr(action, "slots", ()) if s.handle == row["slot"]), None)
                if slot is not None:
                    keys.animation_data.action_slot = slot


# --------------------------------------------------------------------------
# As keys
# --------------------------------------------------------------------------

def bake(bends, obj, rows, frames, name, bag_for):
    """Keep how a mesh bends as shape keys with keyframes. rows are {node: points} of each frame.

    The game bends a part in a few ways at once. The shapes kept are those
    few, found from all of its steps."""
    if not any(rows):
        return 0
    base = _basis(obj)
    return bake_places(obj, [bends.places(r, base) if r else base for r in rows], frames, name, bag_for, bends.scale)


def bake_places(obj, rows, frames, name, bag_for, scale):
    """The same for any mesh. rows are all of its points on each frame."""
    base = _basis(obj).astype(np.float64)
    flat = np.array([(r - base).ravel() for r in rows], np.float64)
    moved = np.abs(flat).max(0) > 1e-6
    if not moved.any():
        return 0
    u, s, vt = np.linalg.svd(flat[:, moved], full_matrices=False)
    count = 0
    most = min(MOST_SHAPES, int((s > s[0] * 1e-6).sum()))
    left = flat[:, moved].copy()
    while count < most and np.abs(left).max() > NEAR * scale:
        left -= np.outer(u[:, count] * s[count], vt[count])
        count += 1
    if not count:
        return 0
    bag = bag_for(obj.data.shape_keys, "%s %s" % (name, obj.name))
    for i in range(count):
        size = float(np.abs(u[:, i]).max())
        shape = np.zeros(base.size)
        shape[moved] = vt[i] * s[i] * size
        block = obj.shape_key_add(name="%s %02d" % (KEY, i + 1), from_mix=False)
        block.slider_min, block.slider_max = -1.0, 1.0
        block.data.foreach_set("co", (base.ravel() + shape).astype(np.float32))
        build.key_curve(bag, 'key_blocks["%s"].value' % block.name, 0, frames, u[:, i] / size)
    return count
