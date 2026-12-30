# SPDX-License-Identifier: GPL-3.0-or-later
"""When actors are there, on Blender's timeline.

An actor's meshes are hidden outside the steps from which it appears until it
leaves, by a driver on their visibility. Its armature and what moves it stay
as they are.
"""

from . import timeline
from .compile import life

PATHS = ("hide_viewport", "hide_render")
MARK, HELD = "sas_presence", "sas_presence_held"
#: who else has a say in whether an actor shows: the game while it plays, and a take that is shown in its place
LIVE, TAKE = 1, 2


def _meshes(obj):
    return [o for o in (obj, *obj.children_recursive) if o.type == 'MESH']


def _drivers(obj):
    ad = obj.animation_data
    return [d for d in ad.drivers if d.data_path in PATHS] if ad is not None else []


def hidden_when(scene, cs, actor):
    """The expression that hides an actor's meshes, or "" for one that is there throughout."""
    first, last = life(cs, actor)
    out = []
    if first > 0:
        out.append("frame < %g" % (timeline.step_to_frame(scene, cs, first) - 0.01))
    if last < cs.length:
        out.append("frame > %g" % (timeline.step_to_frame(scene, cs, last) - 0.01))
    return " or ".join(out)


def lay(scene, cs):
    """Have the scene's actors come and go as the cutscene says. Returns how many do."""
    wanted, count = {}, 0
    for a in cs.actors if cs is not None else ():
        when = hidden_when(scene, cs, a) if a.object is not None else ""
        if when:
            count += 1
            for o in _meshes(a.object):
                if MARK in o or not _drivers(o):  # a driver of the user's stays
                    wanted[o] = when
    for o in scene.objects:
        if MARK not in o and o not in wanted:
            continue
        when = wanted.get(o, "")
        if o.get(MARK) == when:
            continue
        for path in PATHS:
            o.driver_remove(path)
        if not when:
            del o[MARK]
            if not o.get(HELD):
                o.hide_viewport = o.hide_render = False
            continue
        o[MARK] = when
        for path in PATHS:
            curve = o.driver_add(path)
            curve.driver.type = 'SCRIPTED'
            curve.driver.expression = when
            curve.mute = bool(o.get(HELD))
    return count


def hold(obj, who, on):
    """Leave an object's visibility to who (LIVE or TAKE), or no longer. The other may have it still."""
    held = obj.get(HELD, 0)
    now = held | who if on else held & ~who
    if now:
        obj[HELD] = now
    elif HELD in obj:
        del obj[HELD]
    if MARK not in obj:
        return
    for d in _drivers(obj):
        d.mute = bool(now)
        d.driver.expression = d.driver.expression  # has Blender work it out anew, without a change of frame
    if now and not held:
        obj.hide_viewport = obj.hide_render = False


def hold_all(obj, who, on):
    for o in _meshes(obj):
        hold(o, who, on)
