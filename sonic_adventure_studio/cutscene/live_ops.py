# SPDX-License-Identifier: GPL-3.0-or-later
"""Operators that have the game play a cutscene: live in the viewport, or baked as a take."""

import time
import traceback

import blf
import bpy
from bpy.props import BoolProperty

from ..collision import overlay
from ..core import sa1
from ..disc import ops as disc_ops
from ..disc.gdi import DiscError
from ..play import ops as play_ops
from ..play import view
from . import live, preview, take

STEP = 1.0 / sa1.EVENT_STEPS_PER_SECOND
#: the longest that a take is baked at a time before Blender gets to draw, in seconds
SLICE = 0.1


def _tell(op, warnings, most=6):
    for text in warnings[:most]:
        op.report({'WARNING'}, text)
    if len(warnings) > most:
        op.report({'WARNING'}, "%d more in the system console" % (len(warnings) - most))
        print("SAS: " + "\nSAS: ".join(warnings))


class _NeedsGame:
    @classmethod
    def poll(cls, context):
        if preview.active_cutscene(context.scene) is None or play_ops.ACTIVE["op"] is not None:
            return False
        if not disc_ops.disc_path(context):
            cls.poll_message_set("The game plays it from your disc: choose your Sonic Adventure .gdi first")
            return False
        return True


def _object_mode(context):
    if context.mode != 'OBJECT' and context.active_object is not None:
        bpy.ops.object.mode_set(mode='OBJECT')


class SAS_OT_cutscene_play_game(_NeedsGame, bpy.types.Operator):
    """Have the game itself play the cutscene in this view, from your disc: its poses, camera, text, effects and sound"""

    bl_idname = "sas.cutscene_play_game"
    bl_label = "Play In The Game"
    bl_options = {'REGISTER'}

    from_current: BoolProperty(name="From Current Frame", description="Start showing it at the current frame",
                               default=False, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D' and super().poll(context)

    def invoke(self, context, _event):
        scene = context.scene
        cs = preview.active_cutscene(scene)
        _object_mode(context)
        from . import timeline
        first = timeline.frame_to_step(scene, cs, scene.frame_current) if self.from_current else 0
        context.window.cursor_set('WAIT')
        try:
            self.theater = th = live.Theater(context, disc_ops.get_library(context), cs)
            while th.going and th.step_now < min(first, cs.length - 1) - 1 and first > 0:
                th.step(context)
        except (DiscError, ValueError, *live.FAILURES) as exc:
            if getattr(self, "theater", None) is not None:
                self.theater.finish(context)
            self.report({'ERROR'}, "Can't play it: %s" % exc)
            return {'CANCELLED'}
        finally:
            context.window.cursor_set('DEFAULT')
        _tell(self, th.warnings)
        self.settings = scene.sas.play
        if self.settings.use_sound and not th.session.audio.open():
            self.report({'WARNING'}, "There is no sound device to play on")
        self.area = context.area
        self.view = view.GameView(self.area, self.settings.show_textures)
        self.paused = False
        self.drawing_failed = None
        self.last_time, self.accum = time.perf_counter(), STEP
        self.timer = context.window_manager.event_timer_add(STEP / 2, window=context.window)
        self.draw_handles = [bpy.types.SpaceView3D.draw_handler_add(f, (self,), 'WINDOW', when)
                             for f, when in ((_draw_world, 'POST_VIEW'), (_draw_flat, 'POST_PIXEL'))]
        play_ops.ACTIVE["op"] = self
        overlay.playing = True
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if context.area is None or self.area is None or not self.area.spaces:
            return self._finish(context, cancelled=True)
        if event.type == 'TIMER':
            try:
                return self._tick(context)
            except live.FAILURES as exc:
                self.report({'ERROR'}, "The game stopped: %s" % exc)
                return self._finish(context, cancelled=True)
            except Exception:
                self._finish(context, cancelled=True)  # nothing of it may stay behind
                raise
        if event.value == 'PRESS':
            if event.type == 'ESC':
                return self._finish(context)
            if event.type in {'SPACE', 'P'}:
                self.paused = not self.paused
                self.theater.session.audio.close()
                if not self.paused and self.settings.use_sound:
                    self.theater.session.audio.open()
                self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _tick(self, context):
        now = time.perf_counter()
        dt, self.last_time = min(0.25, now - self.last_time), now
        if self.paused:
            return {'RUNNING_MODAL'}
        self.accum += dt
        steps = 0
        while self.accum >= STEP and steps < 4:
            self.accum -= STEP
            steps += 1
            if not self.theater.step(context):
                return self._finish(context)
        if steps == 4:
            self.accum = 0.0  # too slow to keep up: slow down rather than skip
        if steps:
            self.theater.show()
            self.view.follow(*self.theater.camera(), self.theater.scale)
            self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _finish(self, context, cancelled=False):
        play_ops.ACTIVE["op"] = None
        overlay.playing = False
        if self.timer is not None:
            context.window_manager.event_timer_remove(self.timer)
            self.timer = None
        for handle in self.draw_handles:
            bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
        self.draw_handles = []
        _tell(self, self.theater.left_out)
        self.theater.finish(context)
        self.view.restore()
        return {'CANCELLED'} if cancelled else {'FINISHED'}


def _draw_world(op):
    try:
        if bpy.context.area == op.area and not op.theater.dark:
            op.theater.screen.draw_world()
    except Exception:  # pylint: disable=broad-except
        op.drawing_failed = traceback.format_exc()


def _draw_flat(op):
    """What is flat on the game's screen, and black around it as around a 4:3 picture on a television."""
    try:
        if bpy.context.area != op.area:
            return
        region = bpy.context.region
        black = (0.0, 0.0, 0.0, 1.0)
        x, y, w, h = view.game_screen(op.area, region)
        if op.theater.dark:
            view.box(x, y, w, h, black)
        else:
            op.theater.screen.draw_flat(x, y, w, h)
        for part in ((0, 0, x, region.height), (x + w, 0, region.width - x - w, region.height),
                     (0, 0, region.width, y), (0, y + h, region.width, region.height - y - h)):
            if part[2] > 0.5 and part[3] > 0.5:
                view.box(*part, black)
        ui = bpy.context.preferences.system.ui_scale
        text = "%s  step %d / %d%s     Space: pause   Esc: stop" % (
            op.theater.name, max(0, op.theater.step_now), op.theater.length, "   PAUSED" if op.paused else "")
        blf.size(0, int(11 * ui))
        blf.color(0, 1.0, 1.0, 1.0, 0.7)
        blf.position(0, 12 * ui, 10 * ui, 0)
        blf.draw(0, text)
    except Exception:  # pylint: disable=broad-except
        op.drawing_failed = traceback.format_exc()


class SAS_OT_cutscene_take(_NeedsGame, bpy.types.Operator):
    """Have the game play the cutscene and keep all it shows as keyframes: actors, camera, effects, text and sound, ready to render. What you made stays as it is"""

    bl_idname = "sas.cutscene_take"
    bl_label = "Bake A Take"
    bl_options = {'REGISTER', 'UNDO'}

    def _start(self, context):
        _object_mode(context)
        self.cs = preview.active_cutscene(context.scene)
        if self.cs.take is not None:
            take.show(context.scene, self.cs, False)
        self.bake = take.Bake(context, disc_ops.get_library(context), self.cs)
        self.going = self.bake.run()

    def execute(self, context):
        wm = context.window_manager
        wm.progress_begin(0.0, 1.0)
        try:
            self._start(context)
            for done in self.going:
                wm.progress_update(done)
        except (DiscError, ValueError, *live.FAILURES) as exc:
            self.report({'ERROR'}, "No take: %s" % exc)
            return {'CANCELLED'}
        finally:
            wm.progress_end()
        return self._done(context)

    def invoke(self, context, _event):
        if context.window is None:
            return self.execute(context)
        try:
            self._start(context)
        except (DiscError, ValueError, *live.FAILURES) as exc:
            self.report({'ERROR'}, "No take: %s" % exc)
            return {'CANCELLED'}
        wm = context.window_manager
        wm.progress_begin(0.0, 1.0)
        self.timer = wm.event_timer_add(0.01, window=context.window)
        play_ops.ACTIVE["op"] = self
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'ESC' and event.value == 'PRESS':
            self.report({'INFO'}, "Stopped: no take was made")
            return self._stop(context, {'CANCELLED'})
        if event.type != 'TIMER':
            return {'RUNNING_MODAL'}
        until = time.perf_counter() + SLICE
        try:
            while time.perf_counter() < until:
                done = next(self.going, None)
                if done is None:
                    self._stop(context, None)
                    return self._done(context)
                context.window_manager.progress_update(done)
                self._status(context, "Baking a take of %s: %d%%   Esc: stop" % (self.cs.name, done * 100))
        except (ValueError, *live.FAILURES) as exc:
            self.report({'ERROR'}, "No take: %s" % exc)
            return self._stop(context, {'CANCELLED'})
        except Exception:
            self._stop(context, None)
            raise
        return {'RUNNING_MODAL'}

    @staticmethod
    def _status(context, text):
        context.workspace.status_text_set(text)

    def _stop(self, context, result):
        play_ops.ACTIVE["op"] = None
        self.going.close()
        self.bake.close()
        context.window_manager.event_timer_remove(self.timer)
        context.window_manager.progress_end()
        self._status(context, None)
        return result

    # for play_ops, which stops whatever runs when the add-on is turned off
    def _finish(self, context, cancelled=False):
        return self._stop(context, {'CANCELLED'} if cancelled else {'FINISHED'})

    def _done(self, context):
        _tell(self, self.bake.warnings)
        context.scene.frame_set(context.scene.frame_current)
        self.report({'INFO'}, "Took %d steps of %s: render it, or turn Show Take off to go on editing" % (
            len(self.bake.cameras), self.cs.name))
        return {'FINISHED'}


class SAS_OT_cutscene_take_remove(bpy.types.Operator):
    """Delete the cutscene's take. The cutscene stays"""

    bl_idname = "sas.cutscene_take_remove"
    bl_label = "Delete Take"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        cs = preview.active_cutscene(context.scene)
        return cs is not None and cs.take is not None

    def execute(self, context):
        take.remove(context.scene, preview.active_cutscene(context.scene))
        return {'FINISHED'}


class SAS_OT_cutscene_time_waits(_NeedsGame, bpy.types.Operator):
    """Have the game run the cutscene once, unseen, and give each Custom C command the steps it really takes: a script waits for runs, motions and moves that SAS can't time by reading it"""

    bl_idname = "sas.cutscene_time_waits"
    bl_label = "Time Custom C In The Game"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        _object_mode(context)
        cs = preview.active_cutscene(context.scene)
        wm = context.window_manager
        wm.progress_begin(0.0, 1.0)
        theater = None
        try:
            theater = live.Theater(context, disc_ops.get_library(context), cs)
            for done in live.measure(theater, context):
                wm.progress_update(done)
            took, over = dict(theater.took), not theater.going
        except (DiscError, ValueError, *live.FAILURES) as exc:
            self.report({'ERROR'}, "Can't time it: %s" % exc)
            return {'CANCELLED'}
        finally:
            wm.progress_end()
            if theater is not None:
                theater.finish(context)
        if not over:
            self.report({'WARNING'}, "The game was still waiting long after the end: a command waits for what never comes")
        changed = live.set_times(cs, took)
        if changed:
            preview.build_preview(context, cs)
        self.report({'INFO'}, "%d of %d Custom C commands take another time than they had: the cutscene is %d steps long" % (
            changed, len(took), cs.length))
        return {'FINISHED'}


classes = (SAS_OT_cutscene_play_game, SAS_OT_cutscene_take, SAS_OT_cutscene_take_remove, SAS_OT_cutscene_time_waits)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
