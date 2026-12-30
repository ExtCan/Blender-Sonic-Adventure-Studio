# SPDX-License-Identifier: GPL-3.0-or-later
"""Picking the faces of a cutscene's characters.

A pick is a Face command: the exported script and the game's own run in
Blender have the game's mouth code ease the head into that face and hold it.
"""

import bpy
from bpy.props import IntProperty

from ..disc import faces, mouth
from . import builder, preview, timeline
from .motions import _performer
from .props import MOUTH_TYPES

_items = {}  # object name -> its faces as a menu: Blender needs their strings kept


def items(obj):
    """A character's faces, as an EnumProperty's items. A face's number is its shape's."""
    head = faces.head_of(obj) if obj is not None and obj.type == 'ARMATURE' else None
    if head is None:
        # a model from elsewhere: the game still has these for the character
        return _items.setdefault("*", [(str(n), name, about, 0, n) for n, (name, about) in faces.NAMES.items()])
    pictures, names = faces.icons(head), faces.names_of(obj)
    out = []
    for n in faces.shapes_of(head):
        name, about = names.get(n, ("Face %d" % n, ""))
        out.append((str(n), name, about, pictures.get(n, 0), n))
    _items[obj.name] = out
    return out


def actor_of(context, obj):
    """(cutscene, its actor that an object is), or Nones."""
    cs = preview.active_cutscene(context.scene)
    actor = next((a for a in cs.actors if a.object == obj), None) if cs is not None and obj is not None else None
    return (cs, actor) if actor is not None else (None, None)


def orders(cs, actor):
    """An actor's commands that its mouth follows, in their order."""
    return sorted((c for c in cs.commands if c.enabled and c.actor == actor.name and c.type in MOUTH_TYPES), key=lambda c: c.step)


def order_at(cs, actor, step):
    """The one it follows at a step, or None."""
    return next((c for c in reversed(orders(cs, actor)) if c.step <= step), None)


def step_now(context, cs):
    return max(0, int(round(preview.current_step(context.scene, cs))))


def shown(context, obj):
    """The number of the face an object has at the current frame, or None when it talks or has its still head on."""
    cs, actor = actor_of(context, obj)
    if actor is not None:
        c = order_at(cs, actor, step_now(context, cs))
        return c.ivalue if c is not None and c.type == 'FACE' else None
    head = faces.head_of(obj)
    if head is None or not mouth.is_talking(obj):
        return None
    blocks = head.data.shape_keys.key_blocks
    at = {n: blocks[mouth.shape_name(n)].value for n in faces.shapes_of(head)[1:]}
    most = max(at, key=at.get, default=0)
    return most if at.get(most, 0.0) >= 0.5 else 0


def put(context, obj, shape, ease):
    """Give an object a face from the current frame on. Returns what to say of it."""
    cs, actor = actor_of(context, obj)
    if actor is None:
        mouth.show(obj, (shape, shape, 0.0))
        return "%s isn't in the cutscene: key the face to keep it" % obj.name
    step = step_now(context, cs)
    here = [c for c in orders(cs, actor) if c.step == step]
    if here and here[-1].type == 'FACE':
        here[-1].ivalue, here[-1].duration = shape, ease
    else:
        cs.active_command = builder.insert(cs, 'FACE', step, actor=actor.name, ivalue=shape, duration=ease)
    when = "from step %d" % step + (", all there at %d" % (step + ease) if ease else "")
    return shown_now(context, cs, obj, "%s: %s %s" % (actor.name, faces.name_of(obj, shape), when))


def shown_now(context, cs, obj, text):
    """Lay the mouths out anew. Returns text, or why it can't be seen."""
    preview.bake_mouths(context, cs)
    preview.tag_dirty()
    for o in mouth.talkers(obj):
        ad = o.data.shape_keys.animation_data
        if ad is not None and ad.action is not None and not ad.action.get("sas_preview"):
            return text + ". The game shows it, but here the face has keys of your own"
    return text


class _Faced:
    @classmethod
    def poll(cls, context):
        obj = _performer(context)
        if obj is None or obj.type != 'ARMATURE' or not mouth.held(obj)["heads"]:
            cls.poll_message_set("Select a character with a talking head")
            return False
        return True


class SAS_OT_face_pick(_Faced, bpy.types.Operator):
    """Give the character this face from the current frame on"""

    bl_idname = "sas.face_pick"
    bl_label = "Pick Face"
    bl_options = {'REGISTER', 'UNDO'}

    shape: IntProperty(name="Face", min=0, max=mouth.LONGEST, options={'SKIP_SAVE'})
    ease: IntProperty(name="Ease", description="Steps (1/30 s) it takes to go to the face. 0: at once", default=-1, min=-1, max=126,
                      options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, props):
        obj = _performer(context)
        name, about = faces.names_of(obj).get(props.shape, ("Face %d" % props.shape, ""))
        return "%s. %s, from the current frame on" % (name, about or "Give the character this face")

    def execute(self, context):
        obj = _performer(context)
        if self.shape not in faces.shapes_of(faces.head_of(obj)):
            self.report({'ERROR'}, "%s has no face %d" % (obj.name, self.shape))
            return {'CANCELLED'}
        self.report({'INFO'}, put(context, obj, self.shape, obj.sas_motion.face_ease if self.ease < 0 else self.ease))
        return {'FINISHED'}


class SAS_OT_face_relax(_Faced, bpy.types.Operator):
    """Have the character go back to its usual face from the current frame on"""

    bl_idname = "sas.face_relax"
    bl_label = "Back To Normal"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = _performer(context)
        cs, actor = actor_of(context, obj)
        if actor is None:
            mouth.show(obj, None)
            return {'FINISHED'}
        step, ease = step_now(context, cs), obj.sas_motion.face_ease
        put(context, obj, 0, ease)
        after = next((c for c in orders(cs, actor) if c.step > step), None)
        if after is None or after.step > step + ease:
            active = cs.active_command
            builder.insert(cs, 'TALK_STOP', step + ease, actor=actor.name)
            cs.active_command = active
        self.report({'INFO'}, shown_now(context, cs, obj, "%s: its usual face from step %d" % (actor.name, step + ease)))
        return {'FINISHED'}


class SAS_OT_face_remove(_Faced, bpy.types.Operator):
    """Remove the face the character has at the current frame"""

    bl_idname = "sas.face_remove"
    bl_label = "Remove Face"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and shown(context, _performer(context)) is not None

    def execute(self, context):
        obj = _performer(context)
        cs, actor = actor_of(context, obj)
        if actor is None:
            mouth.show(obj, None)
            return {'FINISHED'}
        gone = order_at(cs, actor, step_now(context, cs))
        cs.commands.remove(next(i for i, c in enumerate(cs.commands) if c == gone))
        cs.active_command = min(cs.active_command, len(cs.commands) - 1)
        shown_now(context, cs, obj, "")
        return {'FINISHED'}


class SAS_OT_face_go(_Faced, bpy.types.Operator):
    """Go to where the character gets this face"""

    bl_idname = "sas.face_go"
    bl_label = "Go To Face"

    step: IntProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        cs, actor = actor_of(context, _performer(context))
        if actor is None:
            return {'CANCELLED'}
        timeline.set_step(context.scene, cs, self.step)
        found = next((i for i, c in enumerate(cs.commands) if c.type == 'FACE' and c.actor == actor.name and c.step == self.step), None)
        if found is not None:
            cs.active_command = found
        return {'FINISHED'}


classes = (SAS_OT_face_pick, SAS_OT_face_relax, SAS_OT_face_remove, SAS_OT_face_go)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    _items.clear()
    faces.unregister()
