# SPDX-License-Identifier: GPL-3.0-or-later
"""Sonic Adventure Studio (SAS)

Make Sonic Adventure (SA1) cutscenes in Blender and play your levels:
collidable objects with SA1 surface types, a play mode that runs the game
itself from your disc in the viewport, and cutscenes that export as SA1 event scripts in the style of the
SA1 decompilation. Works with Sonic Adventure Blender I/O when it is
installed, and on its own when it isn't.
"""

bl_info = {
    "name": "Sonic Adventure Studio",
    "author": "SAS Contributors",
    "version": (0, 5, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > SAS",
    "description": "SA1 cutscenes, collision surfaces and play mode",
    "category": "Animation",
}

import bpy
from bpy.props import StringProperty

from . import scene_props
from .collision import ops as collision_ops
from .collision import overlay as collision_overlay
from .collision import props as collision_props
from .cutscene import builder as cutscene_builder
from .cutscene import faces as cutscene_faces
from .cutscene import live_ops as cutscene_live
from .cutscene import motions as cutscene_motions
from .cutscene import ops as cutscene_ops
from .cutscene import preview as cutscene_preview
from .cutscene import props as cutscene_props
from .disc import ops as disc_ops
from .game import cpu
from .play import ops as play_ops
from .play import props as play_props
from .play import solid as play_solid
from .ui import panels


class SAS_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    gdi_path: StringProperty(
        name="Game Disc",
        description="Your Sonic Adventure disc image (.gdi, with its tracks beside it): where play mode's game, characters, textures and animations come from. SAS only reads it",
        subtype='FILE_PATH',
        default="",
    )
    decomp_path: StringProperty(
        name="SA1 Decompilation",
        description="Folder of the Sonic Adventure decompilation (with events/ in it): where event scripts import from and export to",
        subtype='DIR_PATH',
        default="",
    )

    def draw(self, context):
        layout = self.layout
        row = layout.row(align=True)
        row.prop(self, "gdi_path")
        row.operator("sas.disc_select", text="", icon='FILEBROWSER')
        text, icon = disc_ops.status_line(context)
        layout.label(text=text, icon=icon)
        layout.prop(self, "decomp_path")
        layout.operator("sas.manual", icon='HELP')
        layout.label(text="Optional: event scripts, and where each event keeps its own models and motions.", icon='INFO')


def addon_prefs(context=None):
    ctx = context or bpy.context
    addon = ctx.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


# property groups first (the scene settings point at the others), then
# operators, then UI and the viewport overlays
MODULES = (
    collision_props,
    play_props,
    cutscene_props,
    scene_props,
    cutscene_motions,
    collision_ops,
    disc_ops,
    play_ops,
    play_solid,
    cutscene_ops,
    cutscene_live,
    cutscene_builder,
    cutscene_faces,
    panels,
    collision_overlay,
    cutscene_preview,
)


def register():
    bpy.utils.register_class(SAS_AddonPreferences)
    for m in MODULES:
        m.register()


def unregister():
    for m in reversed(MODULES):
        m.unregister()
    bpy.utils.unregister_class(SAS_AddonPreferences)
    cpu.unload()
