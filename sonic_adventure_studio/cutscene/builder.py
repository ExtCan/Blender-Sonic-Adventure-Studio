# SPDX-License-Identifier: GPL-3.0-or-later
"""Tools that put a cutscene together: its cast, its shots, what they say and how that sounds."""

import math

import bpy
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty
from mathutils import Matrix

from ..core import sa1
from ..disc import characters, mouth
from ..disc import ops as disc_ops
from ..disc.gdi import DiscError
from . import live, motions, presence, preview, sounds, timeline
from .ops import _NeedsCutscene, _current_step, _unique_actor_name, get_cutscene
from .props import MOUTH_TYPES

FAILURES = (DiscError, *live.FAILURES)
#: whom the level's own player can be. The others only join them
LEADS = tuple(k for k, _label, _tip in sa1.PLAYER_ENUM_ITEMS)
#: reading time of a line without a voice, in steps
SHORTEST_LINE, STEPS_A_LETTER = 45, 2.0
GAP = 8


class _NeedsDisc(_NeedsCutscene):
    @classmethod
    def poll(cls, context):
        if not super().poll(context):
            return False
        if not disc_ops.disc_path(context):
            cls.poll_message_set("Choose your Sonic Adventure .gdi first")
            return False
        return True


def insert(cs, kind, step, **values):
    """A command in its place in the list. Returns its place."""
    c = cs.commands.add()
    c.type, c.step = kind, step
    for name, value in values.items():
        setattr(c, name, value)
    i = len(cs.commands) - 1
    while i > 0 and cs.commands[i - 1].step > step:
        cs.commands.move(i, i - 1)
        i -= 1
    return i


def _held_face(cs, actor, step):
    """The Face command an actor's face is by at a step, or None."""
    own = sorted((c for c in cs.commands if c.enabled and c.actor == actor and c.type in MOUTH_TYPES and c.step <= step),
                 key=lambda c: c.step)
    return own[-1] if own and own[-1].type == 'FACE' else None


def go_to(context, cs, step):
    timeline.set_step(context.scene, cs, step)


# --------------------------------------------------------------------------
# The cast
# --------------------------------------------------------------------------

class SAS_OT_cutscene_cast(_NeedsDisc, bpy.types.Operator):
    """Put one of the game's characters in the cutscene, at the 3D cursor, with its model and motions from your disc"""

    bl_idname = "sas.cutscene_cast"
    bl_label = "Add Character"
    bl_options = {'REGISTER', 'UNDO'}

    character: EnumProperty(name="Character", items=sa1.CHARACTER_ENUM_ITEMS, default='SONIC')

    def execute(self, context):
        cs, scene = get_cutscene(context), context.scene
        try:
            arm = model_of(context, cs, self.character)
        except FAILURES as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        arm.location = scene.cursor.location
        i = next((i for i, a in enumerate(cs.actors) if a.kind == 'PLAYER' and a.object is None), None)
        lead = i is not None
        if self.character not in LEADS or i is None:
            i = len(cs.actors)
            cs.actors.add()
        a = cs.actors[i]
        a.name = ""
        a.name = _unique_actor_name(cs, self.character.lower())
        a.object, a.character = arm, self.character
        a.forward_axis, a.transform_export = '-X', 'START'
        used = {b.player_index for b in cs.actors if b != a and b.kind in sa1.PLAYER_KINDS}
        first = self.character in LEADS and (lead or not any(b.kind == 'PLAYER' for b in cs.actors if b != a))
        a.kind = 'PLAYER' if first else 'NEW_PLAYER'
        a.player_index = 0 if first else next(n for n in range(8) if n not in used and n)
        a.shadow = 0.0 if first else 1.0
        make_active(context, cs, i)
        self.report({'INFO'}, "%s is in the cutscene as %s" % (arm.name, a.name))
        return {'FINISHED'}


class SAS_OT_cutscene_go_super(_NeedsDisc, bpy.types.Operator):
    """Have the game turn this Sonic into Super Sonic at the current frame, as its last story does. Super Sonic joins the cast as an actor of his own, with his own motions, who is that player from there on"""

    bl_idname = "sas.cutscene_go_super"
    bl_label = "Turn Super Here"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not super().poll(context):
            return False
        a = sonic_of(get_cutscene(context))
        if a is None or a.object is None:
            cls.poll_message_set("Pick a Sonic who is a player in the list")
            return False
        return True

    def execute(self, context):
        cs, scene = get_cutscene(context), context.scene
        step = _current_step(context, cs)
        sonic = sonic_of(cs)
        if not sonic.spawn_step + 1 < step < cs.length:
            self.report({'ERROR'}, "Go to a frame after he appears and before the end. To have him super from the start, "
                                   "add Super Sonic instead")
            return {'CANCELLED'}
        n = sonic.player_index
        i = next((i for i, a in enumerate(cs.actors) if a.kind == 'SUPER' and a.player_index == n), None)
        if i is None:
            place = sonic.object.matrix_world.copy()
            try:
                arm = model_of(context, cs, 'SUPER_SONIC')
            except FAILURES as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            arm.location = place.translation
            arm.rotation_mode = 'XYZ'
            arm.rotation_euler = place.to_euler('XYZ')
            i = len(cs.actors)
            a = cs.actors.add()
            a.name = _unique_actor_name(cs, "super_sonic")
            a.object, a.character = arm, 'SUPER_SONIC'
            a.forward_axis, a.transform_export, a.shadow = '-X', 'START', 0.0
            a.player_index = n
            a.kind = 'SUPER'
        cs.actors[i].spawn_step = step
        make_active(context, cs, i)
        self.report({'INFO'}, "%s turns super at step %d" % (cs.actors[i].object.name, step))
        return {'FINISHED'}


def sonic_of(cs):
    """The active actor if he can turn super, or whom the active super form was, or None."""
    a = cs.actors[cs.active_actor] if 0 <= cs.active_actor < len(cs.actors) else None
    if a is not None and a.kind == 'SUPER':
        a = next((b for b in cs.actors if b.kind in ('PLAYER', 'NEW_PLAYER') and b.player_index == a.player_index), None)
    return a if a is not None and a.kind in ('PLAYER', 'NEW_PLAYER') and a.character == 'SONIC' else None


def model_of(context, cs, character):
    """A model of a character's that isn't in the cast yet: one in the scene, or one from the disc."""
    cast = {a.object for a in cs.actors if a.object is not None}
    arm = next((o for o in context.scene.objects if o.type == 'ARMATURE' and o.get("sas_character") == character
                and o not in cast and o.children), None)
    if arm is None:
        arm, _char = characters.load(context, disc_ops.get_library(context), character, context.scene.sas.unit_scale)
    return arm


def make_active(context, cs, i):
    arm = cs.actors[i].object
    cs.active_actor = i
    for o in context.selected_objects:
        o.select_set(False)
    arm.select_set(True)
    context.view_layer.objects.active = arm
    motions.update_all(context.scene)
    presence.lay(context.scene, cs)


# --------------------------------------------------------------------------
# Shots
# --------------------------------------------------------------------------

def shots(scene, cs):
    """The markers that cut to a camera, in order."""
    return sorted((m for m in scene.timeline_markers if m.camera is not None), key=lambda m: m.frame)


def shot_at(scene, cs, frame):
    """The marker whose shot is on at a frame, or None."""
    on = None
    for m in shots(scene, cs):
        if m.frame <= frame:
            on = m
    return on


def view_camera(context):
    """(matrix, tangent of half the horizontal view) of what the 3D view shows, or None without one."""
    area = context.area if context.area is not None and context.area.type == 'VIEW_3D' else next(
        (a for a in context.screen.areas if a.type == 'VIEW_3D'), None) if context.screen is not None else None
    if area is None:
        return None
    space = area.spaces.active
    rv3d = space.region_3d
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    camera = context.scene.camera
    if rv3d.view_perspective == 'CAMERA' and camera is not None and camera.type == 'CAMERA':
        return camera.matrix_world.copy(), math.tan(sa1.horizontal_fov(camera.data, context.scene) * 0.5)
    # Blender's lens is for the longer side of the view. the shot is as high as what one sees
    high = min(1.0, region.height / region.width) if region is not None and region.width else 0.75
    return rv3d.view_matrix.inverted(), 36.0 / space.lens * high * 4.0 / 3.0


def look_through(context):
    for area in context.screen.areas if context.screen is not None else ():
        if area.type == 'VIEW_3D':
            area.spaces.active.region_3d.view_perspective = 'CAMERA'
            break


def _set_view(scene, camera, found):
    matrix, tangent = found
    camera.matrix_world = Matrix.LocRotScale(matrix.translation, matrix.to_quaternion(), None)
    camera.data.sensor_fit = 'HORIZONTAL'
    camera.data.lens = sa1.lens_for_horizontal_fov(camera.data, scene, 2.0 * math.atan(tangent))


def _key_view(camera, frame):
    camera.keyframe_insert("location", frame=frame)
    camera.keyframe_insert({'QUATERNION': "rotation_quaternion", 'AXIS_ANGLE': "rotation_axis_angle"}.get(
        camera.rotation_mode, "rotation_euler"), frame=frame)
    camera.data.keyframe_insert("lens", frame=frame)


class SAS_OT_cutscene_shot_add(_NeedsCutscene, bpy.types.Operator):
    """Start a new shot at the current frame, from where you are looking: a camera of its own and a marker that cuts to it"""

    bl_idname = "sas.cutscene_shot_add"
    bl_label = "New Shot From View"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        cs, scene = get_cutscene(context), context.scene
        found = view_camera(context)
        if found is None:
            self.report({'WARNING'}, "Open a 3D view to take the shot from")
            return {'CANCELLED'}
        number = len(shots(scene, cs)) + 1
        frame = scene.frame_current
        same = next((m for m in scene.timeline_markers if m.frame == frame and m.camera is not None), None)
        name = "%s Shot %d" % (cs.event_name().upper(), number)
        camera = bpy.data.objects.new(name, bpy.data.cameras.new(name))
        coll = characters.collection_for(scene, "SAS Shots")
        coll.objects.link(camera)
        camera.data.clip_end = 10000.0 * scene.sas.unit_scale
        _set_view(scene, camera, found)
        if same is not None:
            same.camera = camera  # the shot that began here gives way
        else:
            scene.timeline_markers.new("Shot %d" % number, frame=frame).camera = camera
        scene.camera = camera
        cs.camera_source = 'MARKERS'
        look_through(context)
        preview.tag_dirty()
        self.report({'INFO'}, "%s from frame %d. Move on in time, look elsewhere and Key Shot to have it travel" % (name, frame))
        return {'FINISHED'}


class SAS_OT_cutscene_shot_key(_NeedsCutscene, bpy.types.Operator):
    """Have the shot's camera be where you are looking from at the current frame, and key it: it travels there from its key before"""

    bl_idname = "sas.cutscene_shot_key"
    bl_label = "Key Shot From View"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        cam = context.scene.camera
        return super().poll(context) and cam is not None and cam.type == 'CAMERA'

    def execute(self, context):
        cs, scene = get_cutscene(context), context.scene
        found = view_camera(context)
        m = shot_at(scene, cs, scene.frame_current)
        camera = m.camera if m is not None else scene.camera
        if found is None or camera is None or camera.type != 'CAMERA':
            return {'CANCELLED'}
        if m is not None and m.frame < scene.frame_current and camera.animation_data is None:
            _key_view(camera, m.frame)  # where it was from the shot's start
        _set_view(scene, camera, found)
        _key_view(camera, scene.frame_current)
        scene.camera = camera
        look_through(context)
        preview.tag_dirty()
        return {'FINISHED'}


class SAS_OT_cutscene_shot_go(_NeedsCutscene, bpy.types.Operator):
    """Go to this shot's first frame and look through its camera"""

    bl_idname = "sas.cutscene_shot_go"
    bl_label = "Go To Shot"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    marker: StringProperty()
    frame: IntProperty()

    def execute(self, context):
        scene = context.scene
        scene.frame_set(self.frame)
        m = next((m for m in scene.timeline_markers if m.name == self.marker and m.frame == self.frame), None)
        if m is not None and m.camera is not None:
            scene.camera = m.camera
            look_through(context)
        return {'FINISHED'}


class SAS_OT_cutscene_shot_remove(_NeedsCutscene, bpy.types.Operator):
    """Take this shot out: its marker, and its camera when SAS made it for no other shot"""

    bl_idname = "sas.cutscene_shot_remove"
    bl_label = "Remove Shot"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    marker: StringProperty()
    frame: IntProperty()

    def execute(self, context):
        scene = context.scene
        m = next((m for m in scene.timeline_markers if m.name == self.marker and m.frame == self.frame), None)
        if m is None:
            return {'CANCELLED'}
        camera = m.camera
        scene.timeline_markers.remove(m)
        if camera is not None and any(c.name.split(".")[0] == "SAS Shots" for c in camera.users_collection) and \
                not any(o.camera == camera for o in scene.timeline_markers):
            left = shots(scene, None)
            if scene.camera == camera:
                scene.camera = left[0].camera if left else None
            bpy.data.objects.remove(camera)
        preview.tag_dirty()
        return {'FINISHED'}


# --------------------------------------------------------------------------
# What they say
# --------------------------------------------------------------------------

def steps_of(samples, rate):
    return int(math.ceil(len(samples) / rate / sounds.STEP))


def shapes_of(cs, speaker):
    a = cs.actor(speaker) if speaker else None
    rig = mouth.held(a.object) if a is not None else {"shapes": 0}
    return rig["shapes"] or 20


def add_line(context, cs, library, step, speaker="", number=-1, texts=None, typed="", align='LEFT', letters=None):
    """Have an actor say something: voice, text and mouth, from a step on. Returns the step it is over.

    texts are the bytes of a text of the disc's in each language, typed one of the user's."""
    found = sounds.voice(library, number, cs.voice_language) if number >= 0 else None
    has_text = bool(typed or texts and any(texts))
    if found is not None:
        length = steps_of(*found)
    else:
        shown = typed or next((sa1.read_message(t.decode(e, "replace"))[1] for t, e in zip(texts or (), sa1.TEXT_ENCODINGS) if t), "")
        length = max(SHORTEST_LINE, int(len(shown) * STEPS_A_LETTER))
    talks = speaker and cs.actor(speaker) is not None
    if talks and letters is None:
        letters = sounds.letters(library, *found, shapes_of(cs, speaker)) if found is not None else "CDE"
    active = None
    if number >= 0:
        active = insert(cs, 'VOICE', step, ivalue=number)
    if has_text:
        active = insert(cs, 'MESSAGE', step, duration=length + GAP // 2)
        c = cs.commands[active]
        if texts:
            c.fill_texts(texts)
        else:
            for language in sa1.TEXT_LANGUAGES:
                setattr(c, "text_" + language, typed)
            c.align = align
    if talks:
        held = _held_face(cs, speaker, step)
        insert(cs, 'TALK_START', step, actor=speaker, mouth=letters or "A")
        if held is None:
            insert(cs, 'TALK_STOP', step + length, actor=speaker)
        else:  # the face it had before the line comes back
            insert(cs, 'FACE', step + length, actor=speaker, ivalue=held.ivalue, duration=held.duration)
    if active is not None:
        cs.active_command = active
    over = step + length + GAP
    if over > cs.length:
        cs.length = over
        context.scene.frame_end = max(context.scene.frame_end, int(math.ceil(timeline.step_to_frame(context.scene, cs, over))))
    return over


def _finish(context, cs, library, over, move_on):
    first = [c for c in cs.commands if c.type == 'VOICE' and c.sound is None]
    sounds.fetch(library, cs, first)
    sounds.lay(context, cs)
    preview.bake_mouths(context, cs)
    if move_on:
        go_to(context, cs, over)
    preview.tag_dirty()


def _default_speaker(cs):
    if 0 <= cs.active_actor < len(cs.actors):
        return cs.actors[cs.active_actor].name
    return cs.actors[0].name if len(cs.actors) else ""


class SAS_OT_cutscene_say(_NeedsDisc, bpy.types.Operator):
    """Have an actor say something at the current frame: a text, one of the disc's voices, and a mouth that moves to it"""

    bl_idname = "sas.cutscene_say"
    bl_label = "Say"
    bl_options = {'REGISTER', 'UNDO'}

    speaker: StringProperty(name="Who", description="The actor whose mouth moves. Empty: nobody's")
    text: StringProperty(name="Text", description="What the screen shows. Type \\n for a new line. Empty: no text", default="")
    align: EnumProperty(name="Align", items=sa1.MESSAGE_ALIGN_ITEMS, default='BLOCK')
    number: IntProperty(name="Voice", description="Number of a voice on your disc, -1 for none", default=-1, min=-1, max=9999)
    move_on: BoolProperty(name="Go On After It", description="Move the timeline to the end of the line, for the next", default=True)

    def invoke(self, context, _event):
        cs = get_cutscene(context)
        if cs.actor(self.speaker) is None:
            self.speaker = _default_speaker(cs)
        return context.window_manager.invoke_props_dialog(self, width=440)

    def draw(self, context):
        cs = get_cutscene(context)
        col = self.layout.column()
        col.prop_search(self, "speaker", cs, "actors", icon='USER')
        col.prop(self, "text")
        col.prop(self, "align")
        row = col.row(align=True)
        row.prop(self, "number")
        if self.number >= 0:
            row.operator("sas.cutscene_hear", text="", icon='PLAY').number = self.number
        col.prop(self, "move_on")

    def execute(self, context):
        cs = get_cutscene(context)
        if not self.text and self.number < 0:
            self.report({'WARNING'}, "Write a text or choose a voice")
            return {'CANCELLED'}
        try:
            library = disc_ops.get_library(context)
            if self.number >= 0 and library.voice_seconds(self.number, cs.voice_language) is None:
                self.report({'ERROR'}, "Your disc has no voice %d" % self.number)
                return {'CANCELLED'}
            over = add_line(context, cs, library, _current_step(context, cs), self.speaker, self.number,
                            typed=self.text, align=self.align)
            _finish(context, cs, library, over, self.move_on)
        except FAILURES as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


_line_items = []


def _lines(_self, context):
    """The game's lines for a search: kept, as Blender doesn't hold on to the words."""
    if not _line_items:
        try:
            lines = disc_ops.get_library(context).lines()
        except FAILURES:
            return []
        for line in lines:
            text = line.texts[1] or next((t for t in line.texts if t), None)
            words = sa1.read_message(text.decode("latin-1"))[1].replace("\\n", " ") if text else "(no text)"
            _line_items.append((str(line.voice), "%s   [%d, %s]" % (words[:90], line.voice, line.event), "", 'NONE', line.voice))
    return _line_items


class SAS_OT_cutscene_say_line(_NeedsDisc, bpy.types.Operator):
    """Search everything that is said in the game's own events, and have the active actor say it here, with the game's voice, text and mouth"""

    bl_idname = "sas.cutscene_say_line"
    bl_label = "Find A Line"
    bl_options = {'REGISTER', 'UNDO'}
    bl_property = "line"

    line: EnumProperty(name="Line", items=_lines)
    replace: BoolProperty(name="Only The Voice", description="Give the active Voice command this voice", default=False,
                          options={'SKIP_SAVE'})

    def invoke(self, context, _event):
        if not _lines(self, context):
            self.report({'WARNING'}, "SAS doesn't know the lines of this disc's release yet")
            return {'CANCELLED'}
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        cs = get_cutscene(context)
        try:
            library = disc_ops.get_library(context)
            line = next(x for x in library.lines() if x.voice == int(self.line))
            if self.replace and 0 <= cs.active_command < len(cs.commands) and cs.commands[cs.active_command].type == 'VOICE':
                cs.commands[cs.active_command].ivalue = line.voice
                sounds.fetch(library, cs, [cs.commands[cs.active_command]])
                sounds.lay(context, cs)
                return {'FINISHED'}
            speaker = _default_speaker(cs)
            over = add_line(context, cs, library, _current_step(context, cs), speaker, line.voice, texts=line.texts,
                            letters=line.mouth or None)
            _finish(context, cs, library, over, True)
        except FAILURES as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class SAS_OT_cutscene_fit_mouth(_NeedsDisc, bpy.types.Operator):
    """Write the letters of this Talk command so that the mouth moves as the voice does: the voice at the same step, or the last before it"""

    bl_idname = "sas.cutscene_fit_mouth"
    bl_label = "Fit To Voice"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not super().poll(context):
            return False
        cs = get_cutscene(context)
        return 0 <= cs.active_command < len(cs.commands) and cs.commands[cs.active_command].type == 'TALK_START'

    def execute(self, context):
        cs = get_cutscene(context)
        talk = cs.commands[cs.active_command]
        voices = [c for c in cs.commands if c.type == 'VOICE' and c.enabled and c.step <= talk.step + 5]
        if not voices:
            self.report({'WARNING'}, "No voice starts at step %d or before" % talk.step)
            return {'CANCELLED'}
        line = max(voices, key=lambda c: c.step)
        try:
            library = disc_ops.get_library(context)
            found = sounds.voice(library, line.ivalue, cs.voice_language)
            if found is None:
                self.report({'ERROR'}, "Your disc has no voice %d" % line.ivalue)
                return {'CANCELLED'}
            samples, rate = found
            late = max(0, talk.step - line.step)
            samples = samples[int(late * sounds.STEP * rate):]
            if not len(samples):
                self.report({'WARNING'}, "Voice %d is over by step %d" % (line.ivalue, talk.step))
                return {'CANCELLED'}
            talk.mouth = sounds.letters(library, samples, rate, shapes_of(cs, talk.actor))
        except FAILURES as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        preview.bake_mouths(context, cs)
        return {'FINISHED'}


# --------------------------------------------------------------------------
# Hearing it
# --------------------------------------------------------------------------

class SAS_OT_cutscene_hear(_NeedsDisc, bpy.types.Operator):
    """Hear it from your disc. Again to stop"""

    bl_idname = "sas.cutscene_hear"
    bl_label = "Hear"
    bl_options = {'INTERNAL'}

    number: IntProperty(default=-1, options={'SKIP_SAVE'})  # of a voice. -1: what the active command plays

    def execute(self, context):
        if sounds.is_playing():
            sounds.stop()
            return {'FINISHED'}
        cs = get_cutscene(context)
        c = cs.commands[cs.active_command] if self.number < 0 and 0 <= cs.active_command < len(cs.commands) else None
        if self.number < 0 and (c is None or c.type not in sounds.KINDS):
            return {'CANCELLED'}
        context.window.cursor_set('WAIT') if context.window is not None else None
        try:
            library = disc_ops.get_library(context)
            if c is None or c.type == 'VOICE':
                found = sounds.voice(library, self.number if c is None else c.ivalue, cs.voice_language)
            elif c.type == 'MUSIC':
                found = sounds.music(library, c.music, 60.0)
            else:
                effect = sounds._effect_of(c)
                found = sounds.effects(library, cs.sound_bank, [effect])[effect]
            if found is None:
                self.report({'WARNING'}, "Your disc has no such sound" if c is None or c.type in ('VOICE', 'MUSIC') else
                            "The game makes no sound for that number%s" % ("" if cs.sound_bank else ". Its event may need a Sound Bank"))
                return {'CANCELLED'}
            sounds.listen(*found)
        except FAILURES as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        except Exception as exc:  # pylint: disable=broad-except  # aud's own errors have no common class
            self.report({'ERROR'}, "Can't play sound here: %s" % exc)
            return {'CANCELLED'}
        finally:
            context.window.cursor_set('DEFAULT') if context.window is not None else None
        return {'FINISHED'}


class SAS_OT_cutscene_sounds(_NeedsDisc, bpy.types.Operator):
    """Put the cutscene's voices, music and sound effects from your disc on the timeline, to hear in Blender and to render. A sound you chose yourself stays"""

    bl_idname = "sas.cutscene_sounds"
    bl_label = "Get Sounds From Disc"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        cs = get_cutscene(context)
        try:
            missing = sounds.fetch(disc_ops.get_library(context), cs, [c for c in cs.commands if c.enabled])
        except FAILURES as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        n = sounds.lay(context, cs)
        if missing:
            self.report({'WARNING'}, "Not on your disc: " + ", ".join(missing[:6]))
        self.report({'INFO'}, "%d sounds on the timeline" % n)
        return {'FINISHED'}


classes = (
    SAS_OT_cutscene_cast,
    SAS_OT_cutscene_go_super,
    SAS_OT_cutscene_shot_add,
    SAS_OT_cutscene_shot_key,
    SAS_OT_cutscene_shot_go,
    SAS_OT_cutscene_shot_remove,
    SAS_OT_cutscene_say,
    SAS_OT_cutscene_say_line,
    SAS_OT_cutscene_fit_mouth,
    SAS_OT_cutscene_hear,
    SAS_OT_cutscene_sounds,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    sounds.stop()
    _line_items.clear()
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
