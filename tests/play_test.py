# SPDX-License-Identifier: GPL-3.0-or-later
"""Play mode in Blender, without a window: the scene becomes a level, the game plays it, the model follows.

    blender --factory-startup -b --python tests/play_test.py -- <US .gdi> [character or part ...]

The parts don't depend on each other and can run side by side: SONIC TAILS KNUCKLES AMY E102 BIG objects rings
movers walls heavy dense loop record.
"""

import math
import os
import sys
import time
import traceback

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
args = sys.argv[sys.argv.index("--") + 1:]
GDI, WHO = args[0], args[1:]
failed = []


def check(ok, text):
    print(("ok   " if ok else "FAIL ") + text)
    if not ok:
        failed.append(text)


def plane(name, size, at=(0, 0, 0), turn=(0, 0, 0)):
    mesh = bpy.data.meshes.new(name)
    s = size / 2
    mesh.from_pydata([(-s, -s, 0), (s, -s, 0), (s, s, 0), (-s, s, 0)], [], [(0, 1, 2, 3)])
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location, obj.rotation_euler = at, turn
    obj.sas.collidable = True
    return obj


def marker(role, at, turn=(0, 0, 0), size=5.0):
    obj = bpy.data.objects.new(role.title(), None)
    bpy.context.scene.collection.objects.link(obj)
    obj.location, obj.rotation_euler, obj.empty_display_size = at, turn, size
    obj.sas.role = role
    return obj


def clear():
    """Empty the scene, but for a character loaded before."""
    for o in list(bpy.data.objects):
        if not (o.get("sas_character") or o.parent is not None and o.parent.get("sas_character")):
            bpy.data.objects.remove(o)


def begin(library, who, **kw):
    from sonic_adventure_studio.play.runner import Runner
    from sonic_adventure_studio.play.stage import find_start
    bpy.context.view_layer.update()
    r = Runner(bpy.context, library, who, find_start(bpy.context, bpy.context.scene.sas.play), **kw)
    r.show()
    bpy.context.view_layer.update()
    return r


def at(r):
    """The player in Blender's axes."""
    from sonic_adventure_studio.play.stage import TO_SA
    return TO_SA.transposed() @ Vector(r.player.pos) * r.scale


def run(r, n, **pad):
    events = []
    for _ in range(n):
        events += r.step(bpy.context, **pad)
    r.show()
    bpy.context.view_layer.update()
    return events


def bones_agree(r):
    """How far the shown bones are from where the game drew each node, in units."""
    from sonic_adventure_studio.play import puppet
    obj = bpy.data.objects[r.model].evaluated_get(bpy.context.evaluated_depsgraph_get())
    found = r.puppet._find(r.drawn.models.tolist())
    worst = 0.0 if found else 1e9
    for i, t in enumerate(r.puppet.trees):
        if i not in found:
            continue
        seen = np.nonzero(found[i] >= 0)[0]
        want = puppet.to_blender(r.drawn.matrices[found[i][seen]], r.scale)
        for n, w in zip(seen, want):
            have = np.array(obj.matrix_world @ obj.pose.bones[int(t.bones[n])].matrix)
            worst = max(worst, float(np.abs(have - w).max()))
    return worst


def character_test(library, who):
    clear()
    plane("Ground", 4000)
    start = marker('PLAYER_START', (40, 25, 0), (0, 0, math.radians(90)))
    r = begin(library, who)
    p = at(r)
    check((p - start.location).length < 1.0, "%s starts at the Player Start: %s" % (who, tuple(round(v, 1) for v in p)))
    model = bpy.data.objects[r.model]
    faces = model.matrix_world.to_3x3() @ Vector((-1, 0, 0))
    check((faces - Vector((-1, 0, 0))).length < 0.02, "%s faces the start's +Y" % who)
    run(r, 30)
    check(bones_agree(r) < 2e-3, "%s: standing bones lie where the game draws them (%.5f)" % (who, bones_agree(r)))
    look = {}
    for name, pad, n in (("run", {"y": 1.0}, 90), ("jump", {"y": 1.0, "held": 4}, 12), ("air", {"y": 1.0}, 8)):
        run(r, n, **pad)
        look[name] = bones_agree(r)
    check(max(look.values()) < 2e-3, "%s: moving bones too (%s)" % (who, ", ".join("%s %.5f" % kv for kv in look.items())))
    check((at(r) - start.location).length > 20.0, "%s ran %.0f units" % (who, (at(r) - start.location).length))
    t = time.perf_counter()
    for _ in range(60):
        r.step(bpy.context, y=1.0)
        r.show()
    bpy.context.view_layer.update()
    ms = (time.perf_counter() - t) / 60 * 1000
    check(ms < 12.0, "%s: a step takes %.1f ms of the 16.7 it has" % (who, ms))
    before = bpy.data.actions[r.saved.action] if r.saved.action else None
    r.finish(bpy.context)
    check(model.animation_data.action == before and not [o for o in bpy.data.objects if o.name.startswith("SAS Drawn")],
          "%s: the scene is put back" % who)


def objects_test(library):
    # a spring leaning over, which launches along its own axis
    clear()
    plane("Ground", 4000)
    marker('PLAYER_START', (0, 0, 0))
    marker('SPRING', (0, 80, 0), (math.radians(-40), 0, 0))
    r = begin(library, 'SONIC')
    top, far = 0.0, 0.0
    for _ in range(200):
        run(r, 1, y=1.0)
        top, far = max(top, at(r).z), max(far, at(r).y)
        if top > 5.0 and at(r).z < 0.5:
            break
    check(top > 50.0 and far > 200.0, "a leaning spring launches Sonic along its axis: %.0f up, %.0f along" % (top, far))
    names = {o.data.name for o in bpy.data.objects if o.name.startswith("SAS Drawn")}
    check(len(names) >= 2 and bpy.data.objects["Spring"].hide_get(), "the game draws its own spring in the marker's place")
    r.finish(bpy.context)
    check(not bpy.data.objects["Spring"].hide_get(), "the marker is back afterwards")

    # a dash panel sends along its +Y
    for turn in (0, 90, 200):
        clear()
        plane("Ground", 4000)
        marker('PLAYER_START', (0, 0, 0))
        marker('DASH_PANEL', (0, 60, 0), (0, 0, math.radians(turn)))
        r = begin(library, 'SONIC')
        for _ in range(150):
            run(r, 1, y=1.0)
            if np.linalg.norm(r.player.speed) > 6.0:
                break
        a = at(r)
        run(r, 5)
        way = (at(r) - a).normalized()
        want = Vector((-math.sin(math.radians(turn)), math.cos(math.radians(turn)), 0))
        check((way - want).length < 0.1, "a dash panel at %d degrees sends Sonic along its +Y at %.1f a step" % (turn, np.linalg.norm(r.player.speed)))
        r.finish(bpy.context)

    # the homing attack finds the game's item box, whose 5 rings he gets
    clear()
    plane("Ground", 4000)
    marker('PLAYER_START', (0, 0, 0))
    marker('HOMING_TARGET', (6, 75, 15))
    r = begin(library, 'SONIC')
    run(r, 45, y=1.0)
    run(r, 12, y=1.0, held=4)
    run(r, 3, y=1.0)
    nearest = 1e9
    for i in range(40):
        run(r, 1, y=1.0, held=4 * (i < 5))
        nearest = min(nearest, abs(at(r).x - 6))
    check(r.session.rings == 5 and nearest < 6.0, "the homing attack turns to the item box and wins its %d rings" % r.session.rings)
    r.finish(bpy.context)
    # the triggers turn the game's camera
    r = begin(library, 'SONIC')
    from sonic_adventure_studio.play.runner import facing
    a = facing(r.camera()[1])
    run(r, 20, left=255)
    b = facing(r.camera()[1])
    run(r, 40, right=255)
    c = facing(r.camera()[1])
    check(abs(b - a) > 0.5 and (c - b) * (b - a) < 0, "the triggers turn the camera both ways: %.0f, then %.0f degrees" % (math.degrees(b - a), math.degrees(c - b)))
    r.finish(bpy.context)


def rings_test(library):
    scene = bpy.context.scene
    # rings, a checkpoint, a trigger and a death zone, in SA units 0.1 of Blender's
    scene.sas.unit_scale = 0.1
    clear()
    plane("Ground", 400)
    marker('PLAYER_START', (0, 0, 0))
    for i in range(4):
        marker('RING', (0, 4 + i, 0.5))
    marker('CHECKPOINT', (0, 12, 0))
    trigger = marker('TRIGGER', (0, 16, 0), size=1.0)
    trigger.sas.trigger_message = "Hello"
    zone = plane("Pit", 40, (0, 50, 1))
    zone.sas.role = 'DEATH_ZONE'
    r = begin(library, 'SONIC')
    events, rings, back = [], 0, None
    for _ in range(700):
        # let go once the zone has the player
        events += run(r, 1, y=1.0 if at(r).y < 32.0 else 0.0)
        rings = max(rings, r.session.rings)
        if ('RESTART', "") in events:
            back = at(r)
            break
    check(rings == 4, "Sonic collects the 4 rings (%d)" % rings)
    check(events.count(('TRIGGER', trigger.name)) == 1, "the trigger fires once")
    check(back is not None and abs(back.y - 12) < 1.5, "the death zone sends him to the checkpoint: %s" % (back and tuple(round(v, 1) for v in back),))
    r.finish(bpy.context)
    scene.sas.unit_scale = 1.0


def movers_test(library):
    scene = bpy.context.scene
    # an animated platform carries the player, and one that changes shape lifts them
    clear()
    plane("Far", 10, (3000, 3000, -50))
    lift = plane("Lift", 80)
    lift.sas.motion = 'MOVING'
    lift.location = (0, 0, 0)
    lift.keyframe_insert("location", frame=1)
    lift.location = (100, 0, 30)
    lift.keyframe_insert("location", frame=100)
    marker('PLAYER_START', (0, 0, 0))
    scene.frame_start, scene.frame_end = 1, 250
    scene.frame_set(1)
    r = begin(library, 'SONIC')
    run(r, 200)
    gap = at(r) - lift.evaluated_get(bpy.context.evaluated_depsgraph_get()).matrix_world.translation
    check(at(r).x > 60 and gap.length < 3.0, "an animated platform carries Sonic: at %s, %.1f from its middle" % (tuple(round(v, 1) for v in at(r)), gap.length))
    r.finish(bpy.context)
    check(scene.frame_current == 1, "the timeline is back where it was")
    clear()
    plane("Far", 10, (3000, 3000, -50))
    bed = plane("Bed", 200)
    bed.sas.motion = 'DEFORMING'
    bed.shape_key_add(name="Basis")
    up = bed.shape_key_add(name="Up")
    for v in up.data:
        v.co.z += 40
    up.value = 0.0
    up.keyframe_insert("value", frame=1)
    up.value = 1.0
    up.keyframe_insert("value", frame=60)
    marker('PLAYER_START', (0, 0, 0))
    scene.frame_set(1)
    r = begin(library, 'SONIC')
    run(r, 180)
    check(abs(at(r).z - 40) < 1.5, "a surface that changes shape lifts Sonic: %.1f of 40" % at(r).z)
    r.finish(bpy.context)


def walls_test(library):
    # walls: a closed box is solid from outside, an open plane from both sides
    clear()
    plane("Ground", 12000)
    marker('PLAYER_START', (0, 0, 0))
    bpy.ops.mesh.primitive_cube_add(size=60, location=(0, 100, 30))
    bpy.context.object.sas.collidable = True
    plane("Wall", 200, (0, -100, 0), (math.radians(90), 0, 0))
    r = begin(library, 'SONIC')
    run(r, 200, y=1.0)
    ahead = at(r).y
    run(r, 300, y=-1.0)
    stands = r.session.read_player().pos[1]
    check(abs(stands) < 0.05, "he stands on a ground 12000 wide at its height: %.3f" % stands)
    check(60 < ahead < 70 and -100 < at(r).y < -92, "walls stop him on both sides: %.1f and %.1f" % (ahead, at(r).y))
    # the stick follows a view of the user's own
    from mathutils import Euler
    r.respawn()
    a = at(r)
    run(r, 40, y=1.0, view=Euler((math.radians(60), 0, math.radians(-90))).to_quaternion())
    way = (at(r) - a).normalized()
    check((way - Vector((1, 0, 0))).length < 0.1, "up on the stick runs into a free view: %s" % (tuple(round(v, 2) for v in way),))
    r.finish(bpy.context)


def record_test(library):
    from sonic_adventure_studio.play import record
    clear()
    scene = bpy.context.scene
    plane("Ground", 4000)
    marker('PLAYER_START', (0, 0, 0))
    r = begin(library, 'SONIC')
    r.recorder.start()
    run(r, 60, y=1.0)
    run(r, 20, y=1.0, held=4)
    run(r, 100, x=1.0)
    r.recorder.stop()
    rec, char = r.recorder, r.char
    model = bpy.data.objects[r.model]
    r.finish(bpy.context)
    t = time.perf_counter()
    frames = rec.bake(scene, model, scene.sas.play, 10)
    took = time.perf_counter() - t
    worst = 0.0
    for f, s in rec.frames(scene)[::7]:
        scene.frame_set(10 + f)
        have = model.evaluated_get(bpy.context.evaluated_depsgraph_get())
        worst = max(worst, (have.matrix_world.translation - rec.poses[s].matrix.translation).length)
        for i, b in enumerate(have.pose.bones):
            want = Matrix.LocRotScale(Vector(rec.poses[s].place[i]), Quaternion(rec.poses[s].turn[i]), Vector(rec.poses[s].scale[i]))
            worst = max(worst, max(abs(x) for x in np.array(b.matrix_basis - want).ravel()))
    check(frames >= 70 and worst < 1e-3, "a run bakes to %d frames in %.2f s that play back as it went (%.5f)" % (frames, took, worst))
    again = rec.bake(scene, model, scene.sas.play, 200)
    scene.frame_set(10)
    check(again == frames and (model.matrix_world.translation - rec.poses[0].matrix.translation).length < 1e-3,
          "a second bake later on the timeline keeps the first")
    names = [(record.disc_action(char, a)[1], e - f) for f, e, a, _p in rec.segments()]
    check(any("run" in n or "walk" in n for n, _c in names) and any("jump" in n or "spin" in n for n, _c in names),
          "its actions by the game's names: %s" % ", ".join("%s %d" % n for n in names))


def effects_test(library):
    """What the game draws around a character: that it is recorded, and that all of it has a material."""
    from sonic_adventure_studio.play import drawn
    clear()
    scene = bpy.context.scene
    settings = scene.sas.play
    plane("Ground", 6000)
    marker('PLAYER_START', (0, 0, 0))

    def upgrades(r):
        s = r.session
        return s.get("I", s.get("I", s["player_records"]) + 4)
    settings.has_light_shoes = False
    r = begin(library, 'SONIC')
    without = upgrades(r)
    r.finish(bpy.context)
    settings.has_light_shoes = True
    r = begin(library, 'SONIC')
    check(upgrades(r) & ~without != 0, "the Light Speed Shoes are the game's own upgrade (%x, %x without)" % (upgrades(r), without))
    r.record()
    marks, aura = {}, 0
    run(r, 30)
    for _ in range(130):  # the light speed dash's charge
        r.step(bpy.context, held=2)
        r.show()
        aura = max(aura, int((r.drawn.tinted & ~r.drawn.own).sum()))
    marks["charge"] = len(r.recorder.poses) - 1
    run(r, 60)
    run(r, 90, y=1.0)
    run(r, 14, y=1.0, held=4)
    marks["spin"] = len(r.recorder.poses) - 1
    run(r, 60, y=1.0)
    model, rec = bpy.data.objects[r.model], r.recorder
    rec.stop()
    r.finish(bpy.context)
    check(aura > 0, "his charge draws tinted copies of him (%d)" % aura)
    had = set(bpy.data.collections)
    rec.bake(scene, model, settings, 1)
    made = [c for c in bpy.data.collections if c not in had and c.get("sas_recording")]
    objects = [o for c in made for o in c.all_objects if o.type == 'MESH']
    check(len(made) == 1 and len(objects) > 0, "a recording bakes its effects: %d objects" % len(objects))
    bare = [o.name for o in objects if not o.data.materials or None in list(o.data.materials)]
    check(not bare, "each of them has materials: %s" % (bare or "none without"))
    lost = [m.name for o in objects for m in o.data.materials for n in m.node_tree.nodes
            if n.type == 'TEX_IMAGE' and (n.image is None or not n.image.size[0])]
    check(not lost, "and their textures: %s" % (lost or "none lost"))
    seen = {}
    for name, step in marks.items():
        scene.frame_set(1 + round(step * scene.render.fps / 60))
        dg = bpy.context.evaluated_depsgraph_get()
        seen[name] = sum(len(i.object.data.polygons) for i in dg.object_instances
                         if i.object.type == 'MESH' and i.object.original in objects)
    check(all(seen.values()), "they show at the moments they were drawn: %s" % seen)
    rec.bake(scene, model, settings, 1)
    made = [c for c in bpy.data.collections if c.get("sas_recording")]
    check(len(made) == 1 and all(m is not None for o in made[0].all_objects if o.type == 'MESH' for m in o.data.materials),
          "baking it again takes the place of the first")
    drawn.discard(made[0])
    clear()

    # what is put away: the game leaves Amy's hammer out until she swings it
    plane("Ground", 6000)
    marker('PLAYER_START', (0, 0, 0))
    settings.has_long_hammer = False  # the game has another in its place with it
    r = begin(library, 'AMY')
    run(r, 60)
    def away():
        return set(np.nonzero(np.abs(r.pose.scale).max(1) < 1e-6)[0].tolist())
    still, swung = away(), set()
    for _ in range(30):
        run(r, 1, held=2)
        swung |= still - away()
    names = [b.name for i, b in enumerate(bpy.data.objects[r.model].pose.bones) if i in still]
    check(still and swung == still, "Amy's hammer is out only as she swings it: %s put away before, %d shown then" % (names, len(swung)))
    r.finish(bpy.context)
    settings.has_long_hammer = True


def heavy_test(library):
    """Terrain as dense as people make it, run over in every direction."""
    clear()
    n = 260
    size = 3000.0
    grid = np.linspace(-size / 2, size / 2, n)
    x, y = np.meshgrid(grid, grid)
    z = 18.0 * np.sin(x / 130.0) * np.cos(y / 170.0) + 6.0 * np.sin(x / 41.0 + y / 57.0)
    z -= z[n // 2, n // 2]
    i = (np.arange(n - 1)[:, None] * n + np.arange(n - 1)[None, :]).ravel()
    faces = np.stack([i, i + 1, i + n + 1, i + n], axis=1)
    mesh = bpy.data.meshes.new("Terrain")
    mesh.from_pydata(np.stack([x, y, z], axis=-1).reshape(-1, 3).tolist(), [], faces.tolist())
    terrain = bpy.data.objects.new("Terrain", mesh)
    bpy.context.scene.collection.objects.link(terrain)
    terrain.sas.collidable = True
    marker('PLAYER_START', (0, 0, 2))
    t = time.perf_counter()
    r = begin(library, 'SONIC')
    took = time.perf_counter() - t
    check(took < 15.0 and not r.warnings, "%d triangles of terrain start in %.1f s %s" % (len(faces) * 2, took, r.warnings))
    off, times, far = [], [], 0.0
    for sx, sy in ((0, 1), (1, 0), (0, -1), (-1, 0)):
        r.respawn()
        for _ in range(160):
            t = time.perf_counter()
            run(r, 1, x=sx, y=sy)
            times.append(time.perf_counter() - t)
            p = at(r)
            hit, spot, _n, _f = terrain.ray_cast(p + Vector((0, 0, 40)), Vector((0, 0, -1)))
            off.append(p.z - spot.z if hit else 1e9)
        far = max(far, at(r).length)
    off = np.array(off)
    # the game lets a runner fly off a crest, but never lets one under the ground
    check(off.min() > -1.5 and np.median(np.abs(off)) < 0.8 and far > 200,
          "Sonic keeps to it: %.2f to %.2f from the ground, median %.2f, %.0f units out" % (off.min(), off.max(), np.median(np.abs(off)), far))
    # the odd one is longer when the computer is busy with something else, each time another
    check(np.percentile(times, 98) < 1.0 / 30, "of 100 steps 98 take less than %.1f ms" % (np.percentile(times, 98) * 1000))
    r.finish(bpy.context)


def dense_test(library):
    """Detailed things on a plain floor: far more triangles in one place than the game can test."""
    clear()
    plane("Floor", 4000)
    marker('PLAYER_START', (0, 0, 0))
    bpy.ops.mesh.primitive_monkey_add(size=30, location=(0, 80, 14))
    monkey = bpy.context.object
    mod = monkey.modifiers.new("Detail", 'SUBSURF')
    mod.levels = 3
    monkey.sas.collidable = True
    bpy.ops.mesh.primitive_uv_sphere_add(segments=128, ring_count=64, radius=12, location=(80, 0, 8))
    bpy.context.object.sas.collidable = True
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=6, radius=14, location=(-80, 0, 6))
    blob = bpy.context.object
    blob.sas.collidable = True
    blob.sas.motion = 'DEFORMING'
    wave = blob.modifiers.new("Wave", 'WAVE')
    wave.height, wave.width = 2.0, 8.0
    bpy.context.view_layer.update()
    t = time.perf_counter()
    r = begin(library, 'SONIC')
    took = time.perf_counter() - t
    check(took < 10.0, "three detailed shapes start in %.1f s: %s" % (took, r.stage.stats()))
    low, slowest, stopped = 0.0, 0.0, []
    for sx, sy in ((0, 1), (1, 0), (-1, 0)):
        r.respawn()
        reach = 0.0
        for i in range(150):
            t = time.perf_counter()
            run(r, 1, x=sx, y=sy, held=4 if 90 < i < 110 else 0)
            slowest = max(slowest, time.perf_counter() - t)
            p = at(r)
            low = min(low, p.z)
            if i == 85:
                reach = p.length
        stopped.append(reach)
    check(low > -1.0, "Sonic stays on the floor beside them (lowest %.2f)" % low)
    check(all(40 < s < 200 for s in stopped), "they are in the way: %s" % [round(s) for s in stopped])
    check(slowest < 1.0 / 20, "the slowest step took %.1f ms" % (slowest * 1000))
    r.finish(bpy.context)


def loop_test(library):
    """A half pipe turned on end: speed carries a runner up it, and the game's own rules decide how far."""
    clear()
    plane("Runway", 3000, (0, 0, 0))
    turns, radius, width = 48, 70.0, 60.0
    a = np.linspace(-math.pi / 2, math.pi / 2, turns)
    verts = [(sx * width, 700 + radius * math.cos(t), radius + radius * math.sin(t)) for t in a for sx in (-1, 1)]
    faces = [(2 * i, 2 * i + 1, 2 * i + 3, 2 * i + 2) for i in range(turns - 1)]
    mesh = bpy.data.meshes.new("Curve")
    mesh.from_pydata(verts, [], faces)
    curve = bpy.data.objects.new("Curve", mesh)
    bpy.context.scene.collection.objects.link(curve)
    curve.sas.collidable = True
    marker('PLAYER_START', (0, 0, 0))
    r = begin(library, 'SONIC')
    top, tilt = 0.0, 0.0
    for _ in range(420):
        run(r, 1, y=1.0)
        top = max(top, at(r).z)
        lean = abs(((r.player.ang[0] + 0x8000) & 0xFFFF) - 0x8000) * 360 / 65536
        tilt = max(tilt, lean)
    check(top > 40 and tilt > 45, "speed carries Sonic up a curved wall: %.0f units up, leaning %.0f degrees" % (top, tilt))
    r.finish(bpy.context)


PARTS = {"heavy": heavy_test, "dense": dense_test, "loop": loop_test, "objects": objects_test, "rings": rings_test, "movers": movers_test, "walls": walls_test, "record": record_test, "effects": effects_test}


def main():
    import sonic_adventure_studio
    sonic_adventure_studio.register()
    from sonic_adventure_studio.disc import library as lib
    library = lib.open_library(GDI)
    for who in WHO:
        if who in PARTS:
            PARTS[who](library)
        else:
            character_test(library, who)


try:
    main()
except Exception:  # pylint: disable=broad-except
    traceback.print_exc()
    failed.append("stopped")
print("%d failed" % len(failed))
sys.stdout.flush()
os._exit(1 if failed else 0)
