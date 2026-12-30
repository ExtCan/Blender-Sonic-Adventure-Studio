# SPDX-License-Identifier: GPL-3.0-or-later
"""Disc assets against a real disc. Never saves anything.

    blender --factory-startup -b --python tests/disc_test.py -- PART GDI [DECOMP]

PART is characters, discs, events or survey, so they can run side by side.
"""

import glob
import os
import sys
import time
import traceback

import bpy
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import sonic_adventure_studio as sas  # noqa: E402

FAILS = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAILS.append(what)


def longest_edge(mesh, points):
    """What is folded away has no size, though the points of an eye and its head may lie apart."""
    ends = np.empty(len(mesh.edges) * 2, np.int32)
    mesh.edges.foreach_get("vertices", ends)
    ends = ends.reshape(-1, 2)
    return float(np.linalg.norm(points[ends[:, 0]] - points[ends[:, 1]], axis=1).max())


def expected(nodes, motion, frame, offset, welds, root):
    """Every drawn point in Blender's space, by the game's own transforms."""
    from sonic_adventure_studio.disc import ninja
    world, out, where = [], [], {}
    for n in nodes:
        t = motion.tracks[n.index]
        local = ninja.local_matrix(ninja.sample(t, 'pos', n.pos, [frame])[0], ninja.sample(t, 'ang', n.ang, [frame])[0],
                                   ninja.sample(t, 'scl', n.scl, [frame])[0], bool(n.flags & ninja.EVAL_ZXY_ANG))
        world.append(local if n.parent is None else world[n.parent.index] @ local)
        if n.model is not None and not n.flags & ninja.EVAL_HIDE:
            where[n.address & ninja.ADDRESS_MASK] = len(out)
            out.extend(n.model.points @ world[-1][:3, :3].T + world[-1][:3, 3])
    both = set()
    for base, a, b, kind, pairs in welds:
        a, b = a & ninja.ADDRESS_MASK, b & ninja.ADDRESS_MASK
        if base & ninja.ADDRESS_MASK != root or a not in where or b not in where:
            continue
        for x, y in pairs:
            i, j = where[a] + x, where[b] + y
            if kind == ninja.WELD_TO_A:
                out[j] = out[i]
            elif kind == ninja.WELD_TO_B:
                out[i] = out[j]
            else:
                both.update((i, j))
    p = np.array(out)
    return np.stack([p[:, 0], -p[:, 2], p[:, 1] + offset], axis=1), both


def test_characters(gdi, _decomp):
    from sonic_adventure_studio.core import compat
    from sonic_adventure_studio.disc import characters, library
    lib = library.open_library(gdi)
    check(lib.exact, "disc recognized: %s" % lib.label)
    ctx = bpy.context
    for key in ("SONIC", "TAILS", "KNUCKLES", "AMY", "BIG", "E102", "EGGMAN", "TIKAL", "SUPER_SONIC"):
        t0 = time.time()
        arm, char = characters.load(ctx, lib, key)
        took = time.time() - t0
        actions = {a["sas_symbol"]: a for a in bpy.data.actions if a.get("sas_character") == key}
        labels = {v.address: v.label for v in characters.label_variants(char)}
        arm.animation_data.action = None
        worst, tried, hidden_ok = 0.0, 0, True
        for a in char.actions:
            for frame in {0, int(a.motion.frames) // 2, int(a.motion.frames) - 1}:
                compat.apply_action_pose(arm, actions[a.symbol], frame)
                ctx.view_layer.update()
                dg = ctx.evaluated_depsgraph_get()
                for child in arm.children:
                    ev = child.evaluated_get(dg)
                    co = np.empty(len(ev.data.vertices) * 3, np.float32)
                    ev.data.vertices.foreach_get("co", co)
                    co = co.reshape(-1, 3)
                    mine = child.name == "%s %s" % (char.label, labels[a.object] or "body")
                    if mine:
                        want, both = expected(char.trees[a.object], a.motion, frame, characters.draw_height(key), char.welds, a.object)
                        err = np.linalg.norm(co - want, axis=1)
                        err[list(both)] = 0  # halfway welds: skinning only comes close
                        worst = max(worst, float(err.max()))
                        tried += 1
                    elif longest_edge(ev.data, co) > 1e-3:
                        hidden_ok = False
        check(worst < 0.02, "%s: %d poses match the game's (worst %.4f units, loaded in %.1fs, %d actions)" % (
            key, tried, worst, took, len(actions)))
        check(hidden_ok, "%s: models an action doesn't use are out of sight" % key)
        if key != "TIKAL":
            compat.apply_action_pose(arm, next(a for a in actions.values() if "stand" in a["sas_rows"].split()), 0)
            ctx.view_layer.update()
            body = next(c for c in arm.children if c.name.endswith("body"))
            ev = body.evaluated_get(ctx.evaluated_depsgraph_get())
            low = min(v.co.z for v in ev.data.vertices)
            check(abs(low) < 0.75, "%s stands on its origin (feet at %.2f)" % (key, low))
        tex = [m for c in arm.children for m in c.data.materials if any(n.type == 'TEX_IMAGE' for n in m.node_tree.nodes)]
        check(len(tex) > 3 and all(n.image.has_data or n.image.packed_file for m in tex for n in m.node_tree.nodes if n.type == 'TEX_IMAGE'),
              "%s: %d textured materials" % (key, len(tex)))


def test_discs(gdi, _decomp):
    from sonic_adventure_studio.disc import library
    from sonic_adventure_studio.disc import ops as disc_ops
    from sonic_adventure_studio.disc.gdi import DiscError
    other = [g for g in glob.glob(os.path.join(os.path.dirname(os.path.dirname(gdi)), "*", "*.gdi")) if os.path.normpath(g) != os.path.normpath(gdi)]
    for g in other:
        try:
            library.open_library(g)
            check(False, "refuses %s" % os.path.basename(g))
        except DiscError as exc:
            check("SAS reads Sonic Adventure" in str(exc), "refuses another game: %s" % exc)
    check(disc_ops.check(os.path.join(ROOT, "no such.gdi")) is None and "no disc image" in disc_ops.STATUS["error"], "a missing .gdi says so")


def _import(decomp, ev, lib):
    from sonic_adventure_studio.cutscene import import_c, preview
    from sonic_adventure_studio.disc import events
    path = os.path.join(decomp, "events", ev, "script.c")
    cs = import_c.build_cutscene(bpy.context, import_c.parse_script(path, 'us'))
    rep = events.load_event(bpy.context, cs, lib, events.find_root(path))
    out = preview.build_preview(bpy.context, cs)
    return cs, rep, out


def test_events(gdi, decomp):
    from sonic_adventure_studio.disc import events, library
    lib = library.open_library(gdi)
    for ev in ("ev0001", "ev0003", "ev0011", "ev0028"):
        t0 = time.time()
        cs, rep, out = _import(decomp, ev, lib)
        arms = [a.object for a in cs.actors if a.object is not None and a.object.type == 'ARMATURE']
        check(rep["event"] and rep["actors"] and rep["motions"], "%s: %d of %d actors, %d motions, %s strips, missing %s (%.1fs)" % (
            ev, rep["actors"], len(cs.actors), rep["motions"], out.get("strips"), rep["missing"][:4], time.time() - t0))
        check(all(o.children and all(len(c.data.vertices) for c in o.children) for o in arms), "%s: actors have meshes" % ev)
        scene = bpy.context.scene
        scene.frame_set(int(cs.start_frame))
        shown = [o.name for o in arms if o.children and max(max(c.evaluated_get(bpy.context.evaluated_depsgraph_get()).dimensions) for c in o.children) > 0.5]
        check(len(shown) == len(arms), "%s: %d of %d actors show" % (ev, len(shown), len(arms)))
        again = events.load_event(bpy.context, cs, lib, decomp)
        now = [o for o in bpy.data.objects if o.type == 'ARMATURE' and o.name.startswith(ev)]
        check(again["actors"] == rep["actors"] and len(now) == len(arms), "%s: loading again replaces them (%d)" % (ev, len(now)))


def test_survey(gdi, decomp):
    """Which motions of all the events resolve, without building them."""
    from sonic_adventure_studio.cutscene import import_c
    from sonic_adventure_studio.disc import events, library
    lib = library.open_library(gdi)
    total = found = 0
    whole = 0
    missing = {}
    players = {}
    paths = sorted(glob.glob(os.path.join(decomp, "events", "ev*", "script.c")))
    for path in paths:
        ev = os.path.basename(os.path.dirname(path))
        cs = import_c.build_cutscene(bpy.context, import_c.parse_script(path, 'us'), make_objects=False)
        players[ev] = {(a.kind, a.player_index): a.character for a in cs.actors if a.kind != 'ACTOR' and a.kind != 'TASK'}
        source = events.EventSource(lib, decomp, ev)
        n = 0
        cmds = {(c.type, c.symbol, c.symbol2): c for c in cs.commands if c.type in events.ACTION_TYPES}
        for key, c in cmds.items():
            total += 1
            if source.motion(c) is None:
                n += 1
                missing.setdefault(ev, []).append(key[1])
        whole += not n
        found += len(cmds) - n
        lib._images = {k: v for k, v in lib._images.items() if "/EV" not in k}
    check(found > total * 0.9, "%d of %d motions the events play are found; %d of %d events complete" % (found, total, whole, len(paths)))
    want = {("ev0001", 'PLAYER', 0): 'SONIC', ("ev0034", 'PLAYER', 0): 'TAILS', ("ev0034", 'NEW_PLAYER', 2): 'SONIC',
            ("ev0060", 'PLAYER', 0): 'AMY', ("ev0085", 'PLAYER', 0): 'KNUCKLES', ("ev00b1", 'PLAYER', 0): 'E102',
            ("ev00d0", 'PLAYER', 0): 'BIG', ("ev00ff", 'PLAYER', 0): 'SONIC', ("ev00ff", 'SUPER', 0): 'SUPER_SONIC'}
    wrong = {k: players[k[0]].get(k[1:]) for k, v in want.items() if players[k[0]].get(k[1:]) != v}
    check(not wrong, "each event's players are who they are: %s" % wrong)
    print("missing:", dict(list(missing.items())[:12]))


def main():
    part, gdi, *rest = sys.argv[sys.argv.index("--") + 1:]
    folder = os.path.dirname(gdi)
    before = {f: (os.path.getsize(os.path.join(folder, f)), os.stat(os.path.join(folder, f)).st_mtime_ns) for f in os.listdir(folder)}
    sas.register()
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    globals()["test_" + part](gdi, rest[0] if rest else "")
    after = {f: (os.path.getsize(os.path.join(folder, f)), os.stat(os.path.join(folder, f)).st_mtime_ns) for f in os.listdir(folder)}
    check(before == after, "the disc's files are untouched")
    print("%s: %d failures" % (part, len(FAILS)))


try:
    main()
except Exception:  # pylint: disable=broad-except
    traceback.print_exc()
    FAILS.append("crashed")
sys.stdout.flush()
sys.stderr.flush()
os._exit(1 if FAILS else 0)
