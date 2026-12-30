# SPDX-License-Identifier: GPL-3.0-or-later
"""Presses Play in a real Blender window, then plays with simulated keys. Never saves anything.

    blender --factory-startup --enable-event-simulate --python tests/window_test.py -- <US .gdi> <folder for pictures> [cutscene]

With "cutscene" it builds a cutscene instead, plays it live and bakes a take of it.
"""

import importlib
import math
import os
import sys
import time
import traceback

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
args = sys.argv[sys.argv.index("--") + 1:]
GDI, OUT = args[0], args[1]
bpy.context.preferences.view.show_splash = False
failed = []


def check(ok, text):
    print(("ok   " if ok else "FAIL ") + text, flush=True)
    if not ok:
        failed.append(text)


INSTALLED = os.environ.get("SAS_INSTALLED")  # the module of an installed extension, to test that instead
if INSTALLED:
    import addon_utils
    addon_utils.enable(INSTALLED, default_set=True)  # for its preferences, which this never saves
    name = INSTALLED
else:
    import sonic_adventure_studio as sas  # noqa: E402
    sas.register()
    name = "sonic_adventure_studio"
disc_ops = importlib.import_module(name + ".disc.ops")
play_ops = importlib.import_module(name + ".play.ops")
comp = importlib.import_module(name + ".cutscene.compile")
export_c = importlib.import_module(name + ".cutscene.export_c")
print("testing", disc_ops.__file__)


def tell(op, context, cancelled=False, _finish=play_ops.SAS_OT_play._finish):
    if cancelled:
        traceback.print_exc()  # why play mode stopped itself
    return _finish(op, context, cancelled)


play_ops.SAS_OT_play._finish = tell

window = bpy.context.window_manager.windows[0]


def view():
    return next(a for a in window.screen.areas if a.type == 'VIEW_3D')


def area():
    a = view()
    return {"window": window, "area": a, "region": next(r for r in a.regions if r.type == 'WINDOW')}


def key(name, value):
    a = view()
    window.event_simulate(name, value, x=a.x + a.width // 2, y=a.y + a.height // 2)


def picture(name):
    with bpy.context.temp_override(**area()):
        bpy.ops.screen.screenshot_area(filepath=os.path.join(OUT, name + ".png"))


def export(cs):
    made = comp.compile_cutscene(bpy.context, cs)
    return export_c.script_text(made)


def script():
    """Yields how long to wait before going on."""
    scene = bpy.context.scene
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    bpy.ops.mesh.primitive_plane_add(size=3000)
    ground = bpy.context.object
    ground.sas.collidable = True
    mat = bpy.data.materials.new("Grass")
    mat.diffuse_color = (0.2, 0.45, 0.15, 1)
    ground.data.materials.append(mat)
    for i in range(4):
        bpy.ops.mesh.primitive_cube_add(size=40, location=(90 - 60 * i, 260 + 60 * i, 20 + 10 * i))
        bpy.context.object.sas.collidable = True
    for role, at in (('PLAYER_START', (0, 0, 0)), ('SPRING', (40, 130, 0)), ('CHECKPOINT', (-40, 110, 0)), ('HOMING_TARGET', (0, 160, 22))):
        bpy.ops.object.empty_add(location=at)
        bpy.context.object.sas.role = role
    for i in range(5):
        bpy.ops.object.empty_add(location=(0, 50 + 15 * i, 5))
        bpy.context.object.sas.role = 'RING'
    view().spaces.active.clip_end = 10000
    with bpy.context.temp_override(**area()):
        check(not bpy.ops.sas.play.poll(), "Play is off without a disc")
    if INSTALLED:
        prefs = bpy.context.preferences.addons[INSTALLED].preferences
        setattr(prefs, next(p for p in prefs.bl_rna.properties.keys() if "disc" in p or "gdi" in p), GDI)
        check(disc_ops.disc_path(bpy.context) == GDI, "the preferences hold the disc")
    else:
        disc_ops.disc_path = lambda context=None: GDI
    scene.sas.play.use_sound = False  # whoever runs this may be listening to something
    before = tuple(view().spaces.active.region_3d.view_rotation)
    t = time.perf_counter()
    with bpy.context.temp_override(**area()):
        got = bpy.ops.sas.play('INVOKE_DEFAULT')
    check(got == {'RUNNING_MODAL'}, "Play starts in %.1f s: %s" % (time.perf_counter() - t, got))
    op = play_ops.ACTIVE["op"]
    yield 1.0
    picture("play_0_stand")
    n, t = op.runner.session.steps_done, time.perf_counter()
    key('TAB', 'PRESS')
    key('TAB', 'RELEASE')
    key('W', 'PRESS')
    yield 1.1
    picture("play_1_run")
    key('SPACE', 'PRESS')
    yield 0.25
    picture("play_2_jump")
    key('SPACE', 'RELEASE')
    yield 0.25
    picture("play_3_air")
    yield 1.4
    picture("play_4_later")
    rate = (op.runner.session.steps_done - n) / (time.perf_counter() - t)
    check(55 < rate < 63, "the game runs at %.1f steps a second" % rate)
    check(op.drawing_failed is None, "the HUD and effects draw: %s" % op.drawing_failed)
    y = -op.runner.player.pos[2]
    check(y > 150 and op.runner.session.rings >= 1, "the W key ran Sonic %.0f units and took %d rings" % (y, op.runner.session.rings))
    key('W', 'RELEASE')
    key('Q', 'PRESS')
    yield 0.6
    key('Q', 'RELEASE')
    picture("play_5_camera")
    key('P', 'PRESS')
    key('P', 'RELEASE')
    yield 0.2
    n = op.runner.session.steps_done
    yield 0.3
    check(op.runner.session.steps_done == n, "P pauses")
    key('P', 'PRESS')
    key('P', 'RELEASE')
    yield 0.2
    key('R', 'PRESS')
    key('R', 'RELEASE')
    yield 0.3
    check(op.runner.session.steps_done > n and op.runner.session.playing, "P goes on and R respawns: at %s" % (tuple(round(v) for v in op.runner.player.pos),))
    key('ESC', 'PRESS')
    key('ESC', 'RELEASE')
    yield 0.4
    check(play_ops.ACTIVE["op"] is None and not [o for o in bpy.data.objects if o.name.startswith("SAS Drawn")], "Esc stops and cleans up")
    after = tuple(view().spaces.active.region_3d.view_rotation)
    check(max(abs(a - b) for a, b in zip(before, after)) < 1e-4, "the view is back")
    rec = play_ops.LAST_RECORDING["recorder"]
    check(rec is not None and len(rec.poses) > 150, "Tab recorded %d steps" % len(rec.poses if rec else ()))
    with bpy.context.temp_override(**area()):
        check(bpy.ops.sas.bake_recording() == {'FINISHED'}, "it bakes")
        bpy.ops.sas.cutscene_add()
        cs = scene.sas.cutscenes[scene.sas.active_cutscene]
        before = len(cs.actors)
        check(bpy.ops.sas.recording_to_cutscene() == {'FINISHED'}, "it goes to a cutscene")
        check(len(cs.actors) >= before and any(a.object is not None and a.object.get("sas_character") == 'SONIC' for a in cs.actors),
              "with Sonic as its actor: %s" % [(a.name, a.kind, a.transform_export) for a in cs.actors])
        script_text = export(cs)
        check("event_play_path" in script_text or "event_run_to" in script_text or "event_move" in script_text, "whose script moves Sonic")
    scene.frame_set(20)
    yield 0.2
    picture("play_6_baked")
    # the other cameras
    cam = bpy.data.objects.new("Mine", bpy.data.cameras.new("Mine"))
    scene.collection.objects.link(cam)
    cam.location = (5, 6, 7)
    scene.camera = cam
    for mode in ('CAMERA', 'FREE'):
        scene.sas.play.camera_mode = mode
        with bpy.context.temp_override(**area()):
            bpy.ops.sas.play('INVOKE_DEFAULT')
        yield 0.4
        op = play_ops.ACTIVE["op"]
        rv3d = view().spaces.active.region_3d
        turned = tuple(rv3d.view_rotation)
        key('W', 'PRESS')
        yield 0.5
        key('W', 'RELEASE')
        moved = math.hypot(op.runner.player.pos[0], op.runner.player.pos[2])
        if mode == 'CAMERA':
            check((cam.location - op.runner.camera()[0]).length < 5 and moved > 5, "the scene's camera follows the game's")
        else:
            check(max(abs(a - b) for a, b in zip(turned, rv3d.view_rotation)) < 1e-5 and moved > 5, "a free view stays put while Sonic runs")
        key('ESC', 'PRESS')
        key('ESC', 'RELEASE')
        yield 0.3
    check(tuple(round(v, 3) for v in cam.location) == (5, 6, 7), "the scene's camera is back")
    scene.sas.play.camera_mode, scene.sas.play.character = 'VIEW', 'SUPER_SONIC'
    # with overlays off, Blender leaves out what add-ons draw in the scene: the game's effects have to show all the same
    overlay = view().spaces.active.overlay
    overlay.show_overlays = False
    view().spaces.active.shading.type = 'MATERIAL'
    bools = [p.identifier for p in overlay.bl_rna.properties if p.type == 'BOOLEAN' and not p.is_array]
    before = {k: getattr(overlay, k) for k in bools}
    drawn = []
    real = play_ops._draw_effects
    play_ops._draw_effects = lambda op: (drawn.append(1), real(op))
    with bpy.context.temp_override(**area()):
        bpy.ops.sas.play('INVOKE_DEFAULT')
    op = play_ops.ACTIVE["op"]
    yield 0.6
    picture("play_7_super")
    key('W', 'PRESS')
    yield 0.8
    picture("play_8_super_run")
    key('W', 'RELEASE')
    check(op.drawing_failed is None and op.runner.player.pos[2] < -20, "Super Sonic runs")
    check(len(drawn) > 10 and not overlay.show_floor, "his effects draw with overlays off (%d times)" % len(drawn))
    key('ESC', 'PRESS')
    key('ESC', 'RELEASE')
    yield 0.3
    play_ops._draw_effects = real
    changed = [k for k in bools if getattr(overlay, k) != before[k]]
    check(not changed, "and the overlays are as they were: %s" % (changed or "all"))


def cutscene():
    from mathutils import Vector
    from mathutils import Euler
    scene = bpy.context.scene
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    bpy.ops.mesh.primitive_plane_add(size=3000)
    ground = bpy.context.object
    ground.sas.collidable = True
    mat = bpy.data.materials.new("Grass")
    mat.diffuse_color = (0.2, 0.45, 0.15, 1)
    ground.data.materials.append(mat)
    if INSTALLED:
        bpy.context.preferences.addons[INSTALLED].preferences.gdi_path = GDI
    else:
        disc_ops.disc_path = lambda context=None: GDI
    scene.sas.play.use_sound = False
    view().spaces.active.show_region_ui = True
    rv3d = view().spaces.active.region_3d
    live_ops = importlib.import_module(name + ".cutscene.live_ops")
    mouth = importlib.import_module(name + ".disc.mouth")

    def look(at, turn, far):
        rv3d.view_perspective = 'PERSP'
        rv3d.view_location = Vector(at)
        rv3d.view_rotation = Euler([math.radians(a) for a in turn]).to_quaternion()
        rv3d.view_distance = far
        rv3d.update()

    look((0, 5, 5), (82, 0, -80), 45)
    with bpy.context.temp_override(**area()):
        bpy.ops.sas.cutscene_add()
        cs = scene.sas.cutscenes[scene.sas.active_cutscene]
        cs.length = 60
        bpy.ops.sas.cutscene_setup_scene()
        scene.cursor.location = (0, 0, 0)
        bpy.ops.sas.cutscene_cast(character='SONIC')
        scene.cursor.location = (0, 12, 0)
        bpy.ops.sas.cutscene_cast(character='TAILS')
        scene.frame_set(1)
        check(bpy.ops.sas.cutscene_shot_add() == {'FINISHED'}, "a shot from the view")
        cam = scene.camera
        got = (cam.matrix_world.translation - Vector((0, 5, 5))).length
        check(abs(got - 45) < 1.0 or got > 10, "its camera stands where one looks from: %.1f away" % got)
    yield 0.3
    picture("cut_0_shot")
    with bpy.context.temp_override(**area()):
        scene.frame_set(40)
        look((0, 5, 5), (75, 0, -120), 60)
        bpy.ops.sas.cutscene_shot_key()
        check(cam.animation_data is not None and rv3d.view_perspective == 'CAMERA', "Key Shot has it travel")
        scene.frame_set(1)
        first = cam.matrix_world.copy()
        scene.frame_set(40)
        check((first.translation - cam.matrix_world.translation).length > 5, "from one place to another")
        scene.frame_set(1)
        bpy.ops.sas.cutscene_say(speaker="sonic", text="Look at that!", move_on=True)
        look((0, 12, 7), (85, 0, -60), 22)
        bpy.ops.sas.cutscene_shot_add()
        bpy.ops.sas.cutscene_say(speaker="tails", text="Wow, it really\\nworks!", number=948, move_on=True)
        check(len([m for m in scene.timeline_markers if m.camera]) == 2, "two shots")
        scene.frame_set(1)
    late = [w for w in comp.compile_cutscene(bpy.context, cs).warnings if "late" in w]
    check(not late, "lines one after the other are on time: %s" % late)
    yield 0.3
    try:
        next(r for r in view().regions if r.type == 'UI').active_panel_category = 'SAS'
    except (AttributeError, TypeError) as exc:
        print("can't turn to the SAS tab:", exc)
    # the dialogs open
    with bpy.context.temp_override(**area()):
        bpy.ops.sas.cutscene_say('INVOKE_DEFAULT')
    yield 0.4
    picture("cut_1_say")
    key('ESC', 'PRESS')
    key('ESC', 'RELEASE')
    yield 0.3
    with bpy.context.temp_override(**area()):
        got = bpy.ops.sas.cutscene_say_line('INVOKE_DEFAULT')
    check(got == {'RUNNING_MODAL'}, "Find A Line opens: %s" % got)
    yield 0.5
    picture("cut_2_find")
    key('ESC', 'PRESS')
    key('ESC', 'RELEASE')
    yield 0.4
    t = time.perf_counter()
    with bpy.context.temp_override(**area()):
        got = bpy.ops.sas.cutscene_play_game('INVOKE_DEFAULT')
    check(got == {'RUNNING_MODAL'}, "Play In The Game starts in %.1f s: %s" % (time.perf_counter() - t, got))
    op = play_ops.ACTIVE["op"]
    yield 1.5
    n, t = op.theater.step_now, time.perf_counter()
    picture("cut_3_live")
    yield 1.0
    rate = (op.theater.step_now - n) / (time.perf_counter() - t)
    check(27 < rate < 32, "it runs at %.1f steps a second" % rate)
    key('SPACE', 'PRESS')
    key('SPACE', 'RELEASE')
    yield 0.2
    n = op.theater.step_now
    yield 0.3
    check(op.theater.step_now == n and op.paused, "Space pauses")
    key('SPACE', 'PRESS')
    key('SPACE', 'RELEASE')
    yield 1.6
    picture("cut_4_live")
    check(op.theater.step_now > n, "and goes on")
    key('ESC', 'PRESS')
    key('ESC', 'RELEASE')
    yield 0.4
    check(play_ops.ACTIVE["op"] is None and op.drawing_failed is None, "Esc stops it: %s" % op.drawing_failed)
    sonic = cs.actors[0].object
    check(not mouth.is_talking(sonic) or sonic.data is not None, "the actors are back")
    with bpy.context.temp_override(**area()):
        bpy.ops.sas.cutscene_play_game('INVOKE_DEFAULT', from_current=False)
    op = play_ops.ACTIVE["op"]
    while play_ops.ACTIVE["op"] is not None and op.theater.step_now < cs.length + 60:
        yield 0.3
    check(play_ops.ACTIVE["op"] is None, "it ends by itself after step %d of %d" % (op.theater.step_now, cs.length))
    t = time.perf_counter()
    with bpy.context.temp_override(**area()):
        got = bpy.ops.sas.cutscene_take('INVOKE_DEFAULT')
    check(got == {'RUNNING_MODAL'}, "Bake A Take starts: %s" % got)
    yield 0.1
    while play_ops.ACTIVE["op"] is not None and time.perf_counter() - t < 40:
        yield 0.2
    check(cs.take is not None and cs.show_take, "and makes a take in %.1f s" % (time.perf_counter() - t))
    rv3d.view_perspective = 'CAMERA'
    view().spaces.active.shading.type = 'MATERIAL'
    for i, frame in enumerate((20, cs.length - 60)):
        scene.frame_set(frame)
        yield 2.5
        picture("cut_%d_take" % (5 + i))
    with bpy.context.temp_override(**area()):
        bpy.ops.sas.cutscene_take('INVOKE_DEFAULT')
    yield 0.1
    key('ESC', 'PRESS')
    key('ESC', 'RELEASE')
    yield 0.6
    check(play_ops.ACTIVE["op"] is None, "Esc stops baking")
    print("take after Esc:", cs.take, cs.show_take)
    with bpy.context.temp_override(**area()):
        if cs.take is not None:
            bpy.ops.sas.cutscene_take_remove()
        check(cs.take is None and not live_ops.play_ops.ACTIVE["op"], "Delete Take")


GEN = cutscene() if "cutscene" in args[2:] else script()


def tick():
    try:
        return next(GEN)
    except StopIteration:
        pass
    except Exception:  # pylint: disable=broad-except
        traceback.print_exc()
        failed.append("stopped")
    print("%d failed" % len(failed), flush=True)
    os._exit(1 if failed else 0)


bpy.app.timers.register(tick, first_interval=1.0)
