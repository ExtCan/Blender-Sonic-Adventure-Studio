# SPDX-License-Identifier: GPL-3.0-or-later
"""A take: what the game made of a cutscene, kept as keyframes in a collection of its own.

It has copies of the actors with the game's pose at every step, the game's
camera, what else it drew, its effects and text as meshes, and its sound. The
cutscene itself stays as it is; either can be shown and rendered.
"""

import os
import tempfile
import wave

import bpy
import numpy as np
from mathutils import Matrix

from ..core import compat, sa1
from ..disc import build, mouth
from ..game import audio
from ..play import bend, drawn, puppet, record, screen
from . import live, presence, timeline

#: runs of text and other flat pictures kept in front of each other
LAYERS = 12
#: how far the first of them is from the camera, in SA units, and how much nearer each next one is
FLAT_AT, FLAT_STEP = 4.0, 0.05
SOUND_CHANNEL = 8
BLACK = (0, 0)  # a material's key: what covers the screen while the game draws nothing


# --------------------------------------------------------------------------
# Keys
# --------------------------------------------------------------------------

def _hold(bag, paths, frames, cuts):
    """Have the keys before each cut hold, so that nothing glides over it."""
    if not len(cuts):
        return
    for fc in bag.fcurves:
        if fc.data_path not in paths:
            continue
        for k in fc.keyframe_points:
            if np.abs(cuts - k.co.x).min() < 0.01:
                k.interpolation = 'CONSTANT'


# --------------------------------------------------------------------------
# Running the cutscene and keeping what comes out
# --------------------------------------------------------------------------

class Bake:
    """Runs a cutscene in the game and makes a take of it. run() is a generator of how far it is, from 0 to 1."""

    def __init__(self, context, library, cs):
        self.context, self.cs = context, cs
        self.theater = live.Theater(context, library, cs)
        self.length = cs.length
        self.name = "%s Take" % cs.name
        self.poses = {m: [] for m in self.theater.members}
        self.cameras, self.sound = [], []
        self.keeper = drawn.Keeper(self.name, self.theater.scenery, self.theater.screen)
        self.paint = self.keeper.paint
        self.flat = [drawn.Pages() for _ in range(LAYERS)]
        self.collection = None

    def run(self):
        th, context = self.theater, self.context
        try:
            th.follow_scene = th.stage.moving
            th.session.audio.keep(True)
            while th.going and len(self.cameras) < self.length:
                th.session.audio.kept.clear()
                th.step(context)
                if th.step_now >= 0:
                    self._keep()
                yield 0.9 * len(self.cameras) / self.length
            if not self.cameras:
                raise live.FAILURES[0]("The event ended before it began")
            self._make()
        finally:
            self.close()
        yield 1.0

    def close(self):
        if self.theater is not None:
            self.warnings = self.theater.warnings + self.theater.left_out
            self.theater.finish(self.context)
            self.theater = None

    def _keep(self):
        th = self.theater
        step = len(self.cameras)
        self.cameras.append(th.camera())
        self.sound.append(np.concatenate(th.session.audio.kept) if th.session.audio.kept else np.zeros((0, 2), np.int16))
        for m, rows in self.poses.items():
            rows.append(m.pose if m.pose is not None else m.matrix)
        th.screen.take(th.drawn)
        self.keeper.keep(step, th.drawn)
        self._keep_picture(step)

    def _keep_picture(self, step):
        th = self.theater
        p, textures = th.screen.picture, th.session.video.textures
        if th.dark:
            self._cover(step)
            return
        self.keeper.keep_effects(step)
        layer, last = -1, None
        for b in p.batches[p.on_screen]:
            first, count = int(b["first"]), int(b["count"])
            corners = p.corners[first:first + count]
            key = self.paint.key(screen.blend_mode(b), int(b["texture"]), textures)
            if key != last:
                layer, last = min(layer + 1, LAYERS - 1), key
            self._add_flat(step, layer, corners, key)

    def _add_flat(self, step, layer, corners, key):
        far = (FLAT_AT - FLAT_STEP * layer) * self.theater.scale
        tangent = self.cameras[-1][2]
        places = np.zeros((len(corners), 3), np.float32)
        places[:, 0] = (corners["at"][:, 0] - screen.SCREEN_W / 2) / (screen.SCREEN_W / 2) * tangent * far
        places[:, 1] = (screen.SCREEN_H / 2 - corners["at"][:, 1]) / (screen.SCREEN_W / 2) * tangent * far
        self.flat[layer].add(step, places, corners, key)

    def _cover(self, step):
        """The game keeps the screen black."""
        w, h = screen.SCREEN_W, screen.SCREEN_H
        corners = np.zeros(6, self.theater.screen.picture.corners.dtype)
        corners["at"][:, :2] = ((0, 0), (w, 0), (w, h), (0, 0), (w, h), (0, h))
        corners["color"][:, 3] = 255
        self._add_flat(step, LAYERS - 1, corners, self.paint.key(128 | 1 << 9, 0, {}))

    # making the take --------------------------------------------------------
    def _make(self):
        th, scene, cs = self.theater, self.context.scene, self.cs
        count = len(self.cameras)
        frames = np.array([timeline.step_to_frame(scene, cs, s) for s in range(count)], np.float64)
        remove(scene, cs)
        coll = self.collection = bpy.data.collections.new(self.name)
        coll["sas_take"] = cs.event_name()
        scene.collection.children.link(coll)
        camera = self._make_camera(coll, frames)
        for m, rows in self.poses.items():
            self._make_actor(coll, m, rows, frames)
        per_step = timeline.step_to_frame(scene, cs, 1) - timeline.step_to_frame(scene, cs, 0)
        group = drawn.step_group("%s Step" % self.name, float(frames[0]), float(per_step), count - 1)
        self.keeper.make(coll, frames, range(count), group, after=True)
        for i, pages in enumerate(self.flat):
            obj = pages.make("%s Screen %d" % (self.name, i), group, self.paint)
            if obj is not None:
                obj.parent = camera
                obj.location = (0.0, 0.0, -(FLAT_AT - FLAT_STEP * i) * th.scale)
                obj.hide_select = True
                coll.objects.link(obj)
        for obj in coll.objects:
            obj[drawn.MADE] = True
        self._make_sound(coll, frames)
        cs.take = coll
        cs.show_take = True

    def _make_camera(self, coll, frames):
        data = bpy.data.cameras.new("%s Camera" % self.name)
        obj = bpy.data.objects.new(data.name, data)
        coll.objects.link(obj)
        data.sensor_fit = 'HORIZONTAL'
        data.clip_start, data.clip_end = 1.0 * self.theater.scale, 20000.0 * self.theater.scale
        matrices = [np.array(Matrix.LocRotScale(place, turn, None)) for place, turn, _t in self.cameras]
        bag, place, turn = drawn.key_matrices(obj, matrices, frames, obj.name)
        lens = np.array([data.sensor_width * 0.5 / t for _p, _q, t in self.cameras])
        away = np.linalg.norm(np.diff(place, axis=0), axis=1)
        usual = np.minimum(np.concatenate([away[:1], away[:-1]]), np.concatenate([away[1:], away[-1:]])) if len(away) else away
        about = np.abs((turn[1:] * turn[:-1]).sum(1))
        cuts = frames[:-1][(away > 4.0 * usual + 8.0 * self.theater.scale) | (about < 0.985)]
        _hold(bag, {"location", "rotation_quaternion"}, frames, cuts)
        lens_bag = build.action_on(data, 'CAMERA', data.name)[1]
        record.key(lens_bag, "lens", frames, lens[:, None])
        _hold(lens_bag, {"lens"}, frames, cuts)
        return obj

    def _make_actor(self, coll, member, rows, frames):
        shown = [r is not None for r in rows]
        source = bpy.data.objects.get(member.object)
        if source is None or not any(shown):
            return
        obj, parts = _copy_tree(source, coll, "%s %s" % (self.name, member.actor))
        rows = drawn.filled(rows)
        if member.puppet is not None:
            obj.rotation_mode = 'QUATERNION'
            record.key_poses(build.action_on(obj, 'OBJECT', obj.name)[1], obj, frames, rows)
        else:
            drawn.key_matrices(obj, [np.array(m) for m in rows], frames, obj.name)
        if member.puppet is not None:
            self._make_faces(member.puppet, source, obj, parts, rows, frames)
        for part in parts:
            drawn.show_when(part, shown, frames, "%s Shown" % part.name)

    def _make_faces(self, pup, source, obj, parts, rows, frames):
        """The mouth and the parts that bend, as shape keys on meshes of the take's own."""
        of = {o.name: p for o, p in zip([o for o in source.children_recursive if o.type != 'ARMATURE'], parts)}
        bent = {t.bends.mesh: (t.bends, [r.bent.get(i) or {} for r in rows]) for i, t in enumerate(pup.trees)
                if t.bends.mesh in of and any(i in r.bent for r in rows)}
        for name, part in of.items():
            if part.type == 'MESH' and (part.data.shape_keys is not None or name in bent):
                part.data = part.data.copy()  # its shape keys are the source's as well
                if part.data.shape_keys is not None:
                    part.data.shape_keys.animation_data_clear()
                    block = part.data.shape_keys.key_blocks.get(bend.KEY)
                    if block is not None:
                        part.shape_key_remove(block)

        def bag(keys, name):
            return drawn.bag_of(keys, 'KEY', name)
        if pup.talks:
            mouth.bake(obj, [r.mouth for r in rows], frames, self.name, bag)
        for name, (bends, shapes) in bent.items():
            bend.bake(bends, of[name], shapes, frames, self.name, bag)

    def _make_sound(self, coll, frames):
        samples = np.concatenate(self.sound) if self.sound else np.zeros((0, 2), np.int16)
        if not np.any(samples):
            return
        handle, path = tempfile.mkstemp(".wav", "sas_take_")
        os.close(handle)
        try:
            with wave.open(path, "wb") as out:
                out.setnchannels(2)
                out.setsampwidth(2)
                out.setframerate(audio.RATE)
                out.writeframes(samples.astype("<i2").tobytes())
            strips = compat.vse_strips(self.context.scene, create=True)
            strip = strips.new_sound(self.name, path, SOUND_CHANNEL, int(round(frames[0])))
            strip.sound.pack()
            strip.sound.name = self.name
            coll["sas_sound"] = strip.name
        finally:
            try:
                os.remove(path)
            except OSError:
                pass


def _copy_tree(source, coll, name):
    """A copy of an object and what hangs from it, with nothing that moves them. Returns it and all that shows."""
    copies = {}
    for obj in (source, *source.children_recursive):
        new = obj.copy()
        new.name = name if obj is source else "%s %s" % (name, obj.name)
        new.animation_data_clear()
        for mark in (presence.MARK, presence.HELD):
            if mark in new:
                del new[mark]
        new.constraints.clear()
        coll.objects.link(new)
        copies[obj] = new
    for obj, new in copies.items():
        if obj is source:
            new.parent = None
        elif obj.parent in copies:
            kept = obj.matrix_parent_inverse.copy()
            new.parent = copies[obj.parent]
            new.matrix_parent_inverse = kept
        for mod in new.modifiers:
            if getattr(mod, "object", None) in copies:
                mod.object = copies[mod.object]
        if new.type == 'ARMATURE':
            for bone in new.pose.bones:
                for c in list(bone.constraints):
                    bone.constraints.remove(c)
        new.hide_set(False)
        new.hide_render = False
        new.hide_viewport = new.type == 'ARMATURE'  # its bones would draw over it. what hangs from it still moves
    return copies[source], [o for o in copies.values() if o.type != 'ARMATURE']


# --------------------------------------------------------------------------
# Showing one or the other
# --------------------------------------------------------------------------

def _strip(scene, name):
    strips = compat.vse_strips(scene)
    return strips.get(name) if strips is not None and name else None


def show(scene, cs, on):
    """Show the take in place of what it was made from, or the other way round."""
    coll = cs.take
    if coll is None:
        return
    coll.hide_viewport = coll.hide_render = not on
    strip = _strip(scene, coll.get("sas_sound"))
    if strip is not None:
        strip.mute = not on
    strips = compat.vse_strips(scene)
    for s in strips if strips is not None else ():
        if s.name.startswith("SAS %s " % cs.event_name()):
            s.mute = on
    if on:
        if "sas_swapped" in coll:
            return
        hidden = [o for a in cs.actors if a.object is not None for o in (a.object, *a.object.children_recursive)]
        swapped = {"camera": scene.camera}
        for i, o in enumerate(dict.fromkeys(hidden)):
            presence.hold(o, presence.TAKE, True)
            swapped["object %d" % i] = o
            swapped["state %d" % i] = int(o.hide_viewport) | int(o.hide_render) << 1
            o.hide_viewport = o.hide_render = True
        for i, m in enumerate(m for m in scene.timeline_markers if m.camera is not None):
            swapped["marker %d" % i], swapped["at %d" % i] = m.camera, m.frame
            m.camera = None
        coll["sas_swapped"] = {k: v for k, v in swapped.items() if v is not None}
        scene.camera = next((o for o in coll.objects if o.type == 'CAMERA'), scene.camera)
        return
    swapped = coll.get("sas_swapped")
    if swapped is None:
        return
    for key in list(swapped.keys()):
        kind, _, i = key.partition(" ")
        thing = swapped[key]
        if kind == "object" and thing is not None:
            state = swapped.get("state " + i, 0)
            thing.hide_viewport, thing.hide_render = bool(state & 1), bool(state & 2)
            presence.hold(thing, presence.TAKE, False)
        elif kind == "marker" and thing is not None:
            for m in scene.timeline_markers:
                if m.frame == swapped.get("at " + i) and m.camera is None:
                    m.camera = thing
                    break
    if swapped.get("camera") is not None:
        scene.camera = swapped["camera"]
    del coll["sas_swapped"]


def remove(scene, cs):
    """Take a cutscene's take out of the file, and show the cutscene again."""
    coll = cs.take
    if coll is None:
        return
    show(scene, cs, False)
    strip = _strip(scene, coll.get("sas_sound"))
    if strip is not None:
        sound = strip.sound
        compat.vse_strips(scene).remove(strip)
        if sound is not None and not sound.users:
            bpy.data.sounds.remove(sound)
    drawn.discard(coll)
    cs.take = None
    cs.show_take = False


def make(context, library, cs, progress=None):
    """Bake a take at once. Returns its warnings."""
    bake = Bake(context, library, cs)
    for done in bake.run():
        if progress is not None:
            progress(done)
    return bake.warnings
