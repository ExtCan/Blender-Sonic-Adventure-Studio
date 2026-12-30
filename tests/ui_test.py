# SPDX-License-Identifier: GPL-3.0-or-later
# Draws every SAS panel, list and command editor in a real Blender window and
# reports draw errors. Needs a display (not --background):
#
#   blender --factory-startup --python tests/ui_test.py [-- screenshot.png]
#
# The window opens, steps through each state one event-loop tick at a time,
# checks every SAS panel's draw ran without an error, saves a screenshot of
# the 3D view and quits. Exit code 1 on any failure.
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bpy

from sonic_adventure_studio.ui import panels

SHOT = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else os.path.join(ROOT, "tests", "ui_test.png")

bpy.context.preferences.view.show_splash = False

DRAWN = {}      # panel or list class name -> times drawn
FAILED = []     # (state, class name, error)
STATE = ["start"]


def _record(cls, original, args):
    DRAWN[cls.__name__] = DRAWN.get(cls.__name__, 0) + 1
    try:
        return original(*args)
    except Exception as ex:
        FAILED.append((STATE[0], cls.__name__, "%s: %s" % (type(ex).__name__, ex)))
        traceback.print_exc()
        raise


def _watch(cls, method):
    """Wrap a draw method; Blender checks its argument count, so the wrapper
    takes exactly the original's arguments."""
    original = getattr(cls, method)
    code = original.__code__
    names = ", ".join(code.co_varnames[:code.co_argcount])
    space = {"_record": _record, "cls": cls, "original": original}
    exec("def wrapped(%s):\n    return _record(cls, original, (%s,))" % (names, names), space)
    setattr(cls, method, space["wrapped"])


# open every panel, put the sidebar ones in the tab the window shows, and
# record each draw
for cls in panels.classes:
    if issubclass(cls, bpy.types.Panel):
        opts = set(getattr(cls, "bl_options", set()))
        opts.discard('DEFAULT_CLOSED')
        cls.bl_options = opts
        if getattr(cls, "bl_space_type", None) == 'VIEW_3D':
            cls.bl_category = "Item"
        _watch(cls, "draw")
    elif issubclass(cls, bpy.types.UIList):
        _watch(cls, "draw_item")

import sonic_adventure_studio as sas_pkg  # noqa: E402

try:
    sas_pkg.register()
except Exception:
    traceback.print_exc()
    print("UI_TEST failures: register")
    sys.stdout.flush()
    os._exit(1)


def find(window, kind):
    for area in window.screen.areas:
        if area.type == kind:
            return area
    return None


def setup():
    scene = bpy.context.scene
    bpy.ops.mesh.primitive_plane_add(size=200)
    ground = bpy.context.active_object
    mat = bpy.data.materials.new("Ice")
    mat.sas_surface.surface = 'ICE'
    ground.data.materials.append(mat)
    ground.sas.collidable = True
    ground.sas.default_surface = 'CUSTOM'
    bpy.ops.sas.add_role_object(role='SPRING')
    bpy.ops.sas.add_role_object(role='TRIGGER')
    bpy.ops.object.camera_add(location=(0, -200, 40))
    scene.camera = bpy.context.active_object
    bpy.ops.object.empty_add(location=(10, 0, 0))
    car = bpy.context.active_object
    car.name = "car"
    bpy.ops.sas.cutscene_add()
    cs = scene.sas.cutscenes[scene.sas.active_cutscene]
    tex = cs.textures.add()
    tex.name = "EV_HELI"
    tex.texlist = "ev_heli_texlist"
    return ground, car, cs


def states(window, ground, car, cs):
    from sonic_adventure_studio.cutscene import props as cprops
    view = find(window, 'VIEW_3D')
    view.spaces.active.show_region_ui = True
    bpy.context.view_layer.objects.active = ground
    yield "sidebar"
    yield "sidebar again"

    from sonic_adventure_studio.disc import characters, library
    from sonic_adventure_studio.disc import ops as disc_ops
    real = disc_ops.disc_path
    gdi = os.environ.get("SAS_GDI", "")
    disc_ops.disc_path = lambda context=None: os.path.join(os.path.dirname(SHOT), "no such.gdi")
    disc_ops.check(disc_ops.disc_path())
    yield "disc missing"
    if gdi:
        disc_ops.disc_path = lambda context=None: gdi
        disc_ops.check(gdi)
        rig, _char = characters.load(bpy.context, library.open_library(gdi), 'SONIC')
        yield "disc chosen"
        bpy.context.view_layer.objects.active = rig
        yield "motion panel"
        from sonic_adventure_studio.cutscene import motions
        for i, m in enumerate(list(rig.sas_motion.motions)[:15]):
            motions.key(rig, m.uid, 1 + 5 * i)
        bpy.ops.sas.face_pose()
        yield "motion keys and a face"
        cs.commands.clear()
        bpy.context.scene.timeline_markers.new("Shot 1", frame=1).camera = bpy.context.scene.camera
        cs.camera_source = 'MARKERS'
        cs.take = bpy.data.collections.new("Take")
        yield "shots and a take"
        cs.take = None
        with bpy.context.temp_override(window=window, area=view):
            bpy.ops.screen.screenshot_area(filepath=SHOT.replace(".png", "_disc.png"))
    else:
        print("UI_TEST no SAS_GDI set: the panels with a disc chosen aren't tested")
    disc_ops.disc_path = real

    for source, _l, _d in cprops.CAMERA_SOURCES:
        cs.camera_source = source
        for sample in ('KEYS', 'EVERY'):
            cs.camera_sample = sample
            yield "camera %s %s" % (source, sample)

    for kind, _l, _d in cprops.ACTOR_KINDS:
        actor = cs.actors.add()
        actor.name = kind.lower()
        actor.kind = kind
        actor.object = car
        cs.active_actor = len(cs.actors) - 1
        for export, _l2, _d2 in cprops.TRANSFORM_EXPORTS:
            actor.transform_export = export
            yield "actor %s %s" % (kind, export)

    for key, *_rest in cprops.COMMANDS:
        bpy.ops.sas.cutscene_command_add(type=key)
        yield "command %s" % key

    props = find(window, 'PROPERTIES')
    bpy.context.view_layer.objects.active = ground
    ground.select_set(True)
    for ctx in ('OBJECT', 'MATERIAL'):
        for _try in range(20):  # the editor has the tab once it has drawn itself for the new object
            try:
                props.spaces.active.context = ctx
                break
            except TypeError:
                yield "properties waits"
        yield "properties %s" % ctx
    ground.sas.role = 'TRIGGER'
    props.spaces.active.context = 'OBJECT'
    yield "properties trigger"


def tag_all(window):
    for area in window.screen.areas:
        area.tag_redraw()


def finish(window):
    try:
        with bpy.context.temp_override(window=window, area=find(window, 'VIEW_3D')):
            bpy.ops.screen.screenshot_area(filepath=SHOT)
    except Exception:
        traceback.print_exc()
    expected = [c.__name__ for c in panels.classes
                if issubclass(c, (bpy.types.Panel, bpy.types.UIList))]
    never = [n for n in expected if n not in DRAWN]
    print("UI_TEST states %d, drawn %s" % (COUNT[0], sorted(DRAWN.items())))
    print("UI_TEST never drawn: %s" % (never or "none"))
    print("UI_TEST failures: %d" % len(FAILED))
    for state, name, err in FAILED[:20]:
        print("   %s in %s: %s" % (name, state, err))
    print("UI_TEST screenshot", SHOT)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1 if (FAILED or never) else 0)


COUNT = [0]
GEN = [None]


def tick():
    """One state per tick: the event loop draws it before the next one."""
    window = bpy.context.window_manager.windows[0]
    try:
        if STATE[0] == "sidebar again":
            # the plane is still plain collidable ground: its surface tint shows
            with bpy.context.temp_override(window=window, area=find(window, 'VIEW_3D')):
                bpy.ops.screen.screenshot_area(filepath=SHOT.replace(".png", "_overlay.png"))
        if GEN[0] is None:
            GEN[0] = states(window, *setup())
        STATE[0] = next(GEN[0])
        COUNT[0] += 1
        tag_all(window)
        return 0.15
    except StopIteration:
        finish(window)
    except Exception:
        traceback.print_exc()
        FAILED.append((STATE[0], "test script", traceback.format_exc(limit=1)))
        finish(window)
    return None


bpy.app.timers.register(tick, first_interval=1.0)
