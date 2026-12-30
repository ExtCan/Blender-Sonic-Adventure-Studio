# SPDX-License-Identifier: GPL-3.0-or-later
"""Shows what the game draws: the player's bones as the game poses them, and
the rings, springs and other things in the level."""

import math

import bpy
import numpy as np
from mathutils import Matrix, Vector

from ..disc import build, characters, mouth, ninja
from . import bend
from .stage import TO_SA

TO_BLENDER = build.TO_BLENDER
COLLECTION = "SAS Play"
GONE = np.zeros((4, 4))


def to_blender(matrices, scale):
    """SA matrices (n, 4, 4) as Blender's, in Blender units. Points under them stay in SA units, turned."""
    out = np.zeros_like(matrices)
    out[:, :3, :3] = TO_BLENDER @ matrices[:, :3, :3] @ TO_BLENDER.T
    out[:, :3, 3] = matrices[:, :3, 3] @ TO_BLENDER.T * scale
    out[:, 3, 3] = 1.0
    return out


def split(matrices):
    """Matrices (n, 4, 4) as places, quaternions (w, x, y, z) and scales."""
    place = matrices[:, :3, 3]
    m = matrices[:, :3, :3]
    scale = np.sqrt((m ** 2).sum(1))
    scale[np.linalg.det(m) < 0.0] *= -1.0
    flat = np.abs(scale).min(1) < 1e-9
    r = m / np.where(np.abs(scale) < 1e-9, 1.0, scale)[:, None, :]
    r[flat] = np.eye(3)
    # the largest of the four parts first, which keeps the others exact
    d = np.stack([1 + r[:, 0, 0] + r[:, 1, 1] + r[:, 2, 2], 1 + r[:, 0, 0] - r[:, 1, 1] - r[:, 2, 2],
                  1 - r[:, 0, 0] + r[:, 1, 1] - r[:, 2, 2], 1 - r[:, 0, 0] - r[:, 1, 1] + r[:, 2, 2]], 1)
    x, y, z = r[:, 2, 1] - r[:, 1, 2], r[:, 0, 2] - r[:, 2, 0], r[:, 1, 0] - r[:, 0, 1]
    xy, xz, yz = r[:, 0, 1] + r[:, 1, 0], r[:, 0, 2] + r[:, 2, 0], r[:, 1, 2] + r[:, 2, 1]
    cases = np.stack([np.stack([d[:, 0], x, y, z], 1), np.stack([x, d[:, 1], xy, xz], 1),
                      np.stack([y, xy, d[:, 2], yz], 1), np.stack([z, xz, yz, d[:, 3]], 1)], 1)
    q = cases[np.arange(len(r)), d.argmax(1)]
    return place, q / np.linalg.norm(q, axis=1)[:, None], scale


def _undone(matrices):
    """The inverse of each matrix, and what comes nearest for one that is flat."""
    flat = np.abs(np.linalg.det(matrices)) < 1e-9
    out = np.empty_like(matrices)
    out[~flat] = np.linalg.inv(matrices[~flat])
    if flat.any():
        out[flat] = np.linalg.pinv(matrices[flat])
    return out


STILL = 0.15  # in the game's units: Sonic is 11 tall


def sort_out(draws, known, spans):
    """Note in draws which are the models that armatures show, from known and from where in the draws they are.

    The game also draws a character's model over again, fainter each time: as its spin's or its tails' trail. No
    armature shows those, and what the video chip got does."""
    draws.known = np.isin(draws.models, list(known))
    shown = np.zeros(len(draws.models), bool)
    for first, end in spans:
        shown[first:end] = True
    draws.own = own = draws.known & (shown | ~draws.glass)
    here = np.nonzero(own | ~draws.known & ~draws.glass)[0]
    copies = np.nonzero(draws.tinted & ~own)[0]
    if len(copies):
        # a copy that is right where its part is now only flickers over it
        i, k = np.nonzero(draws.models[copies][:, None] == draws.models[here])
        far = np.abs(draws.matrices[copies[i], :3] - draws.matrices[here[k], :3])
        own[copies[i[far[:, :, 3].max(1) + 6.0 * far[:, :, :3].reshape(-1, 9).max(1) < STILL]]] = True


class _Tree:
    """One of a character's models: its nodes, in the order the game draws them."""

    __slots__ = ("nodes", "models", "bones", "parents", "rest", "own", "last", "heads", "bends")


class Pose:
    """A step of the player: the object's matrix, each bone's place, turn and scale, and what the game plays."""

    __slots__ = ("matrix", "place", "turn", "scale", "action", "frame", "mouth", "bent")


class Puppet:
    """The disc's armature of the player, posed by what the game draws."""

    def __init__(self, armature, char, session, scale):
        variants = characters.label_variants(char)
        self._begin(armature, session, scale, characters.draw_height(char.key))
        for v, names in zip(variants, build.bone_names(variants, char.node_names)):
            self._add_tree(armature, v.nodes, names)

    def _begin(self, armature, session, scale, offset):
        self.name = armature.name
        self.session = session
        self.scale = scale
        self.offset = offset
        self.order = {b.name: i for i, b in enumerate(armature.pose.bones)}
        self.bone_count = len(self.order)
        self.trees = []
        self.known = set()
        self.spans = []  # where in the last step's draws the ones it shows are
        self.heads = mouth.heads_of(armature)
        self.talks = bool(self.heads)
        self.memory = RamMemory(session)

    def _add_tree(self, armature, nodes, names):
        t = _Tree()
        t.nodes = nodes
        t.models = self.session.track_joints(nodes)
        t.bones = np.array([self.order[n] for n in names])
        t.parents = [-1 if n.parent is None else n.parent.index for n in nodes]
        rest = np.array([np.array(armature.data.bones[n].matrix_local, np.float64) for n in names])
        # how a bone lies from its parent at rest, undone
        t.rest = np.linalg.inv(np.array([rest[i] if p < 0 else np.linalg.inv(rest[p]) @ rest[i]
                                         for i, p in enumerate(t.parents)]))
        t.own = [ninja.local_matrix(n.pos, n.ang, n.scl, bool(n.flags & ninja.EVAL_ZXY_ANG)) for n in nodes]
        self.known.update(t.models)
        t.heads = {}  # the model of a talking head's node -> that of the node it takes the place of
        for h in self.heads:
            if h["tree"] != nodes[0].address & ninja.ADDRESS_MASK:
                continue
            for i, address in enumerate(h["nodes"]):
                model = self.session.get("I", (address | 0x80000000) + 4) & ninja.ADDRESS_MASK
                if model:
                    self.known.add(model)
                    if h["same"][i]:
                        t.heads[model] = t.models[h["still"][i]]
        t.bends = bend.Bends(self.session, armature, nodes, t.models, names)
        self.trees.append(t)

    def notice(self):
        """See which nodes the game has given another model, before looking for what it drew."""
        for t in self.trees:
            for model, node in t.bends.notice(self.memory, {*t.models, *t.heads}).items():
                t.heads[model] = t.models[node]
                if t.bends.swapped[model][1]:
                    self.known.add(model)

    @classmethod
    def of_rig(cls, armature, rig, session):
        """For any armature of the disc's (motions.Rig), once the game has its models in memory."""
        out = cls.__new__(cls)
        out._begin(armature, session, rig.scale, rig.offset)
        memory = RamMemory(session)
        for m in rig.models:
            try:
                nodes = ninja.read_tree(memory, m.address, models=False)
            except (ninja.NinjaError, IndexError, ValueError):
                continue
            if len(nodes) == len(m.bones):
                out._add_tree(armature, nodes, m.bones)
        return out

    @staticmethod
    def fits(armature, char):
        variants = characters.label_variants(char)
        bones = armature.data.bones
        return all(n in bones for names in build.bone_names(variants, char.node_names) for n in names)

    def _find(self, models):
        """{tree index: the draw of each of its nodes, or -1}, from the draws' models in order.

        The game walks a tree from its root. It can walk one more than once, for afterimages of a spin: the
        first is the player."""
        out = {}
        self.spans = []
        for tree, found, span in self.walks(models):
            if tree not in out:
                out[tree] = found
                self.spans.append(span)
        return out

    def walks(self, models):
        """[(tree index, the draw of each of its nodes, or -1, (its first draw, the one after its last))] of every time the
        game walked one of the trees."""
        self.notice()
        out = []
        seen = {}
        starts = {}
        for i, t in enumerate(self.trees):
            starts.setdefault(t.models[0], []).append(i)
        at = 0
        while at < len(models):
            of = starts.get(models[at])
            tree = of[seen.get(models[at], 0) % len(of)] if of else None
            if tree is None:
                at += 1
                continue
            seen[models[at]] = seen.get(models[at], 0) + 1
            nodes, heads = self.trees[tree].models, self.trees[tree].heads
            found = np.full(len(nodes), -1)
            node, start, end = 0, at, at
            while at < len(models) and node < len(nodes):
                if models[at] in starts and node:
                    break  # another tree, or this one again
                try:
                    node = nodes.index(heads.get(models[at], models[at]), node)
                except ValueError:
                    at += 1  # something else drawn on the way, such as what a hand holds
                    continue
                found[node] = at
                node += 1
                at += 1
                end = at
            out.append((tree, found, (start, end)))
        return out

    def capture(self, draws, player):
        """The pose of this step, or None when the game doesn't draw the player (as it blinks after a hit)."""
        found = self._find(draws.models.tolist())
        sort_out(draws, self.known, self.spans)
        if not found or player is None:
            return None
        pose = self.pose(draws, found, player.ang, center=player.center)
        pose.action, pose.frame = player.action, player.frame
        pose.mouth = self.mouth(0)
        return pose

    def mouth(self, number):
        """What the mouth of a player is at, as mouth.weights takes it."""
        return self.session.mouth(number) if self.talks else None

    def pose(self, draws, found, ang, center=None, foot=None):
        """The pose of what _find found, for a task with these angles, whose middle or whose feet are at a place."""
        pose = Pose()
        pose.action, pose.frame, pose.mouth = 0, 0.0, None
        turn = Matrix.Rotation(ang[2] * math.pi / 32768.0, 3, 'Z') @ \
            Matrix.Rotation(ang[0] * math.pi / 32768.0, 3, 'X') @ \
            Matrix.Rotation((0x8000 - ang[1]) * math.pi / 32768.0, 3, 'Y')
        foot = Vector(foot) if foot is not None else Vector(center) - turn @ Vector((0.0, self.offset, 0.0))
        back = TO_SA.transposed()
        pose.matrix = Matrix.LocRotScale(back @ foot * self.scale, back @ turn @ TO_SA, None)
        inverse = np.linalg.inv(np.array(pose.matrix, np.float64))
        basis = np.tile(np.eye(4), (self.bone_count, 1, 1))
        pose.bent = {}  # tree -> {node: where its points are}
        for i, t in enumerate(self.trees):
            at = found.get(i)
            if at is None:
                basis[t.bones[0]] = GONE
                continue
            if t.bends.swapped:
                drawn = {n: int(draws.models[at[n]]) for n in {n for n, _same in t.bends.swapped.values()} if at[n] >= 0}
                bent = {n: t.bends.points(m) for n, m in drawn.items() if m in t.bends.swapped}
                if bent:
                    pose.bent[i] = bent
            world = np.empty((len(at), 4, 4))
            seen = at >= 0
            world[seen] = draws.matrices[at[seen]]
            gone = ~seen
            for n in np.nonzero(seen)[0]:
                while t.parents[n] >= 0 and gone[t.parents[n]]:
                    n = t.parents[n]
                    gone[n] = False
            for n in np.nonzero(~seen)[0]:
                world[n] = (world[t.parents[n]] if t.parents[n] >= 0 else np.eye(4)) @ t.own[n]
            world = to_blender(world, self.scale)
            local = np.concatenate([(inverse @ world[0])[None], _undone(world)[t.parents[1:]] @ world[1:]])
            basis[t.bones] = t.rest @ local
            # what the game leaves out isn't there: a hammer that is put away, a shoe that has another in its place
            basis[t.bones[gone]] = GONE
        pose.place, pose.turn, pose.scale = (a.astype(np.float32) for a in split(basis))
        return pose

    def show(self, pose):
        obj = bpy.data.objects.get(self.name)
        if obj is None or pose is None:
            return
        obj.matrix_world = pose.matrix
        bones = obj.pose.bones
        bones.foreach_set("location", pose.place.ravel())
        bones.foreach_set("rotation_quaternion", pose.turn.ravel())
        bones.foreach_set("scale", pose.scale.ravel())
        obj.update_tag(refresh={'OBJECT', 'DATA'})
        if self.talks:
            mouth.show(obj, pose.mouth)
        for i, t in enumerate(self.trees):
            bend.show(t.bends, pose.bent.get(i))


class RamMemory(ninja.Memory):
    """The game's own memory, for reading its models."""

    def __init__(self, session):
        super().__init__()
        self.ram = session.ram

    def locate(self, address, size=1):
        a = address & ninja.ADDRESS_MASK
        if not 0x0C000000 <= a < 0x10000000:
            raise ninja.NinjaError("0x%08x isn't in memory" % address)
        return self.ram, a & 0x3FFFFFF


class Source:
    """One of the game's models as it was in memory when it was first drawn."""

    __slots__ = ("model", "label", "first", "textures", "points")
    # textures are [(name, pixels)], from the one of the file (or list) label that first says; points where it had its
    # points, as bytes


class Meshes:
    """Meshes made of Sources, which share their materials and pictures."""

    def __init__(self, scale):
        self.scale = scale
        self.made = {}  # (model, texlist) -> mesh name
        self.materials = {}
        self.images = {}

    def make(self, key, source):
        if key not in self.made:
            of = (source.label, source.first)
            if of not in self.images:
                self.images[of] = build.make_images(source.label, source.textures)
            self.made[key] = build.make_prop_mesh("SAS %08x" % key[0], source.model, self.images[of], self.materials, key[1],
                                                  self.scale).name
        return self.made[key]

    def remove(self):
        """Take out what nothing uses."""
        for name in self.made.values():
            mesh = bpy.data.meshes.get(name)
            if mesh is not None and not mesh.users:
                bpy.data.meshes.remove(mesh)
        for made in self.materials.values():
            for mat in made.values():
                if not mat.users:
                    bpy.data.materials.remove(mat)
        for images in self.images.values():
            for entry in images:
                if entry is not None and not entry[0].users:
                    bpy.data.images.remove(entry[0])
        self.made, self.materials, self.images = {}, {}, {}


class Scenery:
    """Temporary objects for what else the game draws."""

    def __init__(self, session, library, scale):
        self.memory = RamMemory(session)
        self.session = session
        self.library = library
        self.scale = scale
        self.meshes = Meshes(scale)
        self.sources = {}  # (model, texlist) -> its Source, or None
        self.points = {}  # the same -> where the objects have its points, as bytes
        self.pool = {}  # the same -> [object name]
        self.shown = {}  # the same -> how many the last step showed
        self.collection = None

    def _textures(self, texlist):
        """(what they are from, the number of the first, [(name, pixels)]) of an NJS_TEXLIST in memory."""
        s = self.session
        name = s.pvms.get(texlist)
        names, count = s.get("2I", texlist | 0x80000000)
        first = 0
        if not name:
            # an effect's list is often a part of its character's
            for other, file in s.pvms.items():
                start, size = s.get("2I", other | 0x80000000)
                at = names - start
                if 0 <= at < 12 * size and at % 12 == 0:
                    name, first = file, at // 12
                    break
        if name:
            try:
                textures = list(self.library.pvm(name))
            except Exception:  # pylint: disable=broad-except
                return name, 0, []  # a texture file SAS can't read: plain colors
            return name, first, textures[first:first + count] if first else textures
        held = s.video.of_list(texlist) if names >> 24 == 0x8C else []
        return "texture %08x" % texlist, 0, [("", None if t is None else t.pixels()) for t in held]

    def source(self, key):
        """The Source of a (model, texlist), or None where there is nothing to see."""
        if key in self.sources:
            return self.sources[key]
        self.sources[key] = None
        try:
            model = ninja.read_model(self.memory, key[0])
        except (ninja.NinjaError, ValueError, IndexError):
            return None
        if model is None or not model.faces:
            return None
        out = self.sources[key] = Source()
        out.model, out.points = model, self._read(key[0])
        out.label, out.first, out.textures = self._textures(key[1])
        return out

    def _read(self, model):
        at, _normals, count = self.session.get("3I", model | 0x80000000)
        return self.session.read(at, 12 * count)

    def moved(self, key, seen):
        """The points of a model the game has bent since the last look, in Blender's axes and units, or None. seen keeps
        what each look found."""
        now = self._read(key[0])
        if now == seen.get(key, self.sources[key].points):
            return None
        seen[key] = now
        p = np.frombuffer(now, "<f4").reshape(-1, 3).astype(np.float64)
        return (p @ TO_BLENDER.T * self.scale).astype(np.float32) if np.isfinite(p).all() else None

    def _object(self, key, index):
        pool = self.pool.setdefault(key, [])
        if index < len(pool):
            return bpy.data.objects.get(pool[index])
        obj = bpy.data.objects.new("SAS Drawn", bpy.data.meshes[self.meshes.make(key, self.sources[key])])
        obj.hide_select = True
        if self.collection is None:
            coll = bpy.data.collections.new(COLLECTION)
            bpy.context.scene.collection.children.link(coll)
            self.collection = coll.name
        bpy.data.collections[self.collection].objects.link(obj)
        pool.append(obj.name)
        return obj

    @staticmethod
    def picked(draws):
        """The draws that objects show: neither an armature's nor the video chip's. The Screen has to have taken them."""
        return np.nonzero(~draws.known & ~draws.glass | draws.solid)[0].tolist()

    def show(self, draws):
        """Put an object where each model is drawn that nothing else shows."""
        used = {}
        pick = self.picked(draws)
        if pick:
            places = to_blender(draws.matrices[pick], self.scale)
            for i, place in zip(pick, places):
                key = (int(draws.models[i]), int(draws.texlists[i]))
                if self.source(key) is None or not np.isfinite(place).all():
                    continue
                n = used.get(key, 0)
                used[key] = n + 1
                points = self.moved(key, self.points) if not n else None
                if points is not None:
                    mesh = bpy.data.meshes[self.meshes.make(key, self.sources[key])]
                    mesh.vertices.foreach_set("co", points.ravel())
                    mesh.update()
                obj = self._object(key, n)
                if obj is not None:
                    obj.matrix_world = Matrix(place.tolist())
        # the rest shrink away: hiding objects has Blender sort the scene out anew each time
        for key, count in self.shown.items():
            for name in self.pool.get(key, ())[used.get(key, 0):count]:
                obj = bpy.data.objects.get(name)
                if obj is not None:
                    obj.matrix_world = Matrix.Diagonal((0.0, 0.0, 0.0, 1.0))
        self.shown = used

    def remove(self):
        for names in self.pool.values():
            for name in names:
                obj = bpy.data.objects.get(name)
                if obj is not None:
                    bpy.data.objects.remove(obj)
        self.meshes.remove()
        coll = bpy.data.collections.get(self.collection) if self.collection else None
        if coll is not None:
            bpy.data.collections.remove(coll)
        self.pool, self.shown, self.points, self.sources = {}, {}, {}, {}
        self.collection = None
