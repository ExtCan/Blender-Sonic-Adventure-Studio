# SPDX-License-Identifier: GPL-3.0-or-later
"""Operators of the cutscene editor."""

import os

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper

from ..core import sa1
from ..disc import characters
from ..disc import ops as disc_ops
from ..disc.gdi import DiscError
from . import compile as compile_mod
from . import export_c, export_json, import_c, presence, preview, timeline
from .props import ACTOR_TYPES, COMMAND_ITEMS, MOUTH_TYPES, STEPS_VERSION


def get_cutscene(context):
    return preview.active_cutscene(context.scene)


class _NeedsCutscene:
    @classmethod
    def poll(cls, context):
        return get_cutscene(context) is not None


def _prefs(context):
    from .. import addon_prefs
    return addon_prefs(context)


# --------------------------------------------------------------------------
# Cutscenes
# --------------------------------------------------------------------------

class SAS_OT_cutscene_add(bpy.types.Operator):
    """Add a cutscene to the scene"""

    bl_idname = "sas.cutscene_add"
    bl_label = "Add Cutscene"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        sas = context.scene.sas
        used = {c.event_id for c in sas.cutscenes}
        cs = sas.cutscenes.add()
        cs.made_with = STEPS_VERSION
        eid = 0x0100
        while eid in used:
            eid += 1
        cs.event_id = eid
        cs.name = "Cutscene %s" % cs.event_name().upper()
        cs.start_frame = context.scene.frame_start
        cs.camera_object = context.scene.camera
        a = cs.actors.add()
        a.name = "sonic"
        a.kind = 'PLAYER'
        a.transform_export = 'START'
        a.shadow = 0.0
        a.object = characters.find('SONIC', context.scene)
        sas.active_cutscene = len(sas.cutscenes) - 1
        return {'FINISHED'}


class SAS_OT_cutscene_remove(_NeedsCutscene, bpy.types.Operator):
    """Remove the active cutscene"""

    bl_idname = "sas.cutscene_remove"
    bl_label = "Remove Cutscene"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        sas = context.scene.sas
        sas.cutscenes.remove(sas.active_cutscene)
        sas.active_cutscene = max(0, min(sas.active_cutscene, len(sas.cutscenes) - 1))
        return {'FINISHED'}


class SAS_OT_cutscene_setup_scene(_NeedsCutscene, bpy.types.Operator):
    """Set the scene to 30 fps (one frame a step), SA1's 640x480 frame and the Standard view transform, which shows colors as the game does, and the frame range to the cutscene"""

    bl_idname = "sas.cutscene_setup_scene"
    bl_label = "Set Up Scene For Cutscene"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        preview.setup_scene(context.scene, get_cutscene(context))
        return {'FINISHED'}


class SAS_OT_cutscene_fit_range(_NeedsCutscene, bpy.types.Operator):
    """Set the scene frame range to the cutscene's"""

    bl_idname = "sas.cutscene_fit_range"
    bl_label = "Frame Range From Cutscene"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        cs = get_cutscene(context)
        a, b = timeline.frame_range(context.scene, cs)
        context.scene.frame_start, context.scene.frame_end = a, b
        return {'FINISHED'}


class SAS_OT_cutscene_length_from_range(_NeedsCutscene, bpy.types.Operator):
    """Set the cutscene's start and length from the scene frame range"""

    bl_idname = "sas.cutscene_length_from_range"
    bl_label = "Length From Frame Range"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        cs = get_cutscene(context)
        scene = context.scene
        cs.start_frame = scene.frame_start
        cs.length = max(1, timeline.frame_to_step(scene, cs, scene.frame_end))
        return {'FINISHED'}


class SAS_OT_cutscene_bind_camera(_NeedsCutscene, bpy.types.Operator):
    """Cut to the active camera at the current frame: a timeline marker bound to it"""

    bl_idname = "sas.cutscene_bind_camera"
    bl_label = "Cut To Camera Here"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'CAMERA'

    def execute(self, context):
        scene = context.scene
        cam = context.active_object
        frame = scene.frame_current
        for m in scene.timeline_markers:
            if m.frame == frame:
                m.camera = cam
                break
        else:
            m = scene.timeline_markers.new(cam.name, frame=frame)
            m.camera = cam
        scene.camera = cam
        cs = get_cutscene(context)
        if cs is not None:
            cs.camera_source = 'MARKERS'
        return {'FINISHED'}


# --------------------------------------------------------------------------
# List helpers
# --------------------------------------------------------------------------

LISTS = {
    "actors": "active_actor",
    "commands": "active_command",
    "textures": "active_texture",
}


class SAS_OT_cutscene_list_op(_NeedsCutscene, bpy.types.Operator):
    """Add, remove, copy or move an item of a cutscene list"""

    bl_idname = "sas.cutscene_list_op"
    bl_label = "Cutscene List"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    list: EnumProperty(items=[(k, k.title(), "") for k in LISTS])
    action: EnumProperty(items=(
        ('ADD', "Add", ""),
        ('REMOVE', "Remove", ""),
        ('COPY', "Copy", ""),
        ('UP', "Move Up", ""),
        ('DOWN', "Move Down", ""),
    ))

    @classmethod
    def description(cls, context, props):
        return "%s %s" % ({'ADD': "Add", 'REMOVE': "Remove the active", 'COPY': "Copy the active",
                           'UP': "Move up the active", 'DOWN': "Move down the active"}[props.action],
                          props.list[:-1])

    def execute(self, context):
        cs = get_cutscene(context)
        coll = getattr(cs, self.list)
        index_name = LISTS[self.list]
        i = getattr(cs, index_name)
        n = len(coll)
        if self.action == 'ADD':
            item = coll.add()
            if self.list == "actors":
                item.name = _unique_actor_name(cs, "actor")
                obj = context.active_object
                if obj is not None and not any(a.object == obj for a in cs.actors):
                    item.object = obj
                    item.name = _unique_actor_name(cs, sa1.c_identifier(obj.name.lower(), "actor"))
            elif self.list == "commands":
                item.step = _current_step(context, cs)
            setattr(cs, index_name, len(coll) - 1)
        elif n == 0 or not (0 <= i < n):
            return {'CANCELLED'}
        elif self.action == 'REMOVE':
            coll.remove(i)
            setattr(cs, index_name, max(0, min(i, len(coll) - 1)))
            presence.lay(context.scene, cs)
        elif self.action == 'COPY':
            src = coll[i]
            dst = coll.add()
            for prop in src.bl_rna.properties:
                if prop.is_readonly or prop.identifier == "rna_type":
                    continue
                try:
                    setattr(dst, prop.identifier, getattr(src, prop.identifier))
                except (TypeError, AttributeError):
                    pass
            if self.list == "actors":
                dst.name = _unique_actor_name(cs, src.name)
            coll.move(len(coll) - 1, i + 1)
            setattr(cs, index_name, i + 1)
        elif self.action == 'UP' and i > 0:
            coll.move(i, i - 1)
            setattr(cs, index_name, i - 1)
        elif self.action == 'DOWN' and i < n - 1:
            coll.move(i, i + 1)
            setattr(cs, index_name, i + 1)
        preview.tag_dirty()
        return {'FINISHED'}


def _unique_actor_name(cs, base):
    names = {a.name for a in cs.actors}
    if base not in names:
        return base
    i = 1
    while "%s_%d" % (base, i) in names:
        i += 1
    return "%s_%d" % (base, i)


def _current_step(context, cs):
    return max(0, timeline.frame_to_step(context.scene, cs, context.scene.frame_current))


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def fill_command(context, cs, cmd):
    """Fill a new command from what's selected: the scene camera for camera
    commands, the actor's object for actor commands."""
    scene = context.scene
    scale = scene.sas.unit_scale
    t = cmd.type
    if cs.actors and not cmd.actor and t in ACTOR_TYPES | {'CAMERA_LOOK_ACTOR', 'CAMERA_FOLLOW'}:
        i = min(max(cs.active_actor, 0), len(cs.actors) - 1)
        cmd.actor = cs.actors[i].name
    actor = cs.actor(cmd.actor) if cmd.actor else None
    cam = scene.camera
    if t in ('CAMERA_POS', 'CAMERA_ANG', 'CAMERA_FOV') and cam is not None and cam.type == 'CAMERA':
        pos, ang = sa1.camera_matrix_to_sa(cam.matrix_world, scale)
        cmd.vec = sa1.to_blender(pos, scale)
        cmd.sa_angles = [sa1.ang_to_rad(a) for a in ang]
        cmd.fov = sa1.horizontal_fov(cam.data, scene)
    elif t in ('CAMERA_LOOK_AT', 'LOOK_AT'):
        target = context.active_object
        if target is not None and (actor is None or target != actor.object) and target != cam:
            cmd.vec = target.matrix_world.translation
        else:
            cmd.vec = scene.cursor.location
    elif t in ('SET_POS', 'RUN_TO', 'MOVE') and actor is not None and actor.object is not None:
        cmd.vec = actor.object.matrix_world.translation
        cmd.vec2 = actor.object.matrix_world.translation
    elif t in ('SET_ANG', 'TURN_TO') and actor is not None and actor.object is not None:
        from .compile import actor_angles
        cmd.sa_angles = [sa1.ang_to_rad(a) for a in actor_angles(actor, actor.object.matrix_world)]
    elif t == 'MESSAGE':
        cmd.duration = 0
        cmd.text_english = "..."
    elif t == 'FADE':
        cmd.duration = 15
    elif t == 'PLAY_ACTION' and actor is not None and actor.object is not None:
        ad = actor.object.animation_data
        if ad is not None and ad.action is not None:
            cmd.action = ad.action
        cmd.flags_repeat = True
    if t in ('CAMERA_POS', 'CAMERA_ANG', 'CAMERA_LOOK_AT', 'CAMERA_LOOK_ACTOR', 'MOVE', 'CAMERA_FOV'):
        cmd.duration = cmd.duration or (30 if t != 'CAMERA_FOV' else 1)


class SAS_OT_cutscene_command_add(_NeedsCutscene, bpy.types.Operator):
    """Add a command at the current frame, filled from the scene camera or the active actor"""

    bl_idname = "sas.cutscene_command_add"
    bl_label = "Add Command"
    bl_options = {'REGISTER', 'UNDO'}
    bl_property = "type"

    type: EnumProperty(name="Command", items=COMMAND_ITEMS)

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        cs = get_cutscene(context)
        cmd = cs.commands.add()
        cmd.type = self.type
        cmd.step = _current_step(context, cs)
        fill_command(context, cs, cmd)
        if cmd.type == 'FACE':
            cmd.duration = 5
        # keep the list in step order
        i = len(cs.commands) - 1
        while i > 0 and cs.commands[i - 1].step > cmd.step:
            cs.commands.move(i, i - 1)
            i -= 1
        cs.active_command = i
        if self.type in MOUTH_TYPES:
            preview.bake_mouths(context, cs)
        preview.tag_dirty()
        return {'FINISHED'}


class SAS_OT_cutscene_command_capture(_NeedsCutscene, bpy.types.Operator):
    """Set the active command's point or angles again, from the scene camera, the actor or the 3D cursor"""

    bl_idname = "sas.cutscene_command_capture"
    bl_label = "Capture From Scene"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        cs = get_cutscene(context)
        if not (0 <= cs.active_command < len(cs.commands)):
            return {'CANCELLED'}
        fill_command(context, cs, cs.commands[cs.active_command])
        preview.tag_dirty()
        return {'FINISHED'}


class SAS_OT_cutscene_command_retime(_NeedsCutscene, bpy.types.Operator):
    """Move the active command to the current frame"""

    bl_idname = "sas.cutscene_command_retime"
    bl_label = "Move To Current Frame"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        cs = get_cutscene(context)
        if not (0 <= cs.active_command < len(cs.commands)):
            return {'CANCELLED'}
        cs.commands[cs.active_command].step = _current_step(context, cs)
        return {'FINISHED'}


class SAS_OT_cutscene_jump(_NeedsCutscene, bpy.types.Operator):
    """Go to the frame of the active command"""

    bl_idname = "sas.cutscene_jump"
    bl_label = "Go To Command"

    def execute(self, context):
        cs = get_cutscene(context)
        if not (0 <= cs.active_command < len(cs.commands)):
            return {'CANCELLED'}
        timeline.set_step(context.scene, cs, cs.commands[cs.active_command].step)
        return {'FINISHED'}


class SAS_OT_cutscene_sort(_NeedsCutscene, bpy.types.Operator):
    """Sort the commands by step (commands of one step keep their order)"""

    bl_idname = "sas.cutscene_sort"
    bl_label = "Sort Commands"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        timeline.sort_commands(get_cutscene(context))
        return {'FINISHED'}


# --------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------

class SAS_OT_cutscene_preview(_NeedsCutscene, bpy.types.Operator):
    """Show the commands on Blender's own timeline: the event camera, motions, mouths, what moves the actors, and the disc's sounds"""

    bl_idname = "sas.cutscene_preview"
    bl_label = "Build Preview"
    bl_options = {'REGISTER', 'UNDO'}

    camera: BoolProperty(name="Event Camera", default=True)
    motions: BoolProperty(name="Motions", default=True)
    stand_ins: BoolProperty(name="Stand-ins", default=True)
    sounds: BoolProperty(name="Sounds", default=True)

    def execute(self, context):
        cs = get_cutscene(context)
        if self.sounds and disc_ops.disc_path(context):
            from . import live, sounds
            try:
                missing = sounds.fetch(disc_ops.get_library(context), cs, [c for c in cs.commands if c.enabled])
                if missing:
                    self.report({'WARNING'}, "Not on your disc: " + ", ".join(missing[:6]))
            except (DiscError, *live.FAILURES) as exc:
                self.report({'WARNING'}, "No sounds: %s" % exc)
        rep = preview.build_preview(context, cs, self.camera, self.motions, self.stand_ins, self.sounds)
        bits = []
        if rep.get("camera"):
            bits.append("event camera")
        if rep.get("strips"):
            bits.append("%d motion strips" % rep["strips"])
        if rep.get("mouths"):
            bits.append("%d talking" % rep["mouths"])
        if rep.get("stand_ins"):
            bits.append("%d stand-ins" % rep["stand_ins"])
        if rep.get("sounds"):
            bits.append("%d sounds" % rep["sounds"])
        self.report({'INFO'}, "Preview: " + (", ".join(bits) or "nothing to build"))
        return {'FINISHED'}


# --------------------------------------------------------------------------
# Export / import
# --------------------------------------------------------------------------

def _compile(self, context, cs):
    compiled = compile_mod.compile_cutscene(context, cs)
    for w in compiled.warnings[:8] + compiled.needs:
        self.report({'WARNING'}, w)
    return compiled


class SAS_OT_cutscene_export_c(_NeedsCutscene, bpy.types.Operator):
    """Write the cutscene as an SA1 event module (script.c, script.h, head.c) into an events folder"""

    bl_idname = "sas.cutscene_export_c"
    bl_label = "Export Event Script"
    bl_options = {'REGISTER'}

    directory: StringProperty(subtype='DIR_PATH')
    backup: BoolProperty(name="Back Up", description="Keep a script.c SAS didn't write as script.c.sas-backup",
                         default=True)

    def invoke(self, context, event):
        prefs = _prefs(context)
        if prefs is not None and prefs.decomp_path:
            ev = os.path.join(bpy.path.abspath(prefs.decomp_path), "events")
            if os.path.isdir(ev):
                self.directory = ev + os.sep
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        cs = get_cutscene(context)
        if not self.directory:
            self.report({'ERROR'}, "Choose a folder")
            return {'CANCELLED'}
        compiled = _compile(self, context, cs)
        files = export_c.write_event(compiled, bpy.path.abspath(self.directory), self.backup)
        self.report({'INFO'}, "Wrote %s (%d ops, %d warnings)" % (os.path.dirname(files[0]), len(compiled.ops),
                                                                  len(compiled.warnings)))
        return {'FINISHED'}


class SAS_OT_cutscene_export_text(_NeedsCutscene, bpy.types.Operator):
    """Write the event script into a text block to read it in Blender's text editor"""

    bl_idname = "sas.cutscene_export_text"
    bl_label = "Script To Text Editor"
    bl_options = {'REGISTER'}

    def execute(self, context):
        cs = get_cutscene(context)
        compiled = _compile(self, context, cs)
        name = "%s_script.c" % compiled.event
        text = bpy.data.texts.get(name) or bpy.data.texts.new(name)
        text.from_string(export_c.script_text(compiled))
        for area in context.screen.areas if context.screen else ():
            if area.type == 'TEXT_EDITOR':
                area.spaces.active.text = text
                break
        self.report({'INFO'}, "Script in text block %s" % name)
        return {'FINISHED'}


class SAS_OT_cutscene_export_json(_NeedsCutscene, bpy.types.Operator, ExportHelper):
    """Save the cutscene as JSON, with its compiled step-by-step script"""

    bl_idname = "sas.cutscene_export_json"
    bl_label = "Save Cutscene JSON"
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={'HIDDEN'})
    with_compiled: BoolProperty(name="Include Compiled Script", default=True)

    def execute(self, context):
        cs = get_cutscene(context)
        compiled = _compile(self, context, cs) if self.with_compiled else None
        export_json.save(self.filepath, cs, compiled)
        self.report({'INFO'}, "Saved %s" % self.filepath)
        return {'FINISHED'}


class SAS_OT_cutscene_import_json(bpy.types.Operator, ImportHelper):
    """Load a cutscene saved as JSON"""

    bl_idname = "sas.cutscene_import_json"
    bl_label = "Load Cutscene JSON"
    bl_options = {'REGISTER', 'UNDO'}
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={'HIDDEN'})

    def execute(self, context):
        try:
            cs, missing = export_json.load(self.filepath, context.scene)
        except (ValueError, OSError, KeyError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        context.scene.sas.active_cutscene = len(context.scene.sas.cutscenes) - 1
        if missing:
            self.report({'WARNING'}, "Not in this file: " + ", ".join(missing[:6]))
        return {'FINISHED'}


class SAS_OT_cutscene_import_c(bpy.types.Operator, ImportHelper):
    """Read an SA1 event script (events/evXXXX/script.c) into a new cutscene"""

    bl_idname = "sas.cutscene_import_c"
    bl_label = "Import Event Script"
    bl_options = {'REGISTER', 'UNDO'}
    filename_ext = ".c"
    filter_glob: StringProperty(default="*.c", options={'HIDDEN'})
    region: EnumProperty(
        name="Version",
        items=(('us', "International", "Read the version built for the US and Europe"),
               ('jp', "Japanese", "Read the version built for Japan")),
        default='us')
    objects: BoolProperty(name="Stand-in Objects", description="Make an empty for each actor", default=True)
    disc_models: BoolProperty(
        name="Models From Disc",
        description="Give the actors their models and motions from the game disc chosen in the SAS panel",
        default=True)
    build_preview: BoolProperty(name="Build Preview", default=True)

    def invoke(self, context, event):
        prefs = _prefs(context)
        if prefs is not None and prefs.decomp_path and not self.filepath:
            ev = os.path.join(bpy.path.abspath(prefs.decomp_path), "events")
            if os.path.isdir(ev):
                self.filepath = ev + os.sep
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        try:
            parsed = import_c.parse_script(self.filepath, self.region, self._voice_steps(context))
        except (ValueError, OSError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        cs = import_c.build_cutscene(context, parsed, self.objects)
        cs.source_path = self.filepath
        sas = context.scene.sas
        sas.active_cutscene = len(sas.cutscenes) - 1
        if self.disc_models and self.objects:
            self._load_models(context, cs)
        if self.build_preview:
            preview.build_preview(context, cs)
        for w in parsed.warnings[:5]:
            self.report({'WARNING'}, w)
        self.report({'INFO'}, "%s: %d commands (%d kept as Custom C), %d actors, %d steps" % (
            cs.event_name(), len(cs.commands), parsed.custom, len(cs.actors), cs.length))
        return {'FINISHED'}

    @staticmethod
    def _voice_steps(context):
        """How long the disc's voices are: the script waits for them."""
        from ..disc import gdi
        from ..disc import ops as disc_ops
        try:
            lib = disc_ops.get_library(context)
        except gdi.DiscError:
            return None
        return lambda number: compile_mod.voice_steps(lib, number)

    def _load_models(self, context, cs):
        from ..disc import events, gdi
        from ..disc import ops as disc_ops
        if not disc_ops.disc_path(context):
            return
        prefs = _prefs(context)
        root = events.find_root(self.filepath, bpy.path.abspath(prefs.decomp_path) if prefs and prefs.decomp_path else "")
        try:
            rep = events.load_event(context, cs, disc_ops.get_library(context), root)
        except gdi.DiscError as exc:
            self.report({'WARNING'}, "No models from the disc: %s" % exc)
            return
        self.report({'INFO'}, "%d actors, %d motions from the disc" % (rep["actors"], rep["motions"]))


classes = (
    SAS_OT_cutscene_add,
    SAS_OT_cutscene_remove,
    SAS_OT_cutscene_setup_scene,
    SAS_OT_cutscene_fit_range,
    SAS_OT_cutscene_length_from_range,
    SAS_OT_cutscene_bind_camera,
    SAS_OT_cutscene_list_op,
    SAS_OT_cutscene_command_add,
    SAS_OT_cutscene_command_capture,
    SAS_OT_cutscene_command_retime,
    SAS_OT_cutscene_jump,
    SAS_OT_cutscene_sort,
    SAS_OT_cutscene_preview,
    SAS_OT_cutscene_export_c,
    SAS_OT_cutscene_export_text,
    SAS_OT_cutscene_export_json,
    SAS_OT_cutscene_import_json,
    SAS_OT_cutscene_import_c,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
