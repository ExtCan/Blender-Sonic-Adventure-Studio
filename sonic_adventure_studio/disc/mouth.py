# SPDX-License-Identifier: GPL-3.0-or-later
"""The heads that characters talk with.

While a character talks, the game draws another head in place of the still
one, and has its points go from one of its mouth shapes to the next. SAS gives
the character that head as a mesh of its own, with the shapes as shape keys.
"""

import json
import random

import numpy as np

from . import ninja

HEADS = "sas_heads"  # on the armature: what puppets need to know the game's heads by
TALK = "sas_talk"    # on a mesh: 'HEAD' for one that talks, 'BODY' for one with a still head
SILENT, TALKING = "Silent", "Talking"
SCRIPTS = 31
#: a character's names in the game's program start with these
PREFIXES = {"tails": ("tails", "tails_fly")}


def shape_name(number):
    return "Mouth %02d" % number


class Head:
    """A talking head: the tree it goes in, that tree's nodes it takes the place of, its own nodes and its shapes."""

    __slots__ = ("tree", "still", "nodes", "same", "shapes", "count")


def read(memory, symbols, prefix, trees):
    """The Heads of a character. symbols are the disc's names in the file its model is in."""
    out = []
    for start in PREFIXES.get(prefix, (prefix,)):
        names = (start + "_head", prefix + "_head_blend", prefix + "_mouth_shapes")
        if any(n not in symbols for n in names):
            continue
        still, blend, shapes = (symbols[n] & ninja.ADDRESS_MASK for n in names)
        for address, nodes in trees.items():
            index = {n.address & ninja.ADDRESS_MASK: n.index for n in nodes}
            if still in index:
                break
        else:
            continue
        h = Head()
        h.tree = address
        own = ninja.read_tree(memory, still)
        h.still = [index[n.address & ninja.ADDRESS_MASK] for n in own]
        h.nodes = ninja.read_tree(memory, blend)
        # which of its nodes lie as those they replace, and so move with their bones
        h.same = [i < len(own) and bool(np.allclose(n.pos, own[i].pos)) and tuple(n.ang) == tuple(own[i].ang)
                  for i, n in enumerate(h.nodes)]
        h.shapes = {}
        data = memory.u32(shapes)
        h.count = 0
        for i, n in enumerate(h.nodes):
            keys, _normals, count, _ = memory.unpack("<4I", data + 16 * i)
            if not keys or n.model is None:
                continue
            size = len(n.model.points)
            h.shapes[i] = np.array([memory.array("<f4", memory.u32(keys + 8 * k + 4), 3 * size).reshape(-1, 3)
                                    for k in range(count)], np.float64)
            h.count = max(h.count, count)
        if h.count:
            out.append(h)
    return out


def _ranges(nodes):
    """{node index: (first, end)} of the points build.make_mesh gives each node."""
    out, at = {}, 0
    for n in nodes:
        if n.model is None or n.flags & ninja.EVAL_HIDE:
            continue
        out[n.index] = at, at + len(n.model.points)
        at += len(n.model.points)
    return out


def _key(obj, name, places):
    block = obj.shape_key_add(name=name, from_mix=False)
    if places is not None:
        block.data.foreach_set("co", np.asarray(places, np.float32).ravel())
    block.value = 0.0
    return block


def _places(obj):
    co = np.empty(len(obj.data.vertices) * 3, np.float32)
    obj.data.vertices.foreach_get("co", co)
    return co.reshape(-1, 3).astype(np.float64)


def add(heads, variants, bodies, images, materials, armature, collection, name, scripts):
    """Give a character its talking heads. bodies are the meshes of variants, scripts
    the game's mouth scripts. Returns the meshes made."""
    from . import build  # needs Blender, unlike the rest
    made, noted = [], []
    scale = build.variant_scale(armature)
    for h in heads:
        v, body = next(((v, b) for v, b in zip(variants, bodies) if v.address == h.tree), (None, None))
        if v is None or body is None:
            continue
        t = build.Variant()
        t.address, t.label, t.nodes = h.nodes[0].address & ninja.ADDRESS_MASK, "", h.nodes
        t.bones, t.rest = [], []
        for i, n in enumerate(h.nodes):
            if h.same[i] or n.parent is None and i == 0:
                t.bones.append(v.bones[h.still[i]])
                t.rest.append(v.rest[h.still[i]])
                continue
            w = ninja.local_matrix(n.pos, n.ang, (1.0, 1.0, 1.0), bool(n.flags & ninja.EVAL_ZXY_ANG))
            own = np.eye(4)
            own[:3, :3] = build.TO_BLENDER @ w[:3, :3] @ build.TO_BLENDER.T
            own[:3, 3] = build.TO_BLENDER @ w[:3, 3] * scale
            # a node beside the head hangs from what the head does
            up = t.rest[n.parent.index] if n.parent is not None else v.rest[v.nodes[h.still[0]].parent.index]
            t.bones.append(t.bones[n.parent.index] if n.parent is not None else v.bones[h.still[0]])
            t.rest.append(up @ own)
        for i, shapes in h.shapes.items():
            h.nodes[i].model.points = shapes[0]
        head = build.make_mesh("%s %s talking" % (name, v.label or "head"), t, images, (), materials, armature, collection)
        if head is None:
            continue
        base = _places(head)
        middle = base.mean(0)
        _key(head, "Basis", None)
        _key(head, SILENT, np.broadcast_to(middle, base.shape)).value = 1.0
        parts = _ranges(h.nodes)
        for s in range(1, h.count):
            places = base.copy()
            for i, shapes in h.shapes.items():
                if s < len(shapes) and i in parts:
                    first, end = parts[i]
                    rest = t.rest[i]
                    places[first:end] = (shapes[s] @ build.TO_BLENDER.T * scale) @ rest[:3, :3].T + rest[:3, 3]
            _key(head, shape_name(s), places)
        head[TALK] = 'HEAD'
        base = _places(body)
        parts = _ranges(v.nodes)
        for i in h.still:
            if i in parts:
                base[parts[i][0]:parts[i][1]] = middle
        _key(body, "Basis", None)
        _key(body, TALKING, base)
        body[TALK] = 'BODY'
        if getattr(head, "sas", None):
            head.sas.collidable = False
        made.append(head)
        noted.append({"tree": h.tree, "still": h.still, "same": h.same,
                      "nodes": [n.address & ninja.ADDRESS_MASK for n in h.nodes]})
    if noted:
        armature.data[HEADS] = json.dumps({"heads": noted, "scripts": scripts, "shapes": max(h.count for h in heads)})
    return made


def held(armature):
    """What an armature notes of its talking heads: {"heads", "scripts", "shapes"}."""
    raw = armature.data.get(HEADS) if armature is not None and armature.type == 'ARMATURE' else None
    return json.loads(raw) if raw else {"heads": [], "scripts": [], "shapes": 0}


def heads_of(armature):
    return held(armature)["heads"]


# --------------------------------------------------------------------------
# Showing a mouth
# --------------------------------------------------------------------------

def talkers(armature):
    """The meshes of an armature that a talking mouth changes."""
    return [o for o in armature.children if o.get(TALK) and o.type == 'MESH' and o.data.shape_keys is not None]


def weights(state, names):
    """The values of shape keys for a mouth: None when still, or (shape before, shape after, how far between)."""
    out = dict.fromkeys(names, 0.0)
    if state is None:
        if SILENT in out:
            out[SILENT] = 1.0
        return out
    before, after, part = state
    if TALKING in out:
        out[TALKING] = 1.0
    for shape, w in ((before, 1.0 - part), (after, part)):
        name = shape_name(shape)
        if name in out:
            out[name] += w
    return out


def show(armature, state):
    for obj in talkers(armature):
        blocks = obj.data.shape_keys.key_blocks
        for name, value in weights(state, [b.name for b in blocks[1:]]).items():
            if blocks[name].value != value:
                blocks[name].value = value


def is_talking(armature):
    """Whether it has the head on that it talks with."""
    return any(o.data.shape_keys.key_blocks[SILENT].value < 0.5 for o in talkers(armature)
               if SILENT in o.data.shape_keys.key_blocks)


def bake(armature, states, frames, name, bag_for):
    """Key what a mouth is at on each frame. bag_for(shape keys, name) is where the F-Curves of a mesh's keys go."""
    for obj in talkers(armature):
        keys = obj.data.shape_keys
        names = [b.name for b in keys.key_blocks[1:]]
        rows = [weights(s, names) for s in states]
        bag = bag_for(keys, "%s %s" % (name, obj.name))
        for n in names:
            values = np.array([r[n] for r in rows], np.float64)
            path = 'key_blocks["%s"].value' % n
            old = bag.fcurves.find(path)
            if old is not None:
                bag.fcurves.remove(old)
            if not values.any() and n != SILENT:
                keys.key_blocks[n].value = 0.0
                continue
            # only the frames where it turns from one line to another
            keep = np.ones(len(values), bool)
            if len(values) > 2:
                keep[1:-1] = np.abs(values[2:] - 2.0 * values[1:-1] + values[:-2]) > 1e-6
            build_curve(bag, path, np.asarray(frames, np.float64)[keep], values[keep])


def build_curve(bag, path, frames, values):
    from . import build
    build.key_curve(bag, path, 0, frames, values)


# --------------------------------------------------------------------------
# What a text does to a mouth
# --------------------------------------------------------------------------

#: how far each shape has the mouth open, by looking at Sonic's. 1 to 3 are his eyes closing, 11 a frown, 13 and 15 anger
OPEN = {0: 0.0, 1: 0.0, 2: 0.0, 3: 0.0, 4: 0.45, 5: 0.3, 6: 0.25, 7: 0.4, 8: 0.8, 9: 1.0, 10: 0.5, 16: 1.0, 17: 0.6,
        18: 0.4, 19: 0.3}
#: the letters that talk or rest without a mood, and one blink
PLAIN = "ABCDEGMPQRSZbcd"
#: what each letter that isn't plain talk does to a face
FACES = {
    "B": "Blink", "F": "Talk angrily", "H": "Blink, then shout", "I": "Sigh, then shout", "J": "Shout",
    "K": "Close the eyes for a second", "L": "Blink slowly", "N": "Frown", "O": "Speak sadly", "T": "Half-close the eyes",
    "U": "Close the eyes", "V": "Keep the eyes closed", "W": "Keep the eyes nearly closed", "X": "Open the eyes",
    "Y": "Eyelids a little down", "Z": "Mouth open", "a": "Frown for a moment", "b": "Mouth half open", "c": "Mouth askew",
}


def read_scripts(memory, address):
    """[[(steps, shape)]] of the game's mouth scripts."""
    out = []
    for i in range(SCRIPTS):
        at, keys = memory.u32(address + 4 * i), []
        while at and len(keys) < 64:
            steps, shape = memory.unpack("<2b", at)
            if not steps:
                break
            keys.append((steps, shape))
            at += 2
        out.append(keys)
    return out


def number_of(letter):
    c = ord(letter)
    return c - 65 if 65 <= c <= 90 else c - 97 + 26 if 97 <= c <= 122 else 0


#: the most steps a key of a mouth script takes: they are a signed byte
LONGEST = 127


def face_keys(shape, ease, hold):
    """A mouth script that goes to a face over ease steps, at once for 0, and has it for so many more."""
    keys = [(min(ease, LONGEST - 1), shape)] if ease > 0 else []
    return keys + [(LONGEST, shape)] * max(1, -(-hold // LONGEST))


def play(scripts, orders, steps):
    """What a mouth is at in each of so many steps, as show() takes it, by the game's own rules (event_mouth_start,
    _step and _stop in src/event/event.c). orders are in their order: (step, 'text', letters), (step, 'face',
    (shape, steps to ease into it)) or (step, 'stop', None).

    Where a text has run out the game picks between a rest and a blink by
    chance; this picks by chance as well, the same way every time."""
    out = []
    dice = random.Random(0)
    shape = after = length = timer = 0  # length is 0 while it is still
    letters, keys = iter(()), []
    held = False  # whether it has a picked face
    orders = sorted(orders, key=lambda o: o[0])
    for step in range(steps):
        while orders and orders[0][0] <= step:
            _step, kind, what = orders.pop(0)
            if kind == 'stop':
                length, letters, keys, held = 0, iter(()), [], False
                continue
            if kind == 'face' or held:
                # what the exported script's own function does, before a talk as well: let go of the script it is in
                if not length:
                    after = 0
                elif timer * 2 < length:
                    after = shape
                if kind == 'face':
                    if not what[1]:
                        after = what[0]
                    letters, keys = iter(()), face_keys(what[0], what[1], steps)
                else:
                    keys = []
                length, timer = 1, 0
            held = kind == 'face'
            if kind == 'text':
                letters, dice = iter(what), random.Random(what)
                if not length:
                    length, timer, shape, after = 1, 0, 0, 0
        if length:
            timer += 1
            if timer >= length:
                shape, timer = after, 0
                if not keys:
                    letter = next(letters, " ")
                    if letter == "0":
                        length, letters = 0, iter(())
                    else:
                        number = number_of(letter)
                        keys = scripts[number] if 0 < number < len(scripts) else []
                        keys = list(keys or scripts[0 if dice.random() < 0.75 else 1])
                if length:
                    length, after = keys.pop(0)
        out.append((shape, after, timer / length) if length else None)
    return out


def follow(scripts, text, steps):
    """What a mouth is at in each of so many steps after a talk command."""
    return play(scripts, [(0, 'text', text)], steps)


def fit(scripts, loud, shapes=20):
    """The letters that have a mouth open as a voice is loud: loud is from 0 to 1 at each step.

    Of all the ways to put the scripts one after another it takes the closest. A script goes on from the shape
    the one before left, so the search keeps the best way to each step for each shape the mouth can be in."""
    letters = []
    for letter in PLAIN:
        keys = scripts[number_of(letter)] or [(8, 0)]
        if all(shape in OPEN and shape < shapes for _n, shape in keys):
            letters.append((letter, keys))

    def line(shape, keys):
        at, out = OPEN[shape], []
        for steps, to in keys:
            out += [at + (OPEN[to] - at) * k / steps for k in range(steps)]
            at = OPEN[to]
        return np.array(out)

    n = len(loud)
    loud = np.asarray(loud, np.float64)
    lines = {}
    best = [{} for _ in range(n + 1)]  # step -> {(shape, letter): (cost, the state before, its step)}
    best[0][0, ""] = 0.0, None, 0
    for at in range(n):
        for state, (cost, _before, _step) in best[at].items():
            shape, last = state
            for letter, keys in letters:
                if (shape, letter) not in lines:
                    lines[shape, letter] = line(shape, keys)
                own = lines[shape, letter]
                to = min(n, at + len(own))
                # the same letter twice looks like a machine, and a blink is for now and then
                c = cost + (0.3 if letter == last and letter != "A" else 0.0) + (0.25 if letter == "B" else 0.0)
                c += float(((own[:to - at] - loud[at:to]) ** 2).sum())
                new = keys[-1][1], letter
                if new not in best[to] or c < best[to][new][0]:
                    best[to][new] = c, state, at
    out, at = [], n
    state = min(best[n], key=lambda k: best[n][k][0])
    while at:
        out.append(state[1])
        _cost, state, at = best[at][state]
    return "".join(reversed(out))
