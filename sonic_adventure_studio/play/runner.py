# SPDX-License-Identifier: GPL-3.0-or-later
"""Sonic Adventure running in the scene: the disc's program on the scene's
collision, its player on the disc's model. The operator in ops.py gives it
the pad and a clock.
"""

import math

import bpy
import numpy as np
from mathutils import Matrix, Vector

from ..core import sa1
from ..disc import build, characters
from ..game import cpu, machine
from ..game.session import ADDRESS, Session
from . import bend, drawn, puppet, record, screen, stage

FAILURES = (machine.GameError, cpu.CpuError)


#: how much of its effects a recording keeps, in bytes: a minute and a half of the most there are, many minutes of the usual
MOST_EFFECTS = 1 << 30


class Runner:
    def __init__(self, context, library, character, start=None, cursor=False):
        scene = context.scene
        self.scene_name = scene.name
        self.settings = scene.sas.play
        self.scale = scene.sas.unit_scale
        self.character = character
        self.region = library.region
        self.session = self.scenery = self.screen = self.recorder = None
        self.music = None
        self.char = library.character(character)
        model = characters.find(character, scene)
        if model is None or not puppet.Puppet.fits(model, self.char) or model.get("sas_scale", 1.0) != self.scale:
            model, _char = characters.load(context, library, character, self.scale)
        self.model = model.name
        skip = {model.name} | {o.name for o in model.children_recursive}
        self.stage = stage.Stage(context, start, cursor, skip)
        self.saved = _ModelState(model)
        self.frame_before = scene.frame_current
        self.hidden = []
        try:
            self.session = Session(library.file("1ST_READ.BIN"), library.info["game"], library.play_file,
                                   self.stage.level, character, read_voice=library.voice,
                                   super_at=library.super_at, flags=self.settings.upgrade_flags(character))
            if self.settings.camera_mode != 'VIEW':
                self.session.draw_everything(True)
            self.session.start()
            # Super Sonic's model is in memory from here on
            self.puppet = puppet.Puppet(model, self.char, self.session, self.scale)
            self.scenery = puppet.Scenery(self.session, library, self.scale)
            self.session.step()  # a step with all of its joints told
            self.screen = screen.Screen(self.session, self.scale)
            self._sound()
        except Exception:
            self.finish(context)
            raise
        self._hide_markers(context)
        self.recorder = record.Recorder()
        self.time = 0.0  # on the timeline, in frames from where it was
        self.pose = None
        self.player = None
        self.look()

    @property
    def warnings(self):
        out = list(self.stage.level.warnings)
        if self.region != "us":
            out.append("Play mode has only been tried with the US disc so far")
        return out

    # the scene -----------------------------------------------------------------
    def _hide_markers(self, context):
        """The game draws its own rings and springs where the scene's markers are."""
        for name in self.stage.markers:
            obj = bpy.data.objects.get(name)
            if obj is not None and obj.visible_get(view_layer=context.view_layer):
                obj.hide_set(True)
                self.hidden.append(name)

    def _advance_timeline(self, context):
        scene = context.scene
        self.time += scene.render.fps / scene.render.fps_base / sa1.STEPS_PER_SECOND
        length = max(1, scene.frame_end - scene.frame_start + 1)
        at = scene.frame_start + (self.frame_before - scene.frame_start + self.time) % length
        scene.frame_set(int(at), subframe=at % 1.0)

    # sound ---------------------------------------------------------------------
    def _sound(self):
        """Follow the settings' music and volumes."""
        p, audio = self.settings, self.session.audio
        audio.volumes(p.effects_volume, p.music_volume)
        audio.pace = p.time_scale
        if p.music != self.music:
            self.music = p.music
            self.session.music(None if p.music == 'NONE' else sa1.MUSIC_IDS.index(p.music))

    def listen(self):
        """Play the game's sound on the computer's device, if the settings have it. Returns whether it does."""
        if self.settings.use_sound:
            return self.session.audio.open()
        self.session.audio.close()
        return True

    # playing -------------------------------------------------------------------
    def step(self, context, x=0.0, y=0.0, held=0, left=0, right=0, view=None):
        """A step of the game with the pad as given. view is where a view of the user's own faces, if they have one.

        Returns [(what happened, detail)]."""
        if self.stage.moving:
            if self.settings.play_timeline:
                self._advance_timeline(context)
            self.stage.move(context, self.session)
        if view is not None and (x or y):
            x, y = self._turn_stick(x, y, view)
        self.session.set_stick(x, y, held, left, right)
        events = []
        self._sound()
        if self.session.step():
            events.append(('RESTART', ""))
            self.music = None  # a new life starts its music over
        self.look()
        if self.recorder.active and self.recorder.effects is not None:
            self.screen.take(self.drawn)
        self.recorder.add(self.pose, self.drawn)
        if self.player is not None and self.stage.triggers:
            consts = sa1.character_constants(self.character)
            events += [('TRIGGER', n) for n in self.stage.touched(self.player.center, consts["radius"])]
        return events

    def look(self):
        """Take in what the game has just drawn."""
        self.player = self.session.read_player()
        self.drawn = self.session.draws()
        self.pose = self.puppet.capture(self.drawn, self.player)

    def record(self):
        """Start a recording: of the player and of what else the game draws."""
        self.recorder.start(drawn.Keeper("%s Recording" % self.model, self.scenery, self.screen, MOST_EFFECTS))

    def show(self):
        self.puppet.show(self.pose)
        self.screen.take(self.drawn)
        self.scenery.show(self.drawn)

    def respawn(self):
        self.session.respawn()
        self.music = None
        self.look()

    # the camera ----------------------------------------------------------------
    def camera(self):
        """(place, rotation, tangent of half its horizontal view) of the game's camera, in Blender's axes."""
        c = self.session.camera()
        turn = Matrix((build.TO_BLENDER @ c.axes.T).tolist())
        return Vector(build.TO_BLENDER @ c.pos * self.scale), turn.to_quaternion(), c.tangent

    def _turn_stick(self, x, y, view):
        """The game takes the stick from its own camera: turn it by what the view is turned from that."""
        _place, own, _tangent = self.camera()
        a = facing(view) - facing(own)
        return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)

    def status(self):
        """Lines for the screen."""
        out = []
        if self.player is not None:
            action = next((a for a in self.char.actions if a.address & ADDRESS == self.player.action), None)
            out.append("SPEED  %.2f   %s" % (float(np.linalg.norm(self.player.speed)), action.name if action else ""))
        return out

    # leaving -------------------------------------------------------------------
    def finish(self, context):
        """Put the scene back, but for the model where the settings leave it."""
        if self.recorder is not None and self.recorder.effects is not None:
            self.recorder.effects.let_go()
        if self.scenery is not None:
            self.scenery.remove()
            self.scenery = None
        for name in self.hidden:
            obj = bpy.data.objects.get(name)
            if obj is not None:
                obj.hide_set(False)
        self.hidden = []
        scene = context.scene
        if scene.frame_current != self.frame_before and self.stage.moving and self.settings.play_timeline:
            scene.frame_set(self.frame_before)
        model = bpy.data.objects.get(self.model)
        if model is not None:
            self.saved.put_back(model, self.settings.restore_on_exit or self.session is None)
        if self.session is not None:
            self.session.close()
            self.session = None


def facing(rotation):
    """The way a view looks along the ground, as an angle about z: up counts for a view from above."""
    d = rotation @ Vector((0.0, 1.0, -1.0))
    return math.atan2(d.y, d.x)


class _ModelState:
    """The model as it was: its place, pose and action. Its action is off while the game poses it."""

    def __init__(self, obj):
        self.matrix = obj.matrix_world.copy()
        bones = obj.pose.bones
        self.pose = {}
        for key, size in (("location", 3), ("rotation_quaternion", 4), ("scale", 3)):
            values = np.empty(len(bones) * size, np.float32)
            bones.foreach_get(key, values)
            self.pose[key] = values
        self.hidden = obj.hide_get()
        self.faces = bend.Faces(obj)
        ad = obj.animation_data
        self.action = ad.action.name if ad is not None and ad.action is not None else None
        self.slot = getattr(ad, "action_slot_handle", None) if self.action else None
        self.tracks = [t.name for t in ad.nla_tracks if not t.mute] if ad is not None else []
        if ad is not None:
            ad.action = None
            for t in ad.nla_tracks:
                t.mute = True
        if self.hidden:
            obj.hide_set(False)

    def put_back(self, obj, place):
        self.faces.put_back()
        ad = obj.animation_data
        if ad is not None:
            for name in self.tracks:
                if name in ad.nla_tracks:
                    ad.nla_tracks[name].mute = False
        if not place:
            return
        action = bpy.data.actions.get(self.action) if self.action else None
        if action is not None:
            ad.action = action
            if self.slot is not None:
                slot = next((s for s in action.slots if s.handle == self.slot), None)
                if slot is not None:
                    ad.action_slot = slot
        obj.matrix_world = self.matrix
        for key, values in self.pose.items():
            obj.pose.bones.foreach_set(key, values)
        obj.update_tag(refresh={'OBJECT', 'DATA'})
        if self.hidden:
            obj.hide_set(True)
