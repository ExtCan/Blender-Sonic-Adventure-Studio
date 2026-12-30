# SPDX-License-Identifier: GPL-3.0-or-later
"""Choosing the game disc and loading its characters."""

import os

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from ..core import sa1
from ..game.session import CHARACTERS as PLAYABLE
from . import characters, events, gdi, library

#: what SAS last learned of the disc, for the panel: {"path", "label", "error"}
STATUS = {"path": None, "label": "", "error": ""}


def disc_path(context=None):
    from .. import addon_prefs
    prefs = addon_prefs(context)
    return bpy.path.abspath(prefs.gdi_path) if prefs is not None and prefs.gdi_path else ""


def check(path):
    """Open the disc and note which release it is, or what is wrong."""
    STATUS.update(path=path, label="", error="")
    if not path:
        return None
    try:
        lib = library.open_library(path)
        STATUS["label"] = lib.label
        return lib
    except gdi.DiscError as exc:
        STATUS["error"] = str(exc)
        return None


def get_library(context=None):
    """The chosen disc's Library, or raise DiscError saying what to do."""
    path = disc_path(context)
    if not path:
        raise gdi.DiscError("choose your Sonic Adventure .gdi in the SAS panel first")
    lib = check(path)
    if lib is None:
        raise gdi.DiscError(STATUS["error"])
    return lib


class SAS_OT_disc_select(bpy.types.Operator, ImportHelper):
    """Choose your Sonic Adventure disc image (.gdi). SAS only reads it"""

    bl_idname = "sas.disc_select"
    bl_label = "Choose Game Disc"
    filename_ext = ".gdi"
    filter_glob: StringProperty(default="*.gdi", options={'HIDDEN'})

    def invoke(self, context, event):
        current = disc_path(context)
        if current:
            self.filepath = current
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        from .. import addon_prefs
        prefs = addon_prefs(context)
        if prefs is None:
            self.report({'ERROR'}, "SAS's preferences aren't available")
            return {'CANCELLED'}
        lib = check(self.filepath)
        if lib is None:
            self.report({'ERROR'}, STATUS["error"] or "No file chosen")
            return {'CANCELLED'}
        prefs.gdi_path = self.filepath
        context.preferences.is_dirty = True  # so Blender keeps it, if it is set to save preferences
        self.report({'INFO'}, lib.label)
        return {'FINISHED'}


class SAS_OT_load_character(bpy.types.Operator):
    """Load a character from your disc: model, textures and animations"""

    bl_idname = "sas.load_character"
    bl_label = "Load Character"
    bl_options = {'REGISTER', 'UNDO'}

    character: EnumProperty(name="Character", items=sa1.CHARACTER_ENUM_ITEMS, default='SONIC')

    @classmethod
    def poll(cls, context):
        return bool(disc_path(context))

    def execute(self, context):
        context.window_manager.progress_begin(0, 1)
        try:
            obj, char = characters.load(context, get_library(context), self.character, context.scene.sas.unit_scale)
        except gdi.DiscError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        finally:
            context.window_manager.progress_end()
        obj.location = context.scene.cursor.location
        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        if self.character in PLAYABLE:
            context.scene.sas.play.character = self.character
        self.report({'INFO'}, "%s: %d animations" % (char.label, len(char.actions)))
        return {'FINISHED'}


class SAS_OT_cutscene_load_models(bpy.types.Operator):
    """Give this cutscene's actors their models and motions from your disc"""

    bl_idname = "sas.cutscene_load_models"
    bl_label = "Load Models From Disc"
    bl_options = {'REGISTER', 'UNDO'}

    build_preview: BoolProperty(name="Build Preview", default=True)

    @classmethod
    def poll(cls, context):
        sas = context.scene.sas
        return bool(disc_path(context)) and 0 <= sas.active_cutscene < len(sas.cutscenes)

    def execute(self, context):
        from .. import addon_prefs
        from ..cutscene import preview
        sas = context.scene.sas
        cs = sas.cutscenes[sas.active_cutscene]
        prefs = addon_prefs(context)
        root = events.find_root(cs.source_path, bpy.path.abspath(prefs.decomp_path) if prefs and prefs.decomp_path else "")
        try:
            rep = events.load_event(context, cs, get_library(context), root)
        except gdi.DiscError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if self.build_preview:
            preview.build_preview(context, cs)
        if rep["missing"]:
            self.report({'WARNING'}, "Not found on the disc: " + ", ".join(rep["missing"][:5]) +
                        ("" if rep["event"] else ". Set the decompilation's folder in SAS's preferences to read an event's own motions"))
        self.report({'INFO'}, "%d actors, %d motions from the disc" % (rep["actors"], rep["motions"]))
        return {'FINISHED'}


classes = (
    SAS_OT_disc_select,
    SAS_OT_load_character,
    SAS_OT_cutscene_load_models,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    library.forget()
    STATUS.update(path=None, label="", error="")


def status_line(context):
    """(text, icon) for the panel, without opening the disc to draw."""
    path = disc_path(context)
    if not path:
        return "No disc chosen", 'INFO'
    if STATUS["path"] == path:
        if STATUS["error"]:
            return STATUS["error"], 'ERROR'
        if STATUS["label"]:
            return STATUS["label"], 'CHECKMARK'
    return os.path.basename(path), 'DISC'
