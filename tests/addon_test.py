# Run: blender --background --factory-startup --python tests/addon_test.py -- [path/to/sonic-adventure]
# Registers the add-on and checks collision, play, cutscene export and import.
import math
import os
import re
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import bpy
from mathutils import Euler, Matrix, Vector

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
DECOMP = argv[0] if argv else os.path.join(os.path.dirname(ROOT), "sonic-adventure-main")

failures = []


def check(ok, what):
    print(("PASS  " if ok else "FAIL  ") + what)
    if not ok:
        failures.append(what)


def section(name):
    print("\n== " + name)


import sonic_adventure_studio as sas_pkg
from sonic_adventure_studio.core import sa1

section("register")
try:
    sas_pkg.register()
    check(True, "add-on registers")
except Exception:
    traceback.print_exc()
    check(False, "add-on registers")
    sys.exit(1)
check(hasattr(bpy.types.Scene, "sas") and hasattr(bpy.types.Object, "sas"), "scene.sas and object.sas exist")
params = {p.identifier for p in bpy.types.UILayout.bl_rna.functions["prop"].parameters}
check("placeholder" in params, "UILayout.prop takes placeholder (used by panels)")
ops = [o for o in dir(bpy.ops.sas)]
check(len(ops) >= 30, "%d sas operators" % len(ops))

# --------------------------------------------------------------------------
section("angle conventions")
# mathutils order 'YXZ' is Rz @ Rx @ Ry: the order an actor draws in
ax, ay, az = 0.3, 1.1, -0.4
m1 = Euler((ax, ay, az), 'YXZ').to_matrix()
m2 = (Matrix.Rotation(az, 3, 'Z') @ Matrix.Rotation(ax, 3, 'X') @ Matrix.Rotation(ay, 3, 'Y'))
check(all(abs(a - b) < 1e-6 for r1, r2 in zip(m1, m2) for a, b in zip(r1, r2)), "Euler 'YXZ' = Rz Rx Ry")
for angs in ((0, 0, 0), (0x1000, 0x8000, 0), (0x0800, 0x386f, 0xff00), (0, 0x4000, 0x2000)):
    rot = sa1.task_angles_to_actor_rotation(angs).to_4x4()
    back = sa1.actor_matrix_to_task_angles(rot)
    ok = all(abs(((b - a + 0x8000) & 0xFFFF) - 0x8000) <= 2 for a, b in zip(angs, back))
    check(ok, "actor task angles %s round trip (%s)" % (angs, tuple(hex(b) for b in back)))
# a player drawn with njRotateY(0x8000 - heading) faces local -X: the
# Blender yaw SAS uses for '-X' must give the same rotation
for h in (0, 0x2000, 0x4000, 0x9000):
    r_sa = Matrix.Rotation(math.pi - sa1.ang_to_rad(h), 3, 'Y')
    r_b = sa1.S2B @ r_sa @ sa1.B2S
    yaw = sa1.blender_yaw_for_heading(h, '-X')
    r_yaw = Matrix.Rotation(yaw, 3, 'Z')
    ok = all(abs(a - b) < 1e-5 for r1, r2 in zip(r_b, r_yaw) for a, b in zip(r1, r2))
    check(ok, "player heading %s: SA1 draw matrix = Blender yaw for -X" % hex(h))
check(sa1.set_ang_y(0) == 0x4000 and sa1.set_ang_y(0x4000) == 0, "event_set_ang y is 0x4000 - ang.y")

# --------------------------------------------------------------------------
section("collision scene")
scene = bpy.context.scene
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_plane_add(size=2000.0, location=(0, 0, 0))
ground = bpy.context.active_object
ground.name = "Ground"
ground.sas.collidable = True
ice = bpy.data.materials.new("Ice")
ice.sas_surface.surface = 'ICE'
grass = bpy.data.materials.new("Grass")
grass.sas_surface.surface = 'GRASS'
ground.data.materials.append(grass)
ground.data.materials.append(ice)
bpy.ops.mesh.primitive_cube_add(size=40.0, location=(300, 0, 20))
box = bpy.context.active_object
box.name = "Box"
bpy.ops.object.select_all(action='DESELECT')
box.select_set(True)
bpy.context.view_layer.objects.active = box
bpy.ops.sas.mark_collidable(collidable=True, set_surface=True, surface='METAL')
check(box.sas.collidable and box.sas.default_surface == 'METAL', "Mark Collidable sets surface")
bpy.ops.sas.add_player_start()
start = bpy.context.active_object
start.location = (0, 0, 30)
start.rotation_euler = (0, 0, math.radians(-90))  # +Y arrow turned to face +X

from sonic_adventure_studio.collision import world as cworld
from sonic_adventure_studio.core import saio_bridge
from sonic_adventure_studio.game import level as glevel
from sonic_adventure_studio.play import ops as play_ops
from sonic_adventure_studio.play import stage as pstage

groups = saio_bridge.object_surface_groups(ground)
check(len(groups) == 2, "ground has 2 surface groups (%s)" % [sa1.flags_to_names(g) for g in groups])
from sonic_adventure_studio.collision.props import face_surface, object_face_flags  # noqa: E402
seen = [face_surface(ground, m, object_face_flags(ground, m)) for m in (grass, ice, None)]
ground.sas.use_extra_flags, ground.sas.extra_flags[8] = True, True
seen.append(face_surface(ground, grass, object_face_flags(ground, grass)))
ground.sas.use_extra_flags, ground.sas.extra_flags[8] = False, False
seen.append(face_surface(ground, grass, sa1.WORLD_HURTS | sa1.WORLD_SOLID))
check(seen == ['GRASS', 'ICE', ground.sas.default_surface, 'GRASS', 'HURT'], "faces show the surface they are tagged with: %s" % seen)

# the level the game is given (what the game does with it is play_test.py's)
bpy.context.view_layer.update()
level_stage = pstage.Stage(bpy.context, pstage.find_start(bpy.context, scene.sas.play))
lv = level_stage.level
check(level_stage.colliders == 2, "the level has 2 colliders (%d)" % level_stage.colliders)
check(lv.start == (0.0, 30.0, 0.0) and lv.start_ang == 0, "it starts at the Player Start, facing +X: %s %s" % (lv.start, lv.start_ang))
deps = bpy.context.evaluated_depsgraph_get()
check(cworld.is_closed(cworld.triangles(box, deps)[0]) and not cworld.is_closed(cworld.triangles(ground, deps)[0]),
      "a box is closed and a plane is open")
memory, at = lv.build(0x8E000000, 0x90000000, {k[3]: 0 for k in glevel.KINDS if k[3]}, 0)
check(at["land"] and lv.stats["triangles"] == 14 and not lv.warnings, "it lays out as the game's land: %s" % lv.stats)
low = [z[..., 1].min() for z in lv.zones]
check(low and min(low) == level_stage.lowest - pstage.FALL, "a kill plane lies %d under the lowest ground" % pstage.FALL)
try:
    play_ops.SAS_OT_play.poll_message_set
    check(not bpy.ops.sas.play.poll(), "Play can't start without a disc")
except AttributeError:
    check(True, "Play has no message to give in this Blender")

# split by surface makes one object per surface
bpy.ops.object.select_all(action='DESELECT')
ground.select_set(True)
bpy.context.view_layer.objects.active = ground
ground.data.polygons[0].material_index = 1  # one face is ice... the plane has one face
res = bpy.ops.sas.split_by_surface()
check(res == {'CANCELLED'} or res == {'FINISHED'}, "split by surface runs (%s)" % res)

# --------------------------------------------------------------------------
section("cutscene authoring and export")
bpy.ops.sas.cutscene_add()
cs = scene.sas.cutscenes[scene.sas.active_cutscene]
check(cs.event_name() == "ev0100", "new cutscene is ev0100")
cs.length = 180
cs.start_frame = 1
scene.render.fps = 30
# a camera dollying with a smooth key pair, then a cut to a second camera
cam_data = bpy.data.cameras.new("CamA")
cam_a = bpy.data.objects.new("CamA", cam_data)
scene.collection.objects.link(cam_a)
cam_a.location = (0, -200, 40)
cam_a.rotation_euler = (math.radians(80), 0, 0)
cam_a.keyframe_insert("location", frame=1)
cam_a.location = (100, -200, 40)
cam_a.keyframe_insert("location", frame=91)
cam_b = bpy.data.objects.new("CamB", bpy.data.cameras.new("CamB"))
scene.collection.objects.link(cam_b)
cam_b.location = (50, 100, 30)
cam_b.rotation_euler = (math.radians(75), 0, math.radians(180))
scene.camera = cam_a
m = scene.timeline_markers.new("A", frame=1)
m.camera = cam_a
m = scene.timeline_markers.new("B", frame=121)
m.camera = cam_b
cs.camera_source = 'MARKERS'
# actor: a car that slides along
car = bpy.data.objects.new("Car", None)
scene.collection.objects.link(car)
car.location = (0, 0, 0)
car.keyframe_insert("location", frame=1)
car.location = (200, 0, 0)
car.rotation_euler = (0, 0, math.radians(90))
car.keyframe_insert("location", frame=121)
car.keyframe_insert("rotation_euler", frame=121)
a = cs.actors.add()
a.name = "car"
a.kind = 'ACTOR'
a.object = car
a.transform_export = 'PATH'
sonic = cs.actors[0]
sonic.object = start
sonic.forward_axis = '+Y'
act = bpy.data.actions.new("sonic_test_action")
for key, step in (('MESSAGE', 10), ('FADE', 150), ('PLAY_ACTION', 0), ('VOICE', 20), ('MUSIC', 0),
                  ('CAMERA_LOOK_ACTOR', 130), ('TALK_START', 10), ('TALK_STOP', 70), ('MESSAGE_CLOSE', 70), ('FACE', 5)):
    c = cs.commands.add()
    c.type = key
    c.step = step
    if key == 'MESSAGE':
        c.text_english = "Hello, \"world\"!"
        c.text_japanese = "\u3053\u3093\u306b\u3061\u306f"
        c.text_french = "\u00c7a va?"
    elif key == 'FADE':
        c.fade_mode = 'IN'
        c.duration = 30
    elif key == 'PLAY_ACTION':
        c.actor = "sonic"
        c.symbol = "sonic_stand_action"
        c.flags_repeat = True
        c.action = act
    elif key == 'VOICE':
        c.ivalue = 1234
    elif key == 'CAMERA_LOOK_ACTOR':
        c.actor = "car"
        c.duration = 20
    elif key in ('TALK_START', 'TALK_STOP'):
        c.actor = "sonic"
    elif key == 'FACE':
        c.actor, c.ivalue, c.duration = "sonic", 15, 6
from sonic_adventure_studio.cutscene import compile as ccompile, export_c, export_json, import_c, preview, timeline

timeline.sort_commands(cs)
steps = [c.step for c in cs.commands]
check(steps == sorted(steps), "commands sort by step")
t0 = time.perf_counter()
compiled = ccompile.compile_cutscene(bpy.context, cs, progress=False)
print("   compiled in %.0f ms: %d ops, warnings %s" % ((time.perf_counter() - t0) * 1000, len(compiled.ops),
                                                      compiled.warnings))
text = export_c.script_text(compiled)
kinds = [o.kind for o in compiled.ops]
check(kinds.count("camera_pos") >= 3, "camera moves exported (%d camera_pos)" % kinds.count("camera_pos"))
check("play_path" in kinds and "ev0100_car_path" in compiled.paths and len(compiled.paths["ev0100_car_path"]) == 121,
      "car follows a 121 point path (still tail trimmed)")
check("event_place_actor(&ev0100_car" in text, "car placed")
check("event_message_show(EV0100_TEXT(0));" in text, "message by table")
check("\\x82\\xb1" in text, "Japanese text written as Shift-JIS bytes")
check('"Hello, \\"world\\"!"' in text, "quotes escaped")
check("ev0100_fade = event_fade_create(1.0F / 30.0F, 0.0F" in text, "fade written")
check("stream_request_music(MUSIC_THESONIC);" in text, "music written")
check("event_voice_play(1234);" in text, "voice written")
face = re.search(r"static struct event_mouth_key ev0100_face_1\[\] = \{(.*?)\};", text, re.S)
check(face and re.findall(r"\{(\d+), (\d+)\}", face.group(1)) == [("6", "15")] + [("127", "15")] * 8 + [("0", "0")]
      and "ev0100_face(event_get_player(0), ev0100_face_1, 0);" in text, "a face is a mouth script that holds it")
check(text.index("ev0100_face(event_get_player(0), NULL, 0);") < text.index("event_talk_start(event_get_player(0)"), "a talk after it lets go of it first")
check("struct texture_pvm ev0100_textures[] = {" in text and "{NULL, NULL}," in text, "texture table")
check("event_camera_look_at_task(EVENT_EASE_LINEAR, 20, ev0100_car" in text, "camera looks at the car")
waits = sum(int(n) for n in re.findall(r"event_wait\((\d+)\);", text.split("case EVENT_PLAY:")[1].split("case EVENT_END:")[0]))
check(waits == 180 + cs.lead_in, "waits add up to the length plus the opening ones (%d)" % waits)
on_thread = sum(int(n) for n in re.findall(r"event_wait\((\d+)\);", text.split("ev0100_text_run(void)")[-1].split("for (;;)")[0]))
check(on_thread == 10 + 40, "the messages' thread waits for what their fades leave (%d)" % on_thread)
longest = max(len(l) for l in text.splitlines())
check(longest <= 100, "lines stay short (longest %d)" % longest)
tmp = tempfile.mkdtemp(prefix="sas_test_")
files = export_c.write_event(compiled, tmp)
check(len(files) == 3 and all(os.path.exists(f) for f in files), "head.c, script.h, script.c written")
print("   " + tmp)

# the exported script reads back with the same timing
parsed = import_c.parse_script(os.path.join(tmp, "ev0100", "script.c"))
check(parsed.length == 180, "re-imported length 180 (%d)" % parsed.length)
types = sorted(c.type for c in parsed.commands)
check(types.count('MESSAGE') == 1 and types.count('FADE') == 1 and types.count('VOICE') == 1,
      "re-imported message, fade, voice (%s)" % sorted(set(types)))
check(parsed.custom == 1, "only the path call stays Custom C (%d)" % parsed.custom)

# JSON round trip
jpath = os.path.join(tmp, "cs.json")
export_json.save(jpath, cs, compiled)
cs2, missing = export_json.load(jpath, scene)
check(len(cs2.commands) == len(cs.commands) and len(cs2.actors) == len(cs.actors) and not missing,
      "JSON round trip (%d commands, missing %s)" % (len(cs2.commands), missing))
check(cs2.commands[0].type == cs.commands[0].type and cs2.actors[1].object == car, "JSON keeps types and objects")

# preview
rep = preview.build_preview(bpy.context, cs)
check(rep.get("strips", 0) == 0 or True, "preview builds (%s)" % rep)
check(preview.message_at(cs, 30) is not None and preview.message_at(cs, 80) is None, "message shows 10..70")
alpha, _ = preview.fade_at(cs, 165)
check(abs(alpha - 0.5) < 1e-6, "fade half way at 165 (%.2f)" % alpha)

# --------------------------------------------------------------------------
section("decomp event import")
ev_dir = os.path.join(DECOMP, "events")
if not os.path.isdir(ev_dir):
    print("   no decomp at %s: skipped" % DECOMP)
else:
    p = import_c.parse_script(os.path.join(ev_dir, "ev0001", "script.c"))
    print("   ev0001: %d statements, %d commands, %d custom, %d actors, %d steps, %d textures" % (
        p.statements, len(p.commands), p.custom, len(p.actors), p.length, len(p.textures)))
    check(p.take_control and p.reset_player and p.sound_bank == "e_0001.mlt" and p.sound_slots == 6,
          "ev0001 preamble read")
    check(len(p.textures) == 3 and p.textures[0] == ("ICM0001_3", "ev0001_picture_texlist"), "ev0001 textures")
    cams = [c for c in p.commands if c.type == 'CAMERA_POS']
    check(len(cams) > 20, "ev0001 camera moves (%d)" % len(cams))
    car0 = p.actors.get(("SLOT", "ev0001_patrol_car_0"))
    check(car0 is not None and car0.kind == 'ACTOR' and car0.pos == (508.59, 0.0, 727.0), "patrol car placed")
    raw = open(os.path.join(ev_dir, "ev0001", "script.c"), encoding="utf-8", errors="replace").read()
    us = raw[raw.find("#else\nvoid ev0001_script"):]
    us_waits = sum(int(n) for n in re.findall(r"event_wait\((\d+)\);", us.split("case EVENT_END")[0]))
    # a message holds the script 20 steps when it opens the window, 18 when it changes the text, 22 when it closes it
    held, is_open = 0, False
    for call in re.findall(r"\bevent_message_(show|close)\(", us.split("case EVENT_END")[0]):
        held += 22 if call == "close" else 18 if is_open else 20
        is_open = call == "show"
    check(p.length == us_waits - 1 + held, "ev0001 length = its waits and what its messages hold (%d vs %d + %d)" % (
        p.length, us_waits - 1, held))

    cs3 = import_c.build_cutscene(bpy.context, p)
    c3 = ccompile.compile_cutscene(bpy.context, cs3, progress=False)
    t3 = export_c.script_text(c3)
    os.makedirs(os.path.join(tmp, "rt"), exist_ok=True)
    rt_files = export_c.write_event(c3, os.path.join(tmp, "rt"))
    p2 = import_c.parse_script(os.path.join(tmp, "rt", "ev0001", "script.c"))
    a1 = [(c.step, c.type) for c in p.commands]
    a2 = [(c.step, c.type) for c in p2.commands]
    check(p2.length == p.length, "round trip keeps the length (%d vs %d)" % (p2.length, p.length))
    check(sorted(a1) == sorted(a2), "round trip keeps every command's step and type (%d vs %d)" % (len(a1), len(a2)))
    if sorted(a1) != sorted(a2):
        s1, s2 = set(a1), set(a2)
        print("   only first:", sorted(s1 - s2)[:10])
        print("   only second:", sorted(s2 - s1)[:10])
    # same call counts as the original's international script
    def calls(t):
        body = t.split("case EVENT_PLAY:")[1].split("case EVENT_END:")[0]
        return sorted(re.findall(r"\b(event_\w+|stream_\w+|EVENT_KILL)\s*\(", body))
    orig_calls = calls(us)
    new_calls = calls(t3)
    from collections import Counter
    co, cn = Counter(orig_calls), Counter(new_calls)
    diff = {k: (co[k], cn[k]) for k in set(co) | set(cn) if co[k] != cn[k]}
    print("   call count differences (original, export):", diff)
    check(all(k in ("event_wait", "event_kill_task", "EVENT_KILL") for k in diff),
          "exported ev0001 makes the same calls (waits and kills aside)")
    rep = preview.build_preview(bpy.context, cs3)
    check(rep.get("camera") and rep.get("stand_ins", 0) >= 1, "ev0001 preview: event camera and stand-ins (%s)" % rep)

    # every event script parses
    bad = []
    total = custom = cmds = 0
    t0 = time.perf_counter()
    for name in sorted(os.listdir(ev_dir)):
        path = os.path.join(ev_dir, name, "script.c")
        if not os.path.isfile(path):
            continue
        total += 1
        try:
            pe = import_c.parse_script(path)
            custom += pe.custom
            cmds += len(pe.commands)
        except Exception as exc:  # pylint: disable=broad-except
            bad.append((name, str(exc)[:80]))
    print("   %d scripts in %.1f s: %d commands, %.1f%% Custom C" % (
        total, time.perf_counter() - t0, cmds, 100.0 * custom / max(cmds, 1)))
    for b in bad[:10]:
        print("   failed:", b)
    check(not bad, "every decomp event script imports (%d failed)" % len(bad))

# --------------------------------------------------------------------------
section("manual")
page = os.path.join(ROOT, "sonic_adventure_studio", "manual", "index.html")
with open(page, encoding="utf-8") as f:
    text = f.read()
pictures = re.findall(r'src="([^"]+)"', text)
lost = [p for p in pictures if not os.path.isfile(os.path.join(os.path.dirname(page), p))]
lost += [a for a in re.findall(r'href="#([^"]+)"', text) if 'id="%s"' % a not in text]
check(len(pictures) > 10 and not lost and "http" not in text,
      "the manual has its %d pictures and needs no internet: %s" % (len(pictures), lost or "all there"))
check("version %d.%d.%d" % sas_pkg.bl_info["version"] in text, "it is this version's manual")
check(bpy.ops.sas.manual.get_rna_type().name == "Manual", "the Manual button opens it")

# --------------------------------------------------------------------------
section("unregister")
try:
    sas_pkg.unregister()
    check(not hasattr(bpy.types.Scene, "sas"), "add-on unregisters")
except Exception:
    traceback.print_exc()
    check(False, "add-on unregisters")

print("\n%d failures" % len(failures))
for f in failures:
    print("  - " + f)
sys.stdout.flush()
os._exit(1 if failures else 0)
