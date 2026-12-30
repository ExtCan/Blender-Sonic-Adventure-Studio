# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene settings of Sonic Adventure Studio: scene.sas."""

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
)

from .cutscene.props import SAS_Cutscene
from .play.props import SAS_PlaySettings


def _overlay(_self, _context):
    from .collision import overlay
    overlay.mark_dirty()


def _cutscene_changed(_self, _context):
    from .cutscene import preview
    preview.tag_dirty()


class SAS_SceneProps(bpy.types.PropertyGroup):
    unit_scale: FloatProperty(
        name="Blender Units per SA Unit",
        description=(
            "Size of one SA1 unit in Blender units. Sonic Adventure I/O imports at 1, "
            "so keep 1 to line up with its levels and models"
        ),
        default=1.0, min=0.0001, soft_max=10.0,
    )
    use_saio_flags: BoolProperty(
        name="Use SAIO Collision Flags",
        description=(
            "Objects SAS doesn't mark collidable still collide when Sonic Adventure I/O's "
            "land entry flags make them solid or water"
        ),
        default=True,
        update=_overlay,
    )
    saio_auto_sync: BoolProperty(
        name="Keep SAIO In Sync",
        description="Write SAIO's land entry flags whenever SAS collision settings change",
        default=False,
    )
    collide_hidden: BoolProperty(
        name="Collide With Hidden",
        description="Hidden collidable objects still collide in play mode (invisible walls)",
        default=True,
    )
    use_kill_height: BoolProperty(
        name="Kill Plane",
        description="Falling below this height, or 300 units below the lowest collision, sends the player back as a death zone does",
        default=True,
    )
    kill_height: FloatProperty(
        name="Kill Height",
        description="In SA units, along SA's y (Blender's Z)",
        default=-2000.0,
    )
    show_surfaces: BoolProperty(
        name="Show Surfaces",
        description="Tint collidable faces in the viewport by their SA1 surface type",
        default=True,
        update=_overlay,
    )
    surface_alpha: FloatProperty(
        name="Tint",
        description="How strong the surface tint is",
        default=0.35, min=0.0, max=1.0,
        update=_overlay,
    )
    play: PointerProperty(type=SAS_PlaySettings)
    cutscenes: CollectionProperty(type=SAS_Cutscene)
    active_cutscene: IntProperty(default=0, update=_cutscene_changed)


classes = (SAS_SceneProps,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sas = PointerProperty(type=SAS_SceneProps)


def unregister():
    del bpy.types.Scene.sas
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
