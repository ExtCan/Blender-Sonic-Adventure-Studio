# SPDX-License-Identifier: GPL-3.0-or-later
"""Play mode: Sonic Adventure's own program on the scene's collision, in the 3D viewport."""

import math
import time
import traceback

import blf
import bpy
from bpy.props import BoolProperty
from mathutils import Matrix

from ..collision import overlay
from ..core import compat, sa1
from ..disc import ops as disc_ops
from ..disc.gdi import DiscError
from . import record, view
from .input import XINPUT_BACK, XINPUT_LB, XINPUT_START, InputState
from .runner import FAILURES, Runner
from .stage import find_start

STEP = 1.0 / sa1.STEPS_PER_SECOND
#: what passes through to Blender while the view is the user's own
VIEW_EVENTS = {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM', 'MOUSEROTATE', 'NDOF_MOTION'}

#: the play mode running now, for the UI
ACTIVE = {"op": None}
#: the last recording, kept for baking after play mode ends
LAST_RECORDING = {"recorder": None, "model": None, "char": None}


class SAS_OT_play(bpy.types.Operator):
    """Play Sonic Adventure on the scene's collidable geometry. The game runs from your disc"""

    bl_idname = "sas.play"
    bl_label = "Play"
    bl_options = {'REGISTER'}

    from_cursor: BoolProperty(name="From 3D Cursor", default=False)

    @classmethod
    def poll(cls, context):
        if context.area is None or context.area.type != 'VIEW_3D' or ACTIVE["op"] is not None:
            return False
        if not disc_ops.disc_path(context):
            cls.poll_message_set("Play mode runs the game from your disc: choose your Sonic Adventure .gdi first")
            return False
        return True

    # ------------------------------------------------------------------ setup

    def invoke(self, context, event):
        scene = context.scene
        self.settings = settings = scene.sas.play
        if context.mode != 'OBJECT' and context.active_object is not None:
            bpy.ops.object.mode_set(mode='OBJECT')
        start = None if self.from_cursor else find_start(context, settings)
        character = settings.character
        if start is not None and start.sas.start_character != 'SCENE':
            character = start.sas.start_character
        context.window.cursor_set('WAIT')
        try:
            self.runner = Runner(context, disc_ops.get_library(context), character, start, self.from_cursor)
        except (DiscError, *FAILURES) as exc:
            self.report({'ERROR'}, "Can't play: %s" % exc)
            return {'CANCELLED'}
        finally:
            context.window.cursor_set('DEFAULT')
        stage = self.runner.stage
        if not stage.colliders:
            self.report({'WARNING'}, "Nothing is collidable: mark objects Collidable in the SAS panel")
        for text in self.runner.warnings:
            self.report({'WARNING'}, text)
        if settings.record_on_start:
            self.runner.record()
        self.input = InputState()
        self.paused = False
        self.cutscene = None
        self.message = ("%s. %s" % (sa1.CHARACTER_BY_KEY[character][1], stage.stats()), 240)

        self.area = context.area
        self._keep_view(context)
        self.last_time = time.perf_counter()
        self.accum = 0.0
        self.timer = context.window_manager.event_timer_add(STEP, window=context.window)
        self.draw_handles = [bpy.types.SpaceView3D.draw_handler_add(f, (self,), 'WINDOW', when)
                             for f, when in ((_draw_effects, 'POST_VIEW'), (_draw_hud, 'POST_PIXEL'))]
        self.drawing_failed = None
        if not self.runner.listen():
            self.report({'WARNING'}, "There is no sound device to play on")
        ACTIVE["op"] = self
        overlay.playing = True
        context.window_manager.modal_handler_add(self)
        self._show(context)
        return {'RUNNING_MODAL'}

    def _keep_view(self, context):
        """Remember the view and the scene's camera, and set them up to follow the game's."""
        self.view = view.GameView(self.area, self.settings.show_textures)
        rv3d = self.area.spaces.active.region_3d
        self.camera_saved = None
        mode = self.settings.camera_mode
        if mode == 'VIEW':
            rv3d.view_perspective = 'PERSP'
        elif mode == 'CAMERA':
            scene = context.scene
            if scene.camera is None:
                scene.camera = bpy.data.objects.new("SAS Play Camera", bpy.data.cameras.new("SAS Play Camera"))
                scene.collection.objects.link(scene.camera)
            cam = scene.camera
            self.camera_saved = (cam.name, cam.matrix_world.copy(), cam.data.lens)
            rv3d.view_perspective = 'CAMERA'

    # ------------------------------------------------------------------ loop

    def modal(self, context, event):
        if context.area is None or self.area is None or not self.area.spaces:
            return self._finish(context, cancelled=True)
        et = event.type
        pressed = event.value == 'PRESS'
        if et == 'TIMER':
            try:
                return self._tick(context)
            except FAILURES as exc:
                self.report({'ERROR'}, "The game stopped: %s" % exc)
                return self._finish(context, cancelled=True)
            except Exception:
                self._finish(context, cancelled=True)  # nothing of it may stay behind
                raise
        if et == 'ESC' and pressed:
            return self._finish(context)
        if self.cutscene is not None:
            if et in {'SPACE', 'RET'} and pressed:
                self._end_cutscene(context)
            return {'RUNNING_MODAL'}
        if et == 'P' and pressed:
            self.paused = not self.paused
        elif et == 'R' and pressed:
            self._respawn()
        elif et == 'TAB' and pressed:
            self._toggle_record()
        elif et == 'H' and pressed:
            self.settings.show_hud = not self.settings.show_hud
        elif et == 'F1' and pressed:
            self.settings.show_help = not self.settings.show_help
        elif not self.input.key_event(event) and self.settings.camera_mode == 'FREE' and et in VIEW_EVENTS:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def _tick(self, context):
        if self.cutscene is not None:
            self._cutscene_tick(context)
            return {'RUNNING_MODAL'}
        now = time.perf_counter()
        dt = min(0.25, now - self.last_time)
        self.last_time = now
        if self.paused:
            if self.settings.use_gamepad and self.input.sample(self.settings)[5] & XINPUT_START:
                self.paused = False
        else:
            self.accum += dt * self.settings.time_scale
            steps = 0
            while self.accum >= STEP and steps < 5 and self.cutscene is None and not self.paused:
                self._step(context)
                self.accum -= STEP
                steps += 1
            if steps == 5:
                self.accum = 0.0  # too slow to keep up: slow down rather than skip
            if steps:
                self._show(context)
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _step(self, context):
        x, y, held, left, right, pressed = self.input.sample(self.settings)
        if pressed & XINPUT_BACK:
            self._respawn()
        if pressed & XINPUT_START:
            self.paused = True
        if pressed & XINPUT_LB:
            self._toggle_record()
        facing = None
        if self.settings.camera_mode == 'FREE':
            facing = self.area.spaces.active.region_3d.view_rotation
        for kind, name in self.runner.step(context, x, y, held, left, right, facing):
            if kind == 'RESTART':
                self.message = ("Back to the last checkpoint", 90)
            elif kind == 'TRIGGER':
                self._trigger(context, name)

    def _respawn(self):
        self.runner.respawn()
        self.message = ("Back to the last checkpoint", 90)

    def _trigger(self, context, name):
        sas = bpy.data.objects[name].sas
        if sas.trigger_message:
            self.message = (sas.trigger_message, 180)
        if sas.trigger_cutscene:
            self._start_cutscene(context, sas.trigger_cutscene)

    # -------------------------------------------------------------- cutscenes

    def _start_cutscene(self, context, name):
        scene = context.scene
        cs = next((c for c in scene.sas.cutscenes if c.name == name), None)
        if cs is None:
            self.message = ("No cutscene named '%s'" % name, 120)
            return
        from ..cutscene import timeline
        start, end = timeline.frame_range(scene, cs)
        self.cutscene = (cs.name, end, scene.frame_current)
        scene.frame_set(start)
        rv3d = self.area.spaces.active.region_3d
        if scene.camera is not None and rv3d is not None:
            self._view_before_cut = rv3d.view_perspective
            rv3d.view_perspective = 'CAMERA'
        self.cut_last = time.perf_counter()
        self.cut_accum = 0.0
        self.message = ("Cutscene: %s  (Space to skip)" % cs.name, 120)

    def _cutscene_tick(self, context):
        scene = context.scene
        _name, end, _frame_before = self.cutscene
        fps = scene.render.fps / scene.render.fps_base
        now = time.perf_counter()
        self.cut_accum += now - self.cut_last
        self.cut_last = now
        advance = int(self.cut_accum * fps)
        if advance:
            self.cut_accum -= advance / fps
            nxt = scene.frame_current + advance
            if nxt >= end:
                self._end_cutscene(context)
                return
            scene.frame_set(nxt)
        self.area.tag_redraw()

    def _end_cutscene(self, context):
        if self.cutscene is None:
            return
        scene = context.scene
        _name, _end, frame_before = self.cutscene
        self.cutscene = None
        scene.frame_set(frame_before)
        rv3d = self.area.spaces.active.region_3d
        if rv3d is not None and hasattr(self, "_view_before_cut"):
            rv3d.view_perspective = self._view_before_cut
        self.last_time = time.perf_counter()
        self.accum = 0.0

    # ----------------------------------------------------------------- output

    def _show(self, context):
        self.runner.show()
        mode = self.settings.camera_mode
        if mode == 'FREE':
            return
        place, turn, tangent = self.runner.camera()
        if mode == 'VIEW':
            self.view.follow(place, turn, tangent, self.runner.scale)
        else:
            cam = context.scene.camera
            if cam is not None:
                cam.matrix_world = Matrix.LocRotScale(place, turn, None)
                cam.data.lens = sa1.lens_for_horizontal_fov(cam.data, context.scene, 2.0 * math.atan(tangent))

    def _toggle_record(self):
        rec = self.runner.recorder
        if rec.active:
            rec.stop()
            self._keep_recording()
            self.message = ("Recording stopped: %d steps. Bake it from the Play panel" % len(rec.poses), 180)
        else:
            self.runner.record()
            self.message = ("Recording", 90)

    def _keep_recording(self):
        LAST_RECORDING.update(recorder=self.runner.recorder, model=self.runner.model, char=self.runner.char)

    def _finish(self, context, cancelled=False):
        ACTIVE["op"] = None
        overlay.playing = False
        if self.cutscene is not None:
            self._end_cutscene(context)
        if self.timer is not None:
            context.window_manager.event_timer_remove(self.timer)
            self.timer = None
        for handle in self.draw_handles:
            bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
        self.draw_handles = []
        rec = self.runner.recorder
        if rec.poses:
            rec.stop()
            self._keep_recording()
        self.runner.finish(context)
        self.view.restore(self.settings.camera_mode != 'FREE')
        if self.camera_saved is not None:
            cam = bpy.data.objects.get(self.camera_saved[0])
            if cam is not None:
                cam.matrix_world = self.camera_saved[1]
                cam.data.lens = self.camera_saved[2]
        if rec.poses:
            self.report({'INFO'}, "Recorded %d steps: use Bake Recording in the Play panel" % len(rec.poses))
        return {'CANCELLED'} if cancelled else {'FINISHED'}


# --------------------------------------------------------------------------
# HUD
# --------------------------------------------------------------------------

def _draw_effects(op):
    try:
        if bpy.context.area == op.area and op.settings.show_effects and op.cutscene is None:
            op.runner.screen.draw_world()
    except Exception:  # pylint: disable=broad-except
        op.drawing_failed = traceback.format_exc()


def _draw_hud(op):
    try:
        if bpy.context.area != op.area:
            return
        s = op.settings
        region = bpy.context.region
        if s.show_hud and op.cutscene is None:
            op.runner.screen.draw_flat(*view.below_headers(op.area, *view.game_screen(op.area, region)))
        font = 0
        ui = bpy.context.preferences.system.ui_scale
        if op.message is not None:
            text, ttl = op.message
            if ttl > 0:
                blf.size(font, int(20 * ui))
                w, h = blf.dimensions(font, text)
                x = (region.width - w) / 2
                y = region.height * 0.18
                view.box(x - 14 * ui, y - 10 * ui, w + 28 * ui, h + 20 * ui, (0.0, 0.0, 0.2, 0.6))
                blf.color(font, 1.0, 1.0, 1.0, 1.0)
                blf.position(font, x, y, 0)
                blf.draw(font, text)
                op.message = (text, ttl - 1)
        if not s.show_help:
            return
        lines = ["SONIC ADVENTURE  -  %s" % sa1.CHARACTER_BY_KEY[op.runner.character][1].upper()] + op.runner.status()
        if op.runner.recorder.active:
            lines.append("REC  %d steps" % len(op.runner.recorder.poses))
        if op.paused:
            lines.append("PAUSED")
        lines.append("WASD move  Space jump (A)  Shift action (B)  Q/E camera  R respawn")
        lines.append("Tab record  P pause  H HUD  F1 this help  Esc quit")
        blf.size(font, int(12 * ui))
        # the game's own HUD has the left side
        y = (len(lines) * 17 + 2) * ui
        for i, line in enumerate(lines):
            blf.color(font, *((1.0, 0.85, 0.1, 1.0) if i == 0 else (1.0, 1.0, 1.0, 1.0) if i == 1 else (0.85, 0.9, 1.0, 0.9)))
            blf.position(font, region.width - blf.dimensions(font, line)[0] - 16 * ui, y, 0)
            blf.draw(font, line)
            y -= 17 * ui
    except Exception:  # pylint: disable=broad-except
        op.drawing_failed = traceback.format_exc()


# --------------------------------------------------------------------------
# Helper operators
# --------------------------------------------------------------------------

class SAS_OT_add_player_start(bpy.types.Operator):
    """Add a Player Start at the 3D cursor"""

    bl_idname = "sas.add_player_start"
    bl_label = "Add Player Start"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        scale = context.scene.sas.unit_scale
        obj = bpy.data.objects.new("SAS Player Start", None)
        # the player starts facing the start's local +Y arrow
        obj.empty_display_type = 'ARROWS'
        obj.empty_display_size = 10.0 * scale
        obj.location = context.scene.cursor.location
        obj.sas.role = 'PLAYER_START'
        context.collection.objects.link(obj)
        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {'FINISHED'}


class SAS_OT_bake_recording(bpy.types.Operator):
    """Keyframe the last play mode recording onto the model, from the current frame"""

    bl_idname = "sas.bake_recording"
    bl_label = "Bake Recording"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        rec = LAST_RECORDING["recorder"]
        return ACTIVE["op"] is None and rec is not None and bool(rec.poses)

    def execute(self, context):
        rec = LAST_RECORDING["recorder"]
        model = bpy.data.objects.get(LAST_RECORDING["model"] or "")
        if model is None:
            self.report({'ERROR'}, "The recorded model is gone")
            return {'CANCELLED'}
        keyed = rec.bake(context.scene, model, context.scene.sas.play)
        context.scene.frame_set(context.scene.frame_current)
        self.report({'INFO'}, "Baked %d frames onto %s" % (keyed, model.name))
        if rec.effects is not None and rec.effects.full is not None and context.scene.sas.play.bake_effects:
            self.report({'WARNING'}, "Its effects end after %d seconds: there was no room for more" % (rec.effects.full // 60))
        return {'FINISHED'}


class SAS_OT_game_colors(bpy.types.Operator):
    """Have the scene show and render colors as they are. Blender's own choice, AgX, greys the game's bright ones out"""

    bl_idname = "sas.game_colors"
    bl_label = "Use The Game's Colors"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        if not compat.plain_colors(context.scene):
            self.report({'ERROR'}, "This color setup has no Standard view transform")
            return {'CANCELLED'}
        return {'FINISHED'}


class SAS_OT_recording_to_cutscene(bpy.types.Operator):
    """Bake the last recording and add the model to the active cutscene as an actor that follows it"""

    bl_idname = "sas.recording_to_cutscene"
    bl_label = "Recording To Cutscene"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        rec = LAST_RECORDING["recorder"]
        return ACTIVE["op"] is None and rec is not None and bool(rec.poses) and len(context.scene.sas.cutscenes) > 0

    def execute(self, context):
        scene = context.scene
        rec, char = LAST_RECORDING["recorder"], LAST_RECORDING["char"]
        model = bpy.data.objects.get(LAST_RECORDING["model"] or "")
        if model is None:
            self.report({'ERROR'}, "The recorded model is gone")
            return {'CANCELLED'}
        cs = scene.sas.cutscenes[scene.sas.active_cutscene]
        start_frame = scene.frame_current
        rec.bake(scene, model, scene.sas.play, start_frame)
        actor = next((a for a in cs.actors if a.object == model), None)
        if actor is None:
            actor = cs.actors.add()
            actor.name = sa1.c_identifier(model.name, "actor")
            actor.object = model
            taken = {a.player_index for a in cs.actors if a.kind in sa1.PLAYER_KINDS}
            actor.kind = 'NEW_PLAYER' if 0 in taken else 'PLAYER'
            actor.player_index = next(i for i in range(8) if i not in taken) if len(taken) < 8 else 7
            actor.character = char.key
            actor.forward_axis = '-X'
        actor.transform_export = 'PATH'
        actor.pose_export = 'BAKE'
        scene.frame_set(start_frame)
        self.report({'INFO'}, "%s follows the recording, pose by pose" % model.name)
        return {'FINISHED'}


classes = (
    SAS_OT_play,
    SAS_OT_add_player_start,
    SAS_OT_bake_recording,
    SAS_OT_game_colors,
    SAS_OT_recording_to_cutscene,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    op = ACTIVE.get("op")
    if op is not None:
        try:
            op._finish(bpy.context, cancelled=True)
        except (ValueError, TypeError, AttributeError, ReferenceError, RuntimeError):
            ACTIVE["op"] = None
            overlay.playing = False
    LAST_RECORDING.update(recorder=None, model=None, char=None)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
