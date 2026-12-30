# SPDX-License-Identifier: GPL-3.0-or-later
"""Small helpers that hide API differences between Blender 4.2 and 5.x."""

import bpy

BLENDER = bpy.app.version


def action_fcurves(id_data):
    """All F-Curves of the action assigned to an ID (object, camera data...).

    Blender 4.4 added slotted actions and 5.0 removed Action.fcurves, so look
    the curves up through the assigned slot's channelbag when we can.
    """
    anim = getattr(id_data, "animation_data", None)
    if anim is None or anim.action is None:
        return []
    action = anim.action
    slot = getattr(anim, "action_slot", None)
    if slot is not None:
        try:
            from bpy_extras import anim_utils
            bag = anim_utils.action_get_channelbag_for_slot(action, slot)
            return list(bag.fcurves) if bag is not None else []
        except (ImportError, AttributeError):
            pass
    fcurves = getattr(action, "fcurves", None)
    return list(fcurves) if fcurves is not None else []


def keyframe_frames(id_data, data_paths=None):
    """Sorted unique keyframe frames on an ID's action, optionally filtered."""
    frames = set()
    for fc in action_fcurves(id_data):
        if data_paths is not None and fc.data_path not in data_paths:
            continue
        for kp in fc.keyframe_points:
            frames.add(int(round(kp.co.x)))
    return sorted(frames)


def keyframe_interpolation_at(id_data, frame, data_paths=None):
    """(interpolation, easing) of the key at or just before a frame."""
    best = None
    for fc in action_fcurves(id_data):
        if data_paths is not None and fc.data_path not in data_paths:
            continue
        for kp in fc.keyframe_points:
            if kp.co.x <= frame + 0.001:
                if best is None or kp.co.x >= best[0]:
                    best = (kp.co.x, kp.interpolation, kp.easing)
    if best is None:
        return 'LINEAR', 'AUTO'
    return best[1], best[2]


def set_all_interpolation(id_data, interpolation, easing=None, data_paths=None):
    for fc in action_fcurves(id_data):
        if data_paths is not None and fc.data_path not in data_paths:
            continue
        for kp in fc.keyframe_points:
            kp.interpolation = interpolation
            if easing is not None:
                kp.easing = easing


def set_key_interpolation(id_data, frame, interpolation, easing=None, data_paths=None):
    for fc in action_fcurves(id_data):
        if data_paths is not None and fc.data_path not in data_paths:
            continue
        for kp in fc.keyframe_points:
            if abs(kp.co.x - frame) < 0.01:
                kp.interpolation = interpolation
                if easing is not None:
                    kp.easing = easing


def vse_strips(scene, create=False):
    """The top level strips of a scene's sequencer (named 'sequences' pre 5.0)."""
    if scene.sequence_editor is None:
        if not create:
            return None
        scene.sequence_editor_create()
    ed = scene.sequence_editor
    strips = getattr(ed, "strips", None)
    if strips is None:
        strips = getattr(ed, "sequences", None)
    return strips


def apply_action_pose(obj, action, frame):
    """Pose an armature from an action at a frame, without assigning it."""
    pose = getattr(obj, "pose", None)
    if pose is None or action is None:
        return False
    try:
        slot = None
        slots = getattr(action, "slots", None)
        if slots:
            for s in slots:
                if getattr(s, "target_id_type", 'OBJECT') == 'OBJECT':
                    slot = s
                    break
        if slot is not None:
            pose.apply_pose_from_action(action, evaluation_time=frame, action_slot=slot)
        else:
            pose.apply_pose_from_action(action, evaluation_time=frame)
        return True
    except TypeError:
        try:
            pose.apply_pose_from_action(action, evaluation_time=frame)
            return True
        except Exception:  # pylint: disable=broad-except
            return False
    except Exception:  # pylint: disable=broad-except
        return False


def action_frame_range(action):
    try:
        start, end = action.frame_range
        return float(start), float(end)
    except Exception:  # pylint: disable=broad-except
        return 0.0, 1.0


def tag_redraw_all_3d(context=None):
    wm = bpy.context.window_manager if context is None else context.window_manager
    for window in wm.windows:
        for area in window.screen.areas:
            if area.type in {'VIEW_3D', 'SEQUENCE_EDITOR', 'DOPESHEET_EDITOR', 'TIMELINE'}:
                area.tag_redraw()


def plain_colors(scene):
    """Show and render the scene's colors as they are. False where the color setup isn't Blender's own."""
    try:
        scene.view_settings.view_transform = 'Standard'
        scene.view_settings.look = 'None'
    except TypeError:
        return False
    return True
