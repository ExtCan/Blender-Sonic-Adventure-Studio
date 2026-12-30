# SPDX-License-Identifier: GPL-3.0-or-later
"""Seeing a cutscene in Blender before it runs in the game.

build_preview turns the commands into Blender animation the way SA1 would
play them: the event camera from the camera commands, queued motions as NLA
strips, stand-ins moved by Set Position / Move, sounds as sequencer strips.
A viewport overlay shows the messages and the fade in camera view.
"""

import math

import blf
import bpy
import gpu
from bpy_extras import view3d_utils
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from ..collision import overlay
from ..core import compat, sa1
from ..disc import build, mouth
from . import calls, motions, presence, timeline

EVENT_CAMERA = "SAS Event Camera"
_handle = None


def tag_dirty():
    compat.tag_redraw_all_3d()


def active_cutscene(scene):
    sas = getattr(scene, "sas", None)
    if sas is None or not len(sas.cutscenes):
        return None
    i = min(max(sas.active_cutscene, 0), len(sas.cutscenes) - 1)
    return sas.cutscenes[i]


def current_step(scene, cs):
    frame = scene.frame_current + scene.frame_subframe
    return (frame - cs.start_frame) * sa1.EVENT_STEPS_PER_SECOND / timeline.scene_fps(scene)


# --------------------------------------------------------------------------
# State at a step: messages and the fade
# --------------------------------------------------------------------------

def message_at(cs, step):
    """The message showing at a step, or None."""
    shown = None
    for c in sorted((c for c in cs.commands if c.enabled and c.step <= step and c.type in ('MESSAGE', 'MESSAGE_CLOSE')),
                    key=lambda c: c.step):
        shown = c if c.type == 'MESSAGE' else None
    if shown is not None:
        end = calls.closes_at(cs, shown)
        if end is not None and step >= end:
            return None
    return shown


def fade_at(cs, step):
    """(alpha, color) of the event fade at a step."""
    alpha = 0.0
    color = (0.0, 0.0, 0.0)
    for c in cs.commands:
        if not c.enabled or c.type != 'FADE' or c.step > step:
            continue
        t = step - c.step
        d = max(c.duration, 0)
        color = tuple(c.color)
        if c.fade_mode == 'IN':
            alpha = 1.0 if d == 0 else min(1.0, t / d)
        elif c.fade_mode == 'OUT':
            alpha = 0.0 if d == 0 else max(0.0, 1.0 - t / d)
        elif c.fade_mode == 'HOLD':
            alpha = 1.0
        else:
            alpha = 0.0
    return alpha, color


# --------------------------------------------------------------------------
# Overlay
# --------------------------------------------------------------------------

def _camera_frame_px(context, scene):
    cam = scene.camera
    region = context.region
    rv3d = context.region_data
    if cam is None or cam.type != 'CAMERA' or rv3d is None:
        return None
    corners = [cam.matrix_world @ v for v in cam.data.view_frame(scene=scene)]
    pts = [view3d_utils.location_3d_to_region_2d(region, rv3d, p) for p in corners]
    if any(p is None for p in pts):
        return None
    xs = [p.x for p in pts]
    ys = [p.y for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def mixed(color):
    """A color whose alpha covers as much in Blender's view, which mixes light, as it does in the game, which mixes
    what the screen shows. Black comes out exactly so over anything, others over black and over a light grey."""
    a = color[3]
    own = [sa1.srgb_to_linear(c * a) for c in color[:3]]
    grey = sa1.srgb_to_linear(0.6)
    alpha = 1.0 - sum(min(1.0, (sa1.srgb_to_linear(c * a + 0.6 * (1.0 - a)) - o) / grey) for c, o in zip(color[:3], own)) / 3.0
    if alpha <= 1e-6:
        return 0.0, 0.0, 0.0, 0.0
    return (*(sa1.linear_to_srgb(min(1.0, o / alpha)) for o in own), alpha)


def _rect(x0, y0, x1, y1, color):
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'TRIS', {"pos": ((x0, y0), (x1, y0), (x1, y1), (x0, y1))},
                             indices=((0, 1, 2), (0, 2, 3)))
    shader.bind()
    shader.uniform_float("color", mixed(color))
    batch.draw(shader)


def draw_overlay():
    context = bpy.context
    scene = context.scene
    rv3d = context.region_data
    if rv3d is None or rv3d.view_perspective != 'CAMERA':
        return
    cs = active_cutscene(scene)
    if cs is None or not cs.show_subtitles or cs.take is not None and cs.show_take or overlay.playing:
        return
    step = current_step(scene, cs)
    if step < 0 or step > cs.length:
        return
    frame = _camera_frame_px(context, scene)
    if frame is None:
        return
    x0, y0, x1, y1 = frame
    w = x1 - x0
    h = y1 - y0
    gpu.state.blend_set('ALPHA')
    alpha, color = fade_at(cs, step)
    if alpha > 0.0:
        _rect(x0, y0, x1, y1, (color[0], color[1], color[2], alpha))
    msg = message_at(cs, step)
    font = 0
    if msg is not None:
        text = msg.text_for(cs.preview_language) or msg.display_text()
        if text:
            # where the game's window is, on its screen of 640 by 480
            u = w / 640.0
            _rect(x0, y1 - 440 * h / 480, x1, y1 - 380 * h / 480, (0.0, 0.0, 0.0, 0.5))
            blf.size(font, 20 * u)
            blf.color(font, 1.0, 1.0, 1.0, 1.0)
            lines = sa1.message_text(text).split("\n")
            widths = [blf.dimensions(font, line)[0] for line in lines]
            for i, (line, lw) in enumerate(zip(lines, widths)):
                left = {'LEFT': 70 * u, 'LINES': (w - lw) / 2, 'BLOCK': (w - max(widths)) / 2}[msg.align]
                blf.position(font, x0 + left, y1 - (402 + 25 * i) * h / 480, 0)
                blf.draw(font, line)
    blf.size(font, 12)
    blf.color(font, 1.0, 1.0, 1.0, 0.8)
    label = "%s  step %d / %d" % (cs.event_name().upper(), int(step), cs.length)
    blf.position(font, x0 + 6, y1 - 18, 0)
    blf.draw(font, label)
    gpu.state.blend_set('NONE')


# --------------------------------------------------------------------------
# Building the preview
# --------------------------------------------------------------------------

def _actor_points(context, cs, names):
    """Positions (SA units) of actor objects at every step, for camera looks
    and follows."""
    scene = context.scene
    scale = scene.sas.unit_scale
    out = {n: [] for n in names}
    if not names:
        return out
    before = scene.frame_current
    for step in range(cs.length + 1):
        timeline.set_step(scene, cs, step)
        for n in names:
            a = cs.actor(n)
            obj = a.object if a else None
            if obj is not None:
                out[n].append((sa1.to_sa(obj.matrix_world.translation, scale), obj.matrix_world.copy()))
            else:
                out[n].append((Vector(), None))
    scene.frame_set(before)
    return out


def _start_camera(context, cs):
    """Where the game camera is when the event takes it: the scene camera at
    the start frame, else the 3D view."""
    scene = context.scene
    scale = scene.sas.unit_scale
    cam = scene.camera if scene.camera is not None and scene.camera.name != EVENT_CAMERA else None
    if cam is not None:
        pos, ang = sa1.camera_matrix_to_sa(cam.matrix_world, scale)
        return pos, ang
    return Vector((0.0, 0.0, 0.0)), (0, 0, 0)


def simulate_camera(context, cs, actor_points=None):
    """[(pos, ang, fov)] for each step, from the camera commands."""
    cmds = sorted((c for c in cs.commands if c.enabled and c.type in
                   ('CAMERA_POS', 'CAMERA_ANG', 'CAMERA_FOV', 'CAMERA_LOOK_AT', 'CAMERA_LOOK_ACTOR',
                    'CAMERA_LOOK_CLEAR', 'CAMERA_FOLLOW', 'CAMERA_FOLLOW_CLEAR')), key=lambda c: c.step)
    scale = context.scene.sas.unit_scale
    pos, ang = _start_camera(context, cs)
    cam = timeline.EventCamera(pos, ang)
    follow = None
    follow_prev = None
    out = []
    i = 0
    for step in range(cs.length + 1):
        while i < len(cmds) and cmds[i].step <= step:
            c = cmds[i]
            i += 1
            if c.type == 'CAMERA_POS':
                p = sa1.to_sa(Vector(c.vec), scale)
                if c.use_object and c.target_object is not None:
                    p = sa1.to_sa(c.target_object.matrix_world.translation, scale)
                cam.set_pos(c.ease, c.duration, p)
            elif c.type == 'CAMERA_ANG':
                cam.set_ang(c.ease, c.duration, [sa1.rad_to_ang(a) for a in c.sa_angles])
            elif c.type == 'CAMERA_FOV':
                cam.set_fov(c.ease, max(1, c.duration), sa1.rad_to_ang(c.fov))
            elif c.type == 'CAMERA_LOOK_AT':
                p = sa1.to_sa(Vector(c.vec), scale)
                if c.use_object and c.target_object is not None:
                    p = sa1.to_sa(c.target_object.matrix_world.translation, scale)
                cam.look_at(c.ease, c.duration, ('POINT', p), sa1.rad_to_ang(c.roll))
            elif c.type == 'CAMERA_LOOK_ACTOR':
                cam.look_at(c.ease, c.duration, ('ACTOR', c.actor, Vector(c.offset)), sa1.rad_to_ang(c.roll))
            elif c.type == 'CAMERA_LOOK_CLEAR':
                cam.look_clear()
            elif c.type == 'CAMERA_FOLLOW':
                follow = c.actor
                follow_prev = None
            elif c.type == 'CAMERA_FOLLOW_CLEAR':
                follow = None
        if follow is not None and actor_points and follow in actor_points:
            p = actor_points[follow][min(step, len(actor_points[follow]) - 1)][0]
            if follow_prev is not None:
                d = p - follow_prev
                cam.pos_to = cam.pos_to + d
                cam.pos_from = cam.pos_from + d
                cam.pos = cam.pos + d
            follow_prev = p
        look_point = None
        if cam.look is not None:
            if cam.look[0] == 'POINT':
                look_point = cam.look[1]
            elif actor_points and cam.look[1] in actor_points:
                seq = actor_points[cam.look[1]]
                p, m = seq[min(step, len(seq) - 1)]
                off = cam.look[2]
                a = cs.actor(cam.look[1])
                if m is not None and a is not None:
                    # the offset turns with the task: about y by its ang.y and a
                    # quarter turn (event_camera_step), x and z ignored here
                    if a.kind in sa1.PLAYER_KINDS:
                        hy = sa1.ang_to_rad(sa1.heading_from_matrix(m, a.forward_axis))
                    else:
                        hy = sa1.ang_to_rad(sa1.actor_matrix_to_task_angles(m)[1])
                    t = hy + math.pi / 2
                    c_, s_ = math.cos(t), math.sin(t)
                    off = Vector((off.x * c_ + off.z * s_, off.y, -off.x * s_ + off.z * c_))
                look_point = p + off
        cam.step(look_point)
        out.append((cam.pos.copy(), list(cam.ang), cam.fov))
    return out


def _ensure_event_camera(scene):
    obj = bpy.data.objects.get(EVENT_CAMERA)
    if obj is None or obj.type != 'CAMERA':
        data = bpy.data.cameras.new(EVENT_CAMERA)
        obj = bpy.data.objects.new(EVENT_CAMERA, data)
    if obj.name not in scene.objects:
        scene.collection.objects.link(obj)
    return obj


def _clear_action(id_data):
    ad = id_data.animation_data
    if ad is not None and ad.action is not None:
        act = ad.action
        ad.action = None
        if act.users == 0:
            bpy.data.actions.remove(act)


def bake_event_camera(context, cs, frames):
    scene = context.scene
    scale = scene.sas.unit_scale
    names = sorted({c.actor for c in cs.commands if c.enabled and c.actor and
                    c.type in ('CAMERA_LOOK_ACTOR', 'CAMERA_FOLLOW')})
    points = _actor_points(context, cs, names)
    states = simulate_camera(context, cs, points)
    obj = _ensure_event_camera(scene)
    _clear_action(obj)
    _clear_action(obj.data)
    obj.rotation_mode = 'XYZ'
    prev = None
    sensor = obj.data
    sensor.sensor_fit = 'HORIZONTAL'
    for step, (pos, ang, fov) in enumerate(states):
        m = sa1.sa_camera_to_matrix(pos, ang, scale)
        frame = timeline.step_to_frame(scene, cs, step)
        obj.location = m.translation
        eul = m.to_euler('XYZ', prev) if prev is not None else m.to_euler('XYZ')
        prev = eul
        obj.rotation_euler = eul
        obj.keyframe_insert("location", frame=frame)
        obj.keyframe_insert("rotation_euler", frame=frame)
        sensor.lens = sa1.lens_for_horizontal_fov(sensor, scene, fov * sa1.TAU / sa1.ANGLE_TURN)
        sensor.keyframe_insert("lens", frame=frame)
    compat.set_all_interpolation(obj, 'LINEAR')
    compat.set_all_interpolation(obj.data, 'LINEAR')
    if cs.camera_source == 'NONE':
        scene.camera = obj
    return obj


def build_motion_strips(context, cs):
    """NLA strips of the motions every actor plays, by its keys and by the commands. Returns how many."""
    count = 0
    for a in cs.actors:
        if a.object is not None:
            motions.make_room(a.object)
            count += motions.update(context.scene, cs, a.object, a, True) or 0
    return count


def _actor_track(cs, a, scale):
    """[(step, pos_sa, task_ang)] keys for a stand-in, from the commands."""
    keys = []
    pos = None
    ang = None
    for c in sorted((c for c in cs.commands if c.enabled and c.actor == a.name), key=lambda c: c.step):
        if c.type == 'SET_POS':
            pos = sa1.to_sa(Vector(c.vec), scale)
            keys.append((c.step, pos.copy(), ang, 'CONSTANT'))
        elif c.type == 'SET_ANG':
            ang = tuple(sa1.rad_to_ang(v) for v in c.sa_angles)
            keys.append((c.step, pos, ang, 'CONSTANT'))
        elif c.type == 'MOVE':
            p0 = sa1.to_sa(Vector(c.vec), scale)
            p1 = sa1.to_sa(Vector(c.vec2), scale)
            keys.append((c.step, p0, ang, 'LINEAR'))
            keys.append((c.step + max(1, c.duration), p1, ang, 'CONSTANT'))
            pos = p1
        elif c.type == 'RUN_TO':
            p1 = sa1.to_sa(Vector(c.vec), scale)
            if pos is not None:
                # the player runs there itself; walk it over at about 2 units a step
                steps = max(1, int((p1 - pos).length / 2.0))
                keys.append((c.step, pos, ang, 'LINEAR'))
                keys.append((c.step + steps, p1, ang, 'CONSTANT'))
            pos = p1
        elif c.type == 'TURN_TO':
            ang = (0, sa1.rad_to_ang(c.sa_angles[1]), 0)
            keys.append((c.step, pos, ang, 'CONSTANT'))
    return keys


def animate_stand_ins(context, cs):
    """Move the objects of actors whose movement the script doesn't take
    from Blender (Movement: None) by their Set Position, Move and Run To
    commands, so an imported cutscene plays back."""
    scene = context.scene
    scale = scene.sas.unit_scale
    done = 0
    for a in cs.actors:
        obj = a.object
        if obj is None or a.transform_export != 'NONE':
            continue
        keys = _actor_track(cs, a, scale)
        if not keys:
            continue
        ad = obj.animation_data
        if ad is not None and ad.action is not None and not ad.action.get("sas_preview"):
            continue  # the user's own animation: leave it
        _clear_action(obj)
        loc0 = obj.location.copy()
        rot0 = obj.rotation_euler.copy()
        obj.rotation_mode = 'XYZ'
        prev = None
        for step, pos, ang, interp in keys:
            frame = timeline.step_to_frame(scene, cs, step)
            if pos is not None:
                obj.location = sa1.to_blender(pos, scale)
            else:
                obj.location = loc0
            if ang is not None:
                if a.kind in sa1.PLAYER_KINDS:
                    eul = (0.0, 0.0, sa1.blender_yaw_for_heading(ang[1], a.forward_axis))
                    obj.rotation_euler = eul
                else:
                    m = sa1.task_angles_to_actor_rotation(ang)
                    obj.rotation_euler = m.to_euler('XYZ', prev) if prev is not None else m.to_euler('XYZ')
            else:
                obj.rotation_euler = rot0
            prev = obj.rotation_euler.copy()
            obj.keyframe_insert("location", frame=frame)
            obj.keyframe_insert("rotation_euler", frame=frame)
            compat.set_key_interpolation(obj, frame, interp)
        if obj.animation_data and obj.animation_data.action:
            obj.animation_data.action["sas_preview"] = True
        done += 1
    return done


def setup_scene(scene, cs):
    """30 fps (a step a frame), the game's 640x480 frame, and colors as they are: Blender's AgX greys the game's out."""
    scene.render.fps = sa1.EVENT_STEPS_PER_SECOND
    scene.render.fps_base = 1.0
    scene.render.resolution_x = 640
    scene.render.resolution_y = 480
    compat.plain_colors(scene)
    scene.frame_start = cs.start_frame
    scene.frame_end = int(math.ceil(timeline.step_to_frame(scene, cs, cs.length)))


def talk_states(cs, actor, rig):
    """What an actor's mouth is at in each step, by its Talk and Face commands. rig is what mouth.held gives."""
    orders = []
    for c in cs.commands:
        if c.enabled and c.actor == actor.name:
            if c.type == 'TALK_START':
                orders.append((c.step, 'text', c.mouth or "A"))
            elif c.type == 'TALK_STOP':
                orders.append((c.step, 'stop', None))
            elif c.type == 'FACE' and c.ivalue < rig["shapes"]:
                orders.append((c.step, 'face', (c.ivalue, c.duration)))
    return mouth.play(rig["scripts"], orders, cs.length + 1) if orders else []


def bake_mouths(context, cs):
    """Key the mouths of the actors that talk or have a face picked, unless their shape keys have the user's own keys."""
    scene, done = context.scene, 0
    for a in cs.actors:
        obj = a.object
        rig = mouth.held(obj)
        if not rig["heads"]:
            continue
        talkers = mouth.talkers(obj)
        actions = [o.data.shape_keys.animation_data.action for o in talkers
                   if o.data.shape_keys.animation_data and o.data.shape_keys.animation_data.action]
        if any(not act.get("sas_preview") for act in actions):
            continue
        for o in talkers:
            _clear_action(o.data.shape_keys)
        states = talk_states(cs, a, rig)
        if not states:
            if actions:
                mouth.show(obj, None)
            continue
        frames = [timeline.step_to_frame(scene, cs, s) for s in range(len(states))]

        def bag(keys, name):
            action, out = build.action_on(keys, 'KEY', name)
            action["sas_preview"] = True
            return out
        mouth.bake(obj, states, frames, "Talk", bag)
        done += 1
    return done


def build_preview(context, cs, camera=True, motions=True, stand_ins=True, sounds=True):
    report = {}
    if stand_ins:
        report["stand_ins"] = animate_stand_ins(context, cs)
    presence.lay(context.scene, cs)
    if motions:
        report["strips"] = build_motion_strips(context, cs)
        report["mouths"] = bake_mouths(context, cs)
    if camera and (cs.camera_source == 'NONE' or any(c.type.startswith("CAMERA") for c in cs.commands)):
        bake_event_camera(context, cs, None)
        report["camera"] = True
    if sounds:
        from . import sounds as sounds_mod
        report["sounds"] = sounds_mod.lay(context, cs)
    tag_dirty()
    return report


def register():
    global _handle
    if _handle is None:
        _handle = bpy.types.SpaceView3D.draw_handler_add(draw_overlay, (), 'WINDOW', 'POST_PIXEL')


def unregister():
    global _handle
    if _handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handle, 'WINDOW')
        _handle = None
