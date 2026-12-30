# SPDX-License-Identifier: GPL-3.0-or-later
"""Keeps a run, step by step, and turns it into keyframes."""

import bpy
import numpy as np

from ..core import sa1
from ..disc import build, ninja

RECORDED = "sas_recording"  # marks an action that recordings are baked into, and the effects' collections


class Recorder:
    def __init__(self):
        self.poses = []
        self.active = False
        self.effects = None

    def start(self, effects=None):
        """effects is a drawn.Keeper for what else the game draws."""
        self.poses = []
        self.active = True
        self.effects = effects

    def stop(self):
        self.active = False

    def add(self, pose, draws=None):
        """A step's pose, and all it drew. Steps the game doesn't draw the player in hold the one before."""
        if self.active:
            pose = pose or (self.poses[-1] if self.poses else None)
            if pose is not None:
                self.poses.append(pose)
                if self.effects is not None and draws is not None:
                    self.effects.keep(len(self.poses) - 1, draws)
                    self.effects.keep_effects(len(self.poses) - 1)

    def frames(self, scene, every=1):
        """[(frame from the start, step)] at the scene's frame rate."""
        ratio = sa1.STEPS_PER_SECOND / (scene.render.fps / scene.render.fps_base)
        last = len(self.poses) - 1
        return [(f, min(last, int(round(f * ratio)))) for f in range(0, int(last / ratio) + 1, max(1, every))]

    def segments(self):
        """[(first step, the step after its last, the game's action, frames it plays a step)]"""
        out = []
        first = 0
        for i in range(1, len(self.poses) + 1):
            if i < len(self.poses) and self.poses[i].action == self.poses[first].action:
                continue
            shown = np.array([p.frame for p in self.poses[first:i]])
            ahead = np.diff(shown)
            ahead = ahead[ahead > 0.0]
            out.append((first, i, self.poses[first].action, float(np.median(ahead)) if len(ahead) else 0.5))
            first = i
        return out

    def bake(self, scene, armature, settings, start=None):
        """Key the run onto the armature from a frame on. Returns how many frames were keyed."""
        if not self.poses:
            return 0
        start = scene.frame_current if start is None else start
        picked = self.frames(scene, settings.keyframe_every)
        frames = np.array([start + f for f, _s in picked], np.float64)
        poses = [self.poses[s] for _f, s in picked]
        key_poses(_recording_bag(armature), armature, frames, poses, settings.bake_pose)
        scene.frame_end = max(scene.frame_end, int(frames[-1]))
        if self.effects is not None and settings.bake_effects:
            self._bake_effects(scene, armature, start)
        return len(frames)

    def _bake_effects(self, scene, armature, start):
        """Make objects of what else the game drew, on every frame of the run."""
        from . import drawn
        per_step = scene.render.fps / scene.render.fps_base / sa1.STEPS_PER_SECOND
        if per_step > 1.0:
            steps = list(range(len(self.poses)))
            frames = start + np.array(steps) * per_step
        else:
            steps = [s for _f, s in self.frames(scene)]
            frames, per_step = start + np.arange(len(steps), dtype=np.float64), 1.0
        end = float(frames[-1])
        for coll in list(bpy.data.collections):
            if coll.get(RECORDED) == armature.name and coll["sas_from"] <= end and coll["sas_to"] >= start:
                drawn.discard(coll)  # of a run that this one takes the place of
        coll = bpy.data.collections.new("%s Recording" % armature.name)
        coll[RECORDED], coll["sas_from"], coll["sas_to"] = armature.name, float(start), end
        scene.collection.children.link(coll)
        self.effects.make(coll, frames, steps, drawn.step_group("%s Step" % coll.name, float(frames[0]), per_step))
        if not coll.objects:
            bpy.data.collections.remove(coll)


def key_poses(bag, armature, frames, poses, bones=True):
    """Key Poses onto an armature, one at each frame."""
    place = np.array([p.matrix.to_translation() for p in poses])
    turns = []
    mode = armature.rotation_mode
    for p in poses:
        q = p.matrix.to_quaternion()
        if mode == 'QUATERNION':
            if turns and q.dot(turns[-1]) < 0.0:
                q.negate()
            turns.append(q)
        elif mode == 'AXIS_ANGLE':
            axis, angle = q.to_axis_angle()
            turns.append((angle, *axis))
        else:
            turns.append(q.to_euler(mode, turns[-1]) if turns else q.to_euler(mode))
    path = {'QUATERNION': "rotation_quaternion", 'AXIS_ANGLE': "rotation_axis_angle"}.get(mode, "rotation_euler")
    key(bag, "location", frames, place)
    key(bag, path, frames, np.array([tuple(t) for t in turns]))
    if bones:
        place, turn, scale = (np.array([getattr(p, k) for p in poses]) for k in ("place", "turn", "scale"))
        # q and -q are one turn: stay on the side of the frame before
        flips = (turn[1:] * turn[:-1]).sum(2) < 0.0
        turn[1:] *= np.where(np.cumsum(flips, axis=0) % 2, -1.0, 1.0)[:, :, None]
        for i, bone in enumerate(armature.pose.bones):
            path = 'pose.bones["%s"].' % bpy.utils.escape_identifier(bone.name)
            key(bag, path + "location", frames, place[:, i])
            key(bag, path + "rotation_quaternion", frames, turn[:, i])
            key(bag, path + "scale", frames, scale[:, i])


def _recording_bag(armature):
    """The F-Curves of the armature's recording. Its first gets an action of its own: the disc's stay as they are."""
    from ..disc.characters import assign_action
    ad = armature.animation_data
    action = ad.action if ad is not None else None
    if action is None or not action.get(RECORDED):
        action = bpy.data.actions.new("%s Recording" % armature.name)
        action[RECORDED] = True
        bag = build.channelbag(action, armature.name)
        assign_action(armature, action, pose=False)
        return bag
    if hasattr(action, "slots") and len(action.slots):
        return action.layers[0].strips[0].channelbag(action.slots[0], ensure=True)
    return action


def key(bag, path, frames, values):
    """Key a property's parts, in place of what is keyed between the first frame and the last."""
    for i in range(values.shape[1]):
        column = values[:, i]
        at, to = frames, column
        if np.ptp(column) < 1e-6:
            at, to = frames[[0, -1]] if len(frames) > 1 else frames, column[[0, -1]] if len(frames) > 1 else column
        curve = bag.fcurves.find(path, index=i)
        if curve is not None and len(curve.keyframe_points):
            old = np.empty(len(curve.keyframe_points) * 2, np.float32)
            curve.keyframe_points.foreach_get("co", old)
            old = old.reshape(-1, 2)
            old = old[(old[:, 0] < frames[0] - 0.01) | (old[:, 0] > frames[-1] + 0.01)]
            at, to = np.concatenate([old[:, 0], at]), np.concatenate([old[:, 1], to])
            order = np.argsort(at, kind="stable")
            at, to = at[order], to[order]
        if curve is not None:
            bag.fcurves.remove(curve)
        build.key_curve(bag, path, i, at, to)


def disc_action(char, address):
    """The scene's action for one of the game's, or None."""
    known = next((a for a in char.actions if a.address & ninja.ADDRESS_MASK == address), None)
    if known is None:
        return None, ""
    found = next((a for a in bpy.data.actions
                  if a.get("sas_character") == char.key and a.get("sas_symbol") == known.symbol), None)
    return found, known.symbol
