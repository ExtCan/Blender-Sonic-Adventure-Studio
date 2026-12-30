# SPDX-License-Identifier: GPL-3.0-or-later
"""Keeps what the game draws besides the characters, step by step, and makes objects of it that render.

Rings, springs and the like become objects with keys. What the video chip gets
(trails, glows, shadows, sparkles) becomes a mesh that has every step's
triangles and shows those of the step the scene is at, with materials that mix
as the chip does.
"""

import bpy
import numpy as np

from ..disc import build
from . import bend, puppet, record, screen

MADE = "sas_made"  # marks what a take or a recording's effects are made of
EFFECTS = "sas_effects"  # and those that have what the video chip got
MODE = "sas_mode"  # what a material has screen.blend_mode's number by


def bag_of(owner, kind, name):
    ad = owner.animation_data
    if ad is None or ad.action is None:
        return build.action_on(owner, kind, name)[1]
    action = ad.action
    return action.layers[0].strips[0].channelbag(ad.action_slot, ensure=True) if hasattr(action, "layers") else action


def show_when(obj, shown, frames, name):
    """Key whether an object is there. shown is a bool for each step."""
    shown = np.asarray(shown, bool)
    if shown.all():
        return
    changes = np.concatenate([[True], shown[1:] != shown[:-1]])
    bag = bag_of(obj, 'OBJECT', name)
    for path in ("hide_viewport", "hide_render"):
        build.key_curve(bag, path, 0, frames[changes], (~shown[changes]).astype(np.float32))
        fc = bag.fcurves.find(path)
        for k in fc.keyframe_points:
            k.interpolation = 'CONSTANT'


def key_matrices(obj, matrices, frames, name):
    """Key an object's place, turn and scale from matrices (n, 4, 4)."""
    place, turn, scale = puppet.split(np.asarray(matrices, np.float64))
    flips = (turn[1:] * turn[:-1]).sum(1) < 0.0
    turn[1:] *= np.where(np.cumsum(flips) % 2, -1.0, 1.0)[:, None]
    obj.rotation_mode = 'QUATERNION'
    bag = bag_of(obj, 'OBJECT', name)
    for path, values in (("location", place), ("rotation_quaternion", turn), ("scale", scale)):
        record.key(bag, path, frames, values)
    return bag, place, turn


def filled(rows):
    """rows with each None replaced by the one before it, or the first there is."""
    last = next((r for r in rows if r is not None), None)
    out = []
    for r in rows:
        last = last if r is None else r
        out.append(last)
    return out


# --------------------------------------------------------------------------
# Effects and text
# --------------------------------------------------------------------------

class _Nodes:
    """A few node calls that read as sums."""

    def __init__(self, tree):
        self.tree = tree
        self.count = 0

    def new(self, kind, **settings):
        n = self.tree.nodes.new(kind)
        n.location = (self.count * 170.0, 0.0)
        self.count += 1
        for k, v in settings.items():
            setattr(n, k, v)
        return n

    def feed(self, socket, value):
        if isinstance(value, bpy.types.NodeSocket):
            self.tree.links.new(value, socket)
        else:
            socket.default_value = value

    def math(self, how, a, b=0.0, clamp=False):
        n = self.new("ShaderNodeMath", operation=how, use_clamp=clamp)
        self.feed(n.inputs[0], a)
        self.feed(n.inputs[1], b)
        return n.outputs[0]

    def vector(self, how, a, b):
        n = self.new("ShaderNodeVectorMath", operation=how)
        self.feed(n.inputs[0], a)
        self.feed(n.inputs[1], b)
        return n.outputs[0]

    def scaled(self, a, by):
        n = self.new("ShaderNodeVectorMath", operation='SCALE')
        self.feed(n.inputs[0], a)
        self.feed(n.inputs["Scale"], by)
        return n.outputs[0]


def _material(name, mode, image):
    """The video chip's way to draw, as in screen.py's FRAGMENT, in nodes. Solid view can't show it: solid.py does there."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = 'DITHERED' if mode & 128 else 'BLENDED'
    else:
        mat.blend_method = 'HASHED' if mode & 128 else 'BLEND'
    mat[MODE] = mode
    mat.diffuse_color = (1.0, 1.0, 1.0, 0.0)
    mat.use_backface_culling = False
    tree = mat.node_tree
    tree.nodes.clear()
    n = _Nodes(tree)
    shade = n.new("ShaderNodeAttribute", attribute_name="sas_color")
    color, alpha = shade.outputs["Color"], shade.outputs["Alpha"] if mode & 16 else 1.0
    if image is not None:
        t = n.new("ShaderNodeTexImage", image=image, interpolation='Linear' if mode & 64 else 'Closest',
                  extension='EXTEND' if mode & 0x3000 else 'REPEAT')
        own, own_alpha = t.outputs["Color"], 1.0 if mode & 32 else t.outputs["Alpha"]
        how = mode >> 1 & 3
        if how == screen.DECAL:
            color, alpha = own, own_alpha
        elif how == screen.MODULATE:
            color, alpha = n.vector('MULTIPLY', own, color), own_alpha
        elif how == screen.DECAL_ALPHA:
            color = n.vector('ADD', n.scaled(own, own_alpha), n.scaled(color, n.math('SUBTRACT', 1.0, own_alpha)))
        else:
            color, alpha = n.vector('MULTIPLY', own, color), n.math('MULTIPLY', own_alpha, alpha)
        glow = n.new("ShaderNodeAttribute", attribute_name="sas_glow")
        color = n.vector('MINIMUM', n.vector('ADD', color, glow.outputs["Color"]), (1.0, 1.0, 1.0))
    if mode & 256:
        alpha = n.math('GREATER_THAN', alpha, 0.499)
    def linear(shown):
        """A color as light. The chip works with colors as the screen shows them."""
        g = n.new("ShaderNodeGamma")
        n.feed(g.inputs[0], shown)
        g.inputs[1].default_value = 2.2
        return g.outputs[0]

    source = mode >> 9 & 3
    strength = 0.0 if source == 2 else alpha if source == 0 or mode & 256 else 1.0
    if mode & 2048:
        through = 1.0
    elif mode & 128 and not mode & 256:
        through = 0.0
    else:
        through = n.math('SUBTRACT', 1.0, alpha, True)
    light = n.new("ShaderNodeEmission")
    if isinstance(through, float):
        n.feed(light.inputs["Color"], color if through else linear(color))  # what glows is right over mid grey
        n.feed(light.inputs["Strength"], strength)
    else:
        # Blender mixes light, the chip mixed what the screen shows. This comes out as the chip's over black and
        # over a light grey, and is close between. black over anything, as of texts and shadows, is exact
        own = n.scaled(color, strength)
        lit = linear(own)
        n.feed(light.inputs["Color"], lit)
        over_grey = linear(n.vector('ADD', own, n.math('MULTIPLY', through, 0.6)))
        through = n.vector('MINIMUM', n.scaled(n.vector('SUBTRACT', over_grey, lit), 0.6 ** -2.2), (1.0, 1.0, 1.0))
    behind = n.new("ShaderNodeBsdfTransparent")
    if isinstance(through, float):
        behind.inputs[0].default_value = (through, through, through, 1.0)
    else:
        n.feed(behind.inputs[0], through)
    both = n.new("ShaderNodeAddShader")
    n.feed(both.inputs[0], light.outputs[0])
    n.feed(both.inputs[1], behind.outputs[0])
    out = n.new("ShaderNodeOutputMaterial")
    n.feed(out.inputs["Surface"], both.outputs[0])
    return mat


class Paint:
    """Materials for the video chip's batches, with each texture as it was when it was drawn. They are made when asked
    for: until then it only keeps what it takes."""

    def __init__(self, name):
        self.name = name
        self.pictures = {}   # (number, id, version) -> pixels
        self.images = {}
        self.materials = {}

    def key(self, mode, number, textures):
        """What material() finds the material of a batch by."""
        texture = textures.get(number) if mode & 1 else None
        picture = None
        if texture is not None:
            picture = (number, id(texture), texture.version)
            if picture not in self.pictures:
                self.pictures[picture] = texture.pixels()
        return mode, picture

    def look_after(self):
        """Forget what was removed from the file since it was made, as with an earlier bake of the same recording."""
        for made, there in ((self.images, bpy.data.images), (self.materials, bpy.data.materials)):
            there = {d.as_pointer() for d in there}
            for key, d in list(made.items()):
                try:
                    if d.as_pointer() not in there:
                        del made[key]
                except ReferenceError:
                    del made[key]

    def _image(self, picture):
        img = self.images.get(picture)
        if img is None and picture is not None:
            pixels = self.pictures[picture]
            img = bpy.data.images.new("%s Texture %d" % (self.name, len(self.images)), pixels.shape[1], pixels.shape[0], alpha=True)
            img.colorspace_settings.name = 'Non-Color'
            img.alpha_mode = 'CHANNEL_PACKED'
            img.pixels.foreach_set((pixels[::-1].astype(np.float32) / 255.0).ravel())
            img.update()
            img.pack()
            self.images[picture] = img
        return img

    def material(self, key):
        mat = self.materials.get(key)
        if mat is None:
            mat = self.materials[key] = _material("%s Effect %d" % (self.name, len(self.materials)), key[0],
                                                  self._image(key[1]))
        return mat


class Pages:
    """A mesh that has every step's triangles, and shows those of the step the scene is at."""

    def __init__(self):
        self.steps, self.places, self.uvs, self.colors, self.glows, self.slots = [], [], [], [], [], []
        self.materials = {}  # key -> its slot
        self.size = 0  # in bytes, about

    def add(self, step, places, corners, key):
        """A batch's corners at their places, and what Paint finds its material by."""
        n = len(places) // 3
        if not n:
            return
        if key not in self.materials:
            self.materials[key] = len(self.materials)
        self.steps.append(np.full(n, step, np.int32))
        self.slots.append(np.full(n, self.materials[key], np.int32))
        self.places.append(np.asarray(places[:n * 3], np.float32))
        self.uvs.append(np.asarray(corners["uv"][:n * 3], np.float32))
        self.colors.append(corners["color"][:n * 3].copy())
        self.glows.append(corners["offset"][:n * 3].copy())
        self.size += 28 * n * 3 + 8 * n

    def make(self, name, group, paint, order=None):
        """The object. order has the only steps to keep, each with the number it gets."""
        if order is not None:
            keep = [i for i, s in enumerate(self.steps) if int(s[0]) in order]
            for k in ("places", "uvs", "colors", "glows", "slots", "steps"):
                setattr(self, k, [getattr(self, k)[i] for i in keep])
            self.steps = [np.full(len(s), order[int(s[0])], np.int32) for s in self.steps]
        if not self.steps:
            return None
        places = np.concatenate(self.places)
        n = len(places) // 3
        mesh = bpy.data.meshes.new(name)
        mesh.vertices.add(n * 3)
        mesh.vertices.foreach_set("co", places.ravel())
        mesh.loops.add(n * 3)
        mesh.loops.foreach_set("vertex_index", np.arange(n * 3, dtype=np.int32))
        mesh.polygons.add(n)
        mesh.polygons.foreach_set("loop_start", np.arange(0, n * 3, 3, dtype=np.int32))
        for key in self.materials:
            mesh.materials.append(paint.material(key))
        mesh.polygons.foreach_set("material_index", np.concatenate(self.slots))
        uv = np.concatenate(self.uvs)
        uv[:, 1] = 1.0 - uv[:, 1]
        mesh.uv_layers.new(name="UVMap").data.foreach_set("uv", uv.ravel())
        for key, rows in (("sas_color", self.colors), ("sas_glow", self.glows)):
            rows = np.concatenate(rows)
            if key == "sas_color" or rows.any():  # a glow that isn't there counts as none
                mesh.attributes.new(key, 'FLOAT_COLOR', 'CORNER').data.foreach_set("color", rows.astype(np.float32).ravel() / 255.0)
        mesh.attributes.new("sas_step", 'INT', 'FACE').data.foreach_set("value", np.concatenate(self.steps))
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        obj.visible_shadow = obj.visible_diffuse = obj.visible_glossy = False
        obj.modifiers.new("SAS Step", 'NODES').node_group = group
        obj[EFFECTS] = True
        obj.show_in_front = True  # else Solid view's copy of it, though clear, hides what solid.py draws there
        return obj


def step_group(name, start, per_step, last=None):
    """Geometry nodes that keep the faces of the scene's step: at most the last, or none past it if that isn't given."""
    group = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    group.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    group.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    n = _Nodes(group)
    given = n.new("NodeGroupInput")
    now = n.new("GeometryNodeInputSceneTime")
    step = n.math('FLOOR', n.math('DIVIDE', n.math('SUBTRACT', now.outputs["Frame"], start - 0.001), per_step))
    if last is not None:
        step = n.math('MINIMUM', n.math('MAXIMUM', step, 0.0), float(last))
    own = n.new("GeometryNodeInputNamedAttribute", data_type='INT')
    own.inputs["Name"].default_value = "sas_step"
    value = next(s for s in own.outputs if s.enabled and s.name == "Attribute")
    other = n.math('GREATER_THAN', n.math('ABSOLUTE', n.math('SUBTRACT', value, step)), 0.5)
    drop = n.new("GeometryNodeDeleteGeometry", domain='FACE')
    group.links.new(given.outputs[0], drop.inputs["Geometry"])
    group.links.new(other, drop.inputs["Selection"])
    out = n.new("NodeGroupOutput")
    group.links.new(drop.outputs[0], out.inputs[0])
    return group


# --------------------------------------------------------------------------
# Keeping it
# --------------------------------------------------------------------------

class Keeper:
    """What the game draws in the world besides the characters, from step to step."""

    def __init__(self, name, scenery, picture, most=None):
        """scenery is a puppet.Scenery and picture a screen.Screen, which know what the last step drew. most is how many
        bytes of effects to keep at most."""
        self.most, self.full = most, None  # full is the first step that had no room
        self.name = name
        self.scenery, self.screen = scenery, picture
        self.scale = scenery.scale
        self.drawn = {}  # (model, texlist, which of them) -> {step: matrix}
        self.bent = {}  # (model, texlist) -> {step: its points, from there on}
        self.world = Pages()
        self.paint = Paint(name)
        self.sources = {}  # (model, texlist) -> its puppet.Source
        self.points = {}  # the same -> its points as they were last seen
        self.count = 0

    def keep(self, step, draws):
        """Take in a step's draws. The screen has taken them before."""
        pick = self.scenery.picked(draws)
        used = {}
        for i, place in zip(pick, puppet.to_blender(draws.matrices[pick], self.scale) if pick else ()):
            key = (int(draws.models[i]), int(draws.texlists[i]))
            source = self.scenery.source(key) if np.isfinite(place).all() else None
            if source is not None:
                self.sources[key] = source
                n = used[key] = used.get(key, -1) + 1
                self.drawn.setdefault((*key, n), {})[step] = place
                points = self.scenery.moved(key, self.points) if not n else None
                if points is not None:
                    self.bent.setdefault(key, {})[step] = points
        self.count = max(self.count, step + 1)

    def keep_effects(self, step):
        """Take in what the video chip got in a step."""
        if self.most is not None and self.world.size > self.most:
            self.full = self.full or step
            return
        p, textures = self.screen.picture, self.screen.session.video.textures
        for b in p.batches[~p.on_screen]:
            first, count = int(b["first"]), int(b["count"])
            corners = p.corners[first:first + count]
            self.world.add(step, self.screen.places[first:first + count], corners,
                           self.paint.key(screen.blend_mode(b), int(b["texture"]), textures))

    def let_go(self):
        """Keep nothing of the session, which ends."""
        self.scenery = self.screen = None

    def make(self, coll, frames, steps, group, after=False):
        """Put it in a collection: each of steps at its frame. group is what step_group gives, and after says whether the
        first and the last step stay on screen before and after their frames. Returns the effects' object."""
        nothing = np.zeros((4, 4))
        self.paint.look_after()
        meshes = puppet.Meshes(self.scale)
        for (model, texlist, n), places in self.drawn.items():
            shown = [s in places for s in steps]
            if not any(shown):
                continue
            mesh = bpy.data.meshes[meshes.make((model, texlist), self.sources[model, texlist])]
            bent = self.bent.get((model, texlist))
            if bent and n:
                mesh = mesh.copy()  # each has shape keys of its own
            obj = bpy.data.objects.new("%s Drawn" % self.name, mesh)
            if bent:
                base = np.empty(len(mesh.vertices) * 3, np.float32)
                mesh.vertices.foreach_get("co", base)
                last, rows, wanted = base.reshape(-1, 3), [], set(steps)
                for s in range(max(steps) + 1):
                    last = bent.get(s, last)
                    if s in wanted:
                        rows.append(last)
                bend.bake_places(obj, rows, frames, obj.name, lambda keys, name: bag_of(keys, 'KEY', name), self.scale)
            coll.objects.link(obj)
            rows = filled([places.get(s) for s in steps])
            key_matrices(obj, [nothing if r is None else r for r in rows], frames, obj.name)
            if after:
                show_when(obj, shown, frames, obj.name)
            else:
                show_when(obj, [False, *shown, False], np.concatenate([[frames[0] - 1.0], frames, [frames[-1] + 1.0]]), obj.name)
        effects = self.world.make("%s Effects" % self.name, group, self.paint, {s: i for i, s in enumerate(steps)})
        if effects is not None:
            coll.objects.link(effects)
        for obj in coll.objects:
            obj[MADE] = True
        return effects


def discard(coll):
    """Take out a collection that SAS made, and what only that used. What else is in it goes to the scene's own."""
    others = [o for o in coll.objects if not o.get(MADE)]
    if len(others) == len(coll.objects):
        others = []  # one of a version of SAS that didn't mark them
    for obj in others:
        coll.objects.unlink(obj)
        if not obj.users_collection:
            bpy.context.scene.collection.objects.link(obj)
    actions, data, groups = set(), set(), set()
    for obj in list(coll.objects):
        for owner in (obj, obj.data, getattr(obj.data, "shape_keys", None)):
            ad = getattr(owner, "animation_data", None)
            if ad is not None and ad.action is not None:
                actions.add(ad.action)
        if obj.data is not None:
            data.add(obj.data)
        groups.update(m.node_group for m in obj.modifiers if m.type == 'NODES' and m.node_group is not None)
        bpy.data.objects.remove(obj)
    materials = {m for d in data if hasattr(d, "materials") for m in d.materials if m is not None}
    for d in data:
        if not d.users:
            {bpy.types.Camera: bpy.data.cameras, bpy.types.Mesh: bpy.data.meshes}.get(type(d), bpy.data.meshes).remove(d)
    for pool, things in ((bpy.data.actions, actions), (bpy.data.node_groups, groups)):
        for t in things:
            if not t.users:
                pool.remove(t)
    for m in materials:
        if m.users:
            continue
        images = [n.image for n in m.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image is not None] if m.node_tree else []
        bpy.data.materials.remove(m)
        for img in images:
            if not img.users:
                bpy.data.images.remove(img)
    bpy.data.collections.remove(coll)
