# SPDX-License-Identifier: GPL-3.0-or-later
"""Builds cutscenes with the add-on's own operators and has the game play them.

    blender -b --factory-startup --python-exit-code 1 --python tests/cutscene_test.py -- <disc.gdi> [part ...]

Parts: build, faces, pick, live, take, cast, form. Without any, all of them."""

import math
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bpy
import numpy as np
from mathutils import Vector

import sonic_adventure_studio as sas

FAILED = []


def check(ok, text):
    print("ok  " if ok else "FAIL", text)
    if not ok:
        FAILED.append(text)


def new_scene():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    scene = bpy.context.scene
    scene.timeline_markers.clear()
    scene.sas.cutscenes.clear()
    scene.camera = None
    scene.cursor.location = (0, 0, 0)
    scene.frame_set(1)
    bpy.ops.sas.cutscene_add()
    cs = scene.sas.cutscenes[0]
    cs.length = 90
    bpy.ops.sas.cutscene_setup_scene()
    return scene, cs


def ground():
    bpy.ops.mesh.primitive_plane_add(size=600)
    g = bpy.context.object
    g.sas.collidable = True
    return g


def camera(scene, place, look):
    cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
    scene.collection.objects.link(cam)
    cam.location = place
    cam.rotation_euler = (Vector(look) - Vector(place)).to_track_quat('-Z', 'Y').to_euler()
    scene.camera = cam
    return cam


def of(cs, kind):
    return [c for c in cs.commands if c.type == kind]


def build(library):
    from sonic_adventure_studio.cutscene import export_c, motions, sounds
    from sonic_adventure_studio.cutscene.compile import compile_cutscene
    scene, cs = new_scene()
    bpy.ops.sas.cutscene_cast(character='SONIC')
    scene.cursor.location = (0, 12, 0)
    bpy.ops.sas.cutscene_cast(character='TAILS')
    bpy.ops.sas.cutscene_cast(character='SONIC')
    bpy.ops.sas.cutscene_cast(character='EGGMAN')
    bpy.ops.sas.cutscene_cast(character='SUPER_SONIC')
    got = [(a.name, a.kind, a.player_index, a.object is not None) for a in cs.actors]
    check(got == [("sonic", 'PLAYER', 0, True), ("tails", 'NEW_PLAYER', 1, True), ("sonic_1", 'NEW_PLAYER', 2, True),
                  ("eggman", 'NEW_PLAYER', 3, True), ("super_sonic", 'NEW_PLAYER', 4, True)], "Add Character casts the game's players: %s" % got)
    check(len({a.object for a in cs.actors}) == 5, "each has a model of its own")
    cs.active_actor = 0
    # a line of the user's
    bpy.ops.sas.cutscene_say(speaker="sonic", text="Hey there!", move_on=True)
    message, talk = of(cs, 'MESSAGE')[0], of(cs, 'TALK_START')[0]
    check(message.text_english == "Hey there!" and talk.actor == "sonic" and talk.step == 0, "Say makes a text and a mouth")
    check(scene.frame_current > 40, "and goes on after it: frame %d" % scene.frame_current)
    # one of the game's
    line = next(x for x in library.lines() if x.texts[1] and x.mouth and x.voice != 402)
    step = scene.frame_current - 1
    bpy.ops.sas.cutscene_say_line(line=str(line.voice))
    voice = of(cs, 'VOICE')[0]
    check(voice.ivalue == line.voice and voice.step == step and voice.sound is not None, "Find A Line brings voice %d with its sound" % line.voice)
    check(of(cs, 'MESSAGE')[1].text_english != "" and of(cs, 'TALK_START')[1].mouth == line.mouth, "its text and its mouth")
    # a voice whose mouth is made up
    bpy.ops.sas.cutscene_say(speaker="tails", text="", number=948, move_on=True)
    talk = next(c for c in of(cs, 'TALK_START') if c.actor == "tails")
    seconds = library.voice_seconds(948)
    check(len(talk.mouth) > 1 and set(talk.mouth) <= set("ABCDEGMPQRSZbcd"), "a voice's mouth: %s" % talk.mouth)
    check(abs(next(c for c in of(cs, 'TALK_STOP') if c.actor == "tails").step - talk.step - seconds * 30) <= 1.0, "it stops with the voice")
    check(cs.length >= talk.step + seconds * 30, "the cutscene grows with what is said: %d steps" % cs.length)
    check([c.step for c in cs.commands] == sorted(c.step for c in cs.commands), "commands stay in order")
    cs.active_command = next(i for i, c in enumerate(cs.commands) if c.type == 'TALK_START' and c.actor == "sonic" and c.step == step)
    bpy.ops.sas.cutscene_fit_mouth()
    check(set(cs.commands[cs.active_command].mouth) <= set("ABCDEGMPQRSZbcd"), "Fit To Voice: %s" % cs.commands[cs.active_command].mouth)
    late = [w for w in compile_cutscene(bpy.context, cs, False, library).warnings if "fading" in w]
    check(not late, "one line after the other leaves each text on time: %s" % late)
    # sounds
    for kind, values in (('SOUND', {"ivalue": 0x11}), ('MUSIC', {"music": 'MUSIC_THESONIC'})):
        bpy.ops.sas.cutscene_command_add(type=kind)
        for k, v in values.items():
            setattr(cs.commands[cs.active_command], k, v)
    bpy.ops.sas.cutscene_sounds()
    strips = [s for s in scene.sequence_editor.strips if s.name.startswith("SAS ")]
    check(len(strips) == 4 and all(s.sound.packed_file for s in strips), "voices, music and an effect are on the timeline: %d" % len(strips))
    before = len(bpy.data.sounds)
    bpy.ops.sas.cutscene_sounds()
    check(len(bpy.data.sounds) == before, "getting them again leaves no copies (%d)" % before)
    voice = next(c for c in of(cs, 'VOICE') if c.ivalue == line.voice)  # the list has moved in memory since
    voice.ivalue = 402
    sounds.lay(bpy.context, cs)
    check(voice.sound is None, "a voice of another number loses the old sound")
    bpy.ops.sas.cutscene_preview()
    check(voice.sound is not None, "Build Preview gets the new one")
    text = export_c.script_text(compile_cutscene(bpy.context, cs, False, library))
    check("event_voice_play(402)" in text and "event_talk_start" in text and "event_create_player" in text, "it exports")
    # shots, without a window: the camera is the view
    cam = camera(scene, (-40, 0, 10), (0, 0, 5))
    scene.frame_set(1)
    scene.timeline_markers.new("A", frame=1).camera = cam
    from sonic_adventure_studio.cutscene import builder
    check(builder.shot_at(scene, cs, 20).camera == cam and len(builder.shots(scene, cs)) == 1, "a shot is a marker with a camera")
    bpy.ops.sas.cutscene_shot_remove(marker="A", frame=1)
    check(not builder.shots(scene, cs) and cam.name in bpy.data.objects, "removing one leaves a camera SAS didn't make")


def faces(library):
    from sonic_adventure_studio.disc import characters, mouth
    new_scene()
    for key, shapes in (("SONIC", 21), ("TAILS", 20), ("KNUCKLES", 20), ("AMY", 20), ("BIG", 8), ("TIKAL", 20)):
        arm, _char = characters.load(bpy.context, library, key)
        held = mouth.held(arm)
        check(held["shapes"] == shapes and len(mouth.talkers(arm)) == 2 * len(held["heads"]), "%s has %d mouth shapes" % (key, held["shapes"]))
        # the first shape is the still head: where the bones hold it, it can't jump as talk begins
        dg = bpy.context.evaluated_depsgraph_get()
        spans = []
        for state in (None, (0, 0, 0.0)):
            mouth.show(arm, state)
            bpy.context.view_layer.update()
            places = []
            for o in arm.children:
                if o.name.endswith("body") or "head talking" in o.name:
                    e = o.evaluated_get(dg)
                    co = np.empty(len(e.data.vertices) * 3, np.float32)
                    e.data.vertices.foreach_get("co", co)
                    places.append(co.reshape(-1, 3))
            p = np.concatenate(places)
            spans.append((p.min(0), p.max(0)))
        off = max(np.abs(spans[0][k] - spans[1][k]).max() for k in (0, 1))
        check(off < 0.35, "%s keeps its outline as it opens its mouth (%.2f off)" % (key, off))
        mouth.show(arm, None)
    arm = characters.load(bpy.context, library, "E102")[0]
    check(not mouth.held(arm)["heads"], "E-102 has no mouth")


def _talking(library):
    scene, cs = new_scene()
    ground()
    bpy.ops.sas.cutscene_cast(character='SONIC')
    scene.cursor.location = (0, 12, 0)
    bpy.ops.sas.cutscene_cast(character='TAILS')
    camera(scene, (-50, 0, 12), (0, 5, 5))
    for step, kind, values in ((2, 'TALK_START', {"actor": "sonic", "mouth": "CDEG"}), (6, 'TALK_START', {"actor": "tails", "mouth": "QMP0"}),
                               (60, 'TALK_STOP', {"actor": "sonic"}), (5, 'MESSAGE', {"text_english": "Hello!"}),
                               (10, 'VOICE', {"ivalue": 400}), (70, 'FADE', {"fade_mode": 'IN', "duration": 15})):
        c = cs.commands.add()
        c.step, c.type = step, kind
        for k, v in values.items():
            setattr(c, k, v)
    return scene, cs


def live(library):
    from sonic_adventure_studio.cutscene import live as live_mod
    from sonic_adventure_studio.cutscene import preview
    from sonic_adventure_studio.disc import mouth
    scene, cs = _talking(library)
    preview.build_preview(bpy.context, cs, sounds=False)
    rigs = [a.object for a in cs.actors]
    actions = [o.data.shape_keys.animation_data.action for r in rigs for o in mouth.talkers(r)]
    theater = live_mod.Theater(bpy.context, library, cs)
    check(not theater.left_out and not theater.warnings, "the game takes it as it is: %s" % (theater.left_out + theater.warnings))
    got, text = [[], []], 0
    stood = None
    while theater.going and theater.step_now < 88:
        theater.step(bpy.context)
        if theater.step_now < 0:
            continue
        theater.show()
        for row, m in zip(got, theater.members):
            row.append(m.pose.mouth if m.pose else None)
        text = max(text, int(theater.screen.picture.on_screen.sum()))
        if theater.step_now == 20:
            stood = [m.pose.matrix.translation.copy() for m in theater.members]
    for a, row in zip(cs.actors, got):
        want = preview.talk_states(cs, a, mouth.held(a.object))
        off = [s for s in range(3, len(row)) if (row[s] is None) != (want[s] is None) or
               row[s] is not None and (row[s][1] != want[s][1] or abs(row[s][2] - want[s][2]) > 0.02)]
        check(len(off) <= 1, "%s's mouth is as the preview has it on all steps but %s" % (a.name, off or "none"))
    check(max(abs(p.z) for p in stood) < 0.2, "both stand on the ground: %s" % [round(p.z, 2) for p in stood])
    bent = theater.members[1].puppet.trees[0].bends.swapped
    check(bool(bent), "Tails' tails bend")
    check(text > 0, "the text shows")
    theater.finish(bpy.context)
    check([o.data.shape_keys.animation_data.action for r in rigs for o in mouth.talkers(r)] == actions,
          "the preview's mouths are back afterwards")
    check(not any(k.name == "Bent" for r in rigs for o in r.children if o.data.shape_keys for k in o.data.shape_keys.key_blocks),
          "nothing is left of the bending")


def take(library):
    from sonic_adventure_studio.disc import mouth
    scene, cs = _talking(library)
    before = {k: len(getattr(bpy.data, k)) for k in ("objects", "meshes", "actions", "materials", "images", "collections", "shape_keys")}
    bpy.ops.sas.cutscene_take()
    check(cs.take is not None and cs.show_take, "a take is made and shown")
    rigs = [o for o in cs.take.objects if o.type == 'ARMATURE']
    check(len(rigs) == 2 and scene.camera.name in cs.take.objects, "it has the cast and the game's camera")
    sonic = next(r for r in rigs if "sonic" in r.name)
    scene.frame_set(1 + 12)
    check(mouth.is_talking(sonic), "Sonic's mouth is open at step 12")
    scene.frame_set(1 + 80)
    check(not mouth.is_talking(sonic), "and closed at step 80")
    tails = next(r for r in rigs if "tails" in r.name)
    body = next(o for o in tails.children if o.data.shape_keys and any(k.name.startswith("Bent") for k in o.data.shape_keys.key_blocks))
    dg = bpy.context.evaluated_depsgraph_get()

    def places():
        e = body.evaluated_get(dg)
        co = np.empty(len(e.data.vertices) * 3, np.float32)
        e.data.vertices.foreach_get("co", co)
        return co.reshape(-1, 3)
    scene.frame_set(1 + 10)
    a = places().copy()
    scene.frame_set(1 + 25)
    check(float(np.abs(places() - a).max()) > 0.5, "Tails' tails wag in it")
    check(all(o.data.shape_keys is None or o.data.shape_keys.animation_data is None or not mouth.is_talking(o.parent)
              for a in cs.actors for o in a.object.children), "the actors themselves stay as they were")
    check(scene.view_settings.view_transform == 'Standard', "the scene shows colors as the game does")
    # a text's window over a white wall is as dark as the game has it: half of what the screen shows, not of the light
    cs.show_take = False
    check(not cs.actors[0].object.hide_render and cs.take.hide_render, "Show Take off shows the actors again")
    bpy.ops.sas.cutscene_take_remove()
    after = {k: len(getattr(bpy.data, k)) for k in before}
    left = {k: after[k] - before[k] for k in before if after[k] > before[k]}
    check(not left, "removing it leaves nothing: %s" % left)


def _play(library, cs, until, look=()):
    """Run the cutscene in the game. Returns {step: [(actor, its height or None)]}, what was left out, and the warnings."""
    from sonic_adventure_studio.cutscene import live as live_mod
    theater, seen = live_mod.Theater(bpy.context, library, cs), {}
    while theater.going and theater.step_now < until:
        theater.step(bpy.context)
        if theater.step_now in look:
            theater.show()
            seen[theater.step_now] = [(m.actor, m.pose.matrix.translation.z if m.pose is not None else None) for m in theater.members]
    out = seen, list(theater.left_out), list(theater.warnings)
    theater.finish(bpy.context)
    return out


def cast(library):
    """Whomever Add Character offers is there when the game plays."""
    from sonic_adventure_studio.core import sa1
    from sonic_adventure_studio.cutscene.compile import compile_cutscene
    keys = [c[0] for c in sa1.CHARACTERS]
    for some in (keys[:5], keys[5:], ['SUPER_SONIC', 'TAILS']):
        scene, cs = new_scene()
        ground()
        camera(scene, (-50, 0, 12), (0, 5, 5))
        for i, key in enumerate(some):
            scene.cursor.location = (0, 15 * i, 0)
            bpy.ops.sas.cutscene_cast(character=key)
        cs.length = 40
        seen, left, warned = _play(library, cs, 35, (2, 30))
        check(not left and not warned, "the game takes %s: %s" % (", ".join(some), left + warned))
        for step, rows in seen.items():
            check(len(rows) == len(some) and all(z is not None and abs(z) < 0.3 for _a, z in rows), "step %d: all stand there: %s" % (step, rows))
    _scene, other = new_scene()
    bpy.ops.sas.cutscene_cast(character='EGGMAN')
    bpy.ops.sas.cutscene_cast(character='TAILS')
    got = [(a.name, a.kind, a.player_index) for a in other.actors if a.object is not None]
    check(got == [("tails", 'PLAYER', 0), ("eggman", 'NEW_PLAYER', 1)], "one plays with Tails, whom Eggman joins, whoever came first: %s" % got)
    other.actors[0].character = 'SONIC'
    bpy.ops.sas.cutscene_cast(character='SUPER_SONIC')
    needs = " ".join(compile_cutscene(bpy.context, other, False, library).needs)
    check("STAGE_CHAOS7" in needs, "exporting Super Sonic says where the game has him")


def _take_of_form(scene, cs, sonic, gold, shown):
    """A take has the change, and nothing of what it was made from shows with it."""
    from sonic_adventure_studio.cutscene import timeline
    bpy.ops.sas.cutscene_take()
    rigs = {r.name: r for r in cs.take.objects if r.type == 'ARMATURE'}
    states = []
    for step in (39, 45):
        timeline.set_step(scene, cs, step)
        bpy.context.view_layer.update()
        deps = bpy.context.evaluated_depsgraph_get()
        there = sorted("super" if "super" in n.lower() else "sonic" for n, r in rigs.items()
                       if shown(r) and r.evaluated_get(deps).matrix_world.to_scale().x > 0.5)
        states.append((there, shown(sonic) + shown(gold)))
    check(states == [(["sonic"], 0), (["super"], 0)], "a take has him turn, in place of the actors: %s" % states)
    cs.show_take = False
    bpy.context.view_layer.update()
    held = [o.name for o in bpy.data.objects if "sas_presence_held" in o]
    check(not shown(sonic) and shown(gold) and not held, "without the take the actors show as before: %d %d %s" % (shown(sonic), shown(gold), held))


def form(library):
    """Sonic turns super in the middle."""
    import tempfile
    from sonic_adventure_studio.cutscene import export_c, import_c, motions, timeline
    from sonic_adventure_studio.cutscene.compile import compile_cutscene
    for lead in ('SONIC', 'KNUCKLES'):  # with Knuckles in play, Sonic's motions aren't in the game's memory
        scene, cs = new_scene()
        ground()
        camera(scene, (-50, 0, 12), (0, 5, 5))
        for i, key in enumerate(dict.fromkeys((lead, 'SONIC'))):
            scene.cursor.location = (0, 15 * i, 0)
            bpy.ops.sas.cutscene_cast(character=key)
        cs.length = 90
        n = cs.actors[cs.active_actor].player_index
        sonic = cs.actors[cs.active_actor].object
        run = next(m for m in sonic.sas_motion.motions if "run" in m.action["sas_rows"].split())
        motions.key(sonic, run.uid, scene.frame_start + 60)  # by then he is someone else
        timeline.set_step(scene, cs, 0)
        try:
            bpy.ops.sas.cutscene_go_super()
            check(False, "turning super at the start is refused")
        except RuntimeError as exc:
            check("add Super Sonic instead" in str(exc), "turning super at the start is refused, saying what to do")
        timeline.set_step(scene, cs, 40)
        bpy.ops.sas.cutscene_go_super()
        a = cs.actors[cs.active_actor]
        check((a.kind, a.player_index, a.spawn_step, a.character) == ('SUPER', n, 40, 'SUPER_SONIC'), "he is player %d from step 40" % n)
        gold = a.object
        fly = next(m for m in gold.sas_motion.motions if "walk" in m.action.name)
        motions.key(gold, fly.uid, scene.frame_start + 65)

        def shown(obj):
            deps = bpy.context.evaluated_depsgraph_get()
            return sum(not o.evaluated_get(deps).hide_viewport for o in obj.children if o.type == 'MESH')
        states = []
        for step in (0, 39, 40, 80):
            timeline.set_step(scene, cs, step)
            bpy.context.view_layer.update()
            states.append((shown(sonic) > 0, shown(gold) > 0))
        check(states == [(True, False)] * 2 + [(False, True)] * 2, "Blender's timeline shows one, then the other: %s" % states)
        seen, left, _warned = _play(library, cs, 85, (10, 39, 40, 41, 60, 80))
        who = {s: [name for name, z in rows if z is not None and name in ("sonic", "super_sonic")] for s, rows in seen.items()}
        check(not left and who == {s: ["sonic" if s < 40 else "super_sonic"] for s in seen}, "and so does the game: %s %s" % (who, left))
        compiled = compile_cutscene(bpy.context, cs, False, library)
        check(not any(o.kind == "play_action" and o.args["action"] == "sonic_run_action" for o in compiled.ops), "what Sonic would play after it stays out")
        with tempfile.TemporaryDirectory() as folder:
            files = export_c.write_event(compiled, folder, False)
            back = import_c.parse_script(next(f for f in files if f.endswith("script.c")), 'us')
        got = [(b.kind, b.player_index, b.spawn_step) for b in back.actors.values() if b.character == 'SUPER_SONIC']
        check(got == [('SUPER', n, 40)] and back.length == 90 and not back.custom, "the exported script reads back: %s" % got)
        if lead == 'SONIC':
            _take_of_form(scene, cs, sonic, gold, shown)
        cs.actors[cs.active_actor].kind = 'NEW_PLAYER'
        cs.actors[cs.active_actor].spawn_step = 0
        check(not any(o.get("sas_presence") for o in bpy.data.objects), "without it both are there throughout again")


def pick(library):
    """Faces picked for the cast: the pictures, the commands, the preview, the game's own run and the script."""
    from sonic_adventure_studio.cutscene import export_c, import_c, preview
    from sonic_adventure_studio.cutscene import faces as tools
    from sonic_adventure_studio.cutscene import live as live_mod
    from sonic_adventure_studio.cutscene.compile import compile_cutscene
    from sonic_adventure_studio.disc import faces as pictures
    from sonic_adventure_studio.disc import mouth
    scene, cs = new_scene()
    ground()
    bpy.ops.sas.cutscene_cast(character='SONIC')
    scene.cursor.location = (0, 12, 0)
    bpy.ops.sas.cutscene_cast(character='TAILS')
    camera(scene, (-50, 0, 12), (0, 5, 5))
    sonic, tails = (a.object for a in cs.actors)

    head = pictures.head_of(sonic)
    icons = pictures.icons(head, now=True)
    check(sorted(icons) == pictures.shapes_of(head) == list(range(21)), "Sonic has 21 pictures of faces")
    seen = dict(pictures.draw(head))
    alike = [n for n in range(1, 20) if np.abs(seen[n] - seen[0]).mean() < 0.0005]
    check(not alike and all(0.3 < p[..., 3].mean() < 1.0 for p in seen.values()), "each face looks its own: %s" % alike)
    green = seen[0][..., 1] - np.maximum(seen[0][..., 0], seen[0][..., 2])
    shut = seen[3][..., 1] - np.maximum(seen[3][..., 0], seen[3][..., 2])
    check((green > 0.2).sum() > 12 > (shut > 0.2).sum(), "his eyes are in them, and shut in Eyes Shut")

    def at(obj, step, shape, ease=5):
        bpy.context.view_layer.objects.active = obj
        scene.frame_set(1 + step)
        obj.sas_motion.face_ease = ease
        return bpy.ops.sas.face_pick(shape=shape)
    check(at(sonic, 5, 15) == {'FINISHED'} and [(c.type, c.step, c.actor, c.ivalue, c.duration) for c in cs.commands] ==
          [('FACE', 5, "sonic", 15, 5)], "picking a face makes a command")
    at(sonic, 5, 17)
    check([c.ivalue for c in of(cs, 'FACE')] == [17], "another at the same step takes its place")
    check(sonic.sas_motion.face == '17' and tools.shown(bpy.context, sonic) == 17, "the panel shows it")
    bpy.ops.sas.face_remove()
    check(not len(cs.commands) and tools.shown(bpy.context, sonic) is None, "it can be removed")
    at(sonic, 5, 15)
    sonic.sas_motion.face = '14'
    check([c.ivalue for c in of(cs, 'FACE')] == [14], "the big picture picks as well")
    try:
        at(tails, 0, 20)
        check(False, "Tails has no face 20")
    except RuntimeError as exc:
        check("no face 20" in str(exc), "Tails has no face 20")
    at(tails, 0, 11, 0)
    at(tails, 40, 3, 10)
    scene.frame_set(1 + 30)
    bpy.ops.sas.cutscene_say(speaker="sonic", text="Look out!", move_on=False)
    end = of(cs, 'FACE')[-1]
    check(end.actor == "sonic" and end.ivalue == 14 and not of(cs, 'TALK_STOP') and of(cs, 'TALK_START')[0].step == 30,
          "after a line the face from before it comes back")
    bpy.context.view_layer.objects.active = sonic
    scene.frame_set(1 + 80)
    bpy.ops.sas.face_relax()
    check([(c.type, c.step) for c in tools.orders(cs, cs.actors[0])][-2:] == [('FACE', 80), ('TALK_STOP', 85)], "Back To Normal eases out")
    cs.length = 90
    cs.active_command = next(i for i, c in enumerate(cs.commands) if c.type == 'FACE' and c.step == 40)
    cs.commands[cs.active_command].face = '2'
    check(cs.commands[cs.active_command].ivalue == 2, "a command's own picture picks as well")

    # the preview
    keys = pictures.head_of(tails).data.shape_keys.key_blocks

    def values(step, block):
        scene.frame_set(1 + step)
        bpy.context.view_layer.update()
        return round(block.value, 2)
    sad, squint = keys[mouth.shape_name(11)], keys[mouth.shape_name(2)]
    got = [(values(s, sad), values(s, squint)) for s in (0, 20, 40, 45, 50, 88)]
    check(got == [(1.0, 0.0), (1.0, 0.0), (1.0, 0.0), (0.5, 0.5), (0.0, 1.0), (0.0, 1.0)], "the preview eases from face to face: %s" % got)

    # the game
    theater = live_mod.Theater(bpy.context, library, cs)
    check(not theater.left_out and not theater.warnings, "the game takes the faces: %s" % (theater.left_out + theater.warnings))
    rows = [[], []]
    while theater.going and theater.step_now < 89:
        theater.step(bpy.context)
        if theater.step_now >= 0:
            theater.show()
            for row, m in zip(rows, theater.members):
                row.append(m.pose.mouth if m.pose else None)
    for a, row in zip(cs.actors, rows):
        want = preview.talk_states(cs, a, mouth.held(a.object))
        off = [s for s in range(len(row)) if (row[s] is None) != (want[s] is None) or
               row[s] is not None and (row[s][:2] != want[s][:2] or abs(row[s][2] - want[s][2]) > 0.02)]
        check(len(row) > 80 and len(off) <= 1, "the game has %s's face as the preview does on all steps but %s" % (a.name, off or "none"))
    theater.finish(bpy.context)

    # the script
    import tempfile
    compiled = compile_cutscene(bpy.context, cs, False, library)
    with tempfile.TemporaryDirectory() as folder:
        files = export_c.write_event(compiled, folder, False)
        script = next(f for f in files if f.endswith("script.c"))
        text = open(script, encoding="utf-8").read()
        back = import_c.parse_script(script, 'us')
    check("static struct event_mouth_key %s_face_1[] = {" % compiled.event in text and
          "%s_face(event_get_player(0), NULL, 0);" % compiled.event in text, "the script has the faces as mouth scripts of the game's")
    want = [(c.step, c.actor, c.ivalue, c.duration) for c in cs.commands if c.type == 'FACE']
    got = [(c.step, c.values["actor"], c.values["ivalue"], c.values["duration"]) for c in back.commands if c.type == 'FACE']
    check(sorted((s, {"player0": "sonic"}.get(a, a), *rest) for s, a, *rest in got) == sorted(want) and not back.custom and "_face" not in back.declarations,
          "and reads back as the same faces: %s" % got)


PARTS = {"build": build, "faces": faces, "pick": pick, "live": live, "take": take, "cast": cast, "form": form}


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    sas.register()
    from sonic_adventure_studio.disc import library, ops
    ops.disc_path = lambda context=None: args[0]
    lib = library.open_library(args[0])
    for name in args[1:] or PARTS:
        print("--", name)
        try:
            PARTS[name](lib)
        except Exception:
            traceback.print_exc()
            FAILED.append(name)
    sas.unregister()
    print("failures: %d" % len(FAILED))
    if FAILED:
        raise SystemExit(1)


main()
