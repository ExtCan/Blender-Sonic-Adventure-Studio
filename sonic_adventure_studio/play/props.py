# SPDX-License-Identifier: GPL-3.0-or-later
"""Play mode settings, stored on the scene."""

import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
)

from ..core import sa1


def _is_start(_self, obj):
    return obj.type == 'EMPTY' or getattr(obj, "sas", None) is not None and obj.sas.role == 'PLAYER_START'


def _upgrade(key):
    name, about = next((u[1], u[4]) for u in sa1.UPGRADES if u[0] == key)
    return BoolProperty(name=name, description=about, default=True)


class SAS_PlaySettings(bpy.types.PropertyGroup):
    character: EnumProperty(
        name="Character",
        description="Who to play as",
        items=sa1.PLAYER_ENUM_ITEMS,
        default='SONIC',
    )
    start_object: PointerProperty(
        name="Start",
        description="Where to start. Empty: the first Player Start object, else the 3D cursor",
        type=bpy.types.Object,
        poll=_is_start,
    )

    # --- what the character has found: sa1.UPGRADES ---
    has_light_shoes: _upgrade("light_shoes")
    has_crystal_ring: _upgrade("crystal_ring")
    has_ancient_light: _upgrade("ancient_light")
    has_jet_anklet: _upgrade("jet_anklet")
    has_rhythm_badge: _upgrade("rhythm_badge")
    has_shovel_claw: _upgrade("shovel_claw")
    has_fighting_gloves: _upgrade("fighting_gloves")
    has_warrior_feather: _upgrade("warrior_feather")
    has_long_hammer: _upgrade("long_hammer")
    has_jet_booster: _upgrade("jet_booster")
    has_laser_blaster: _upgrade("laser_blaster")
    has_life_belt: _upgrade("life_belt")
    has_power_rod: _upgrade("power_rod")

    def upgrade_flags(self, character):
        """The game's event flags for what a character has here."""
        return [u[3] for u in sa1.UPGRADES if u[2] == character and getattr(self, "has_" + u[0])]

    # --- camera ---
    camera_mode: EnumProperty(
        name="Camera",
        items=(
            ('VIEW', "Game (Viewport)", "The viewport follows the game's own camera"),
            ('CAMERA', "Game (Scene Camera)", "The scene's camera follows the game's own camera"),
            ('FREE', "Free", "The view stays yours: turn it as you like, and the stick follows it"),
        ),
        default='VIEW',
    )

    # --- input ---
    use_gamepad: BoolProperty(name="Gamepad", description="Read an Xbox (XInput) controller on Windows", default=True)
    deadzone: FloatProperty(name="Deadzone", default=0.24, min=0.0, max=0.9)

    # --- playing ---
    play_timeline: BoolProperty(
        name="Play Timeline",
        description="Run the scene's animation while playing when it has moving colliders, so animated platforms move",
        default=True,
    )
    time_scale: FloatProperty(name="Time Scale", description="Slow motion below 1", default=1.0, min=0.05, max=4.0)
    show_textures: BoolProperty(
        name="Show Textures",
        description="While playing, a viewport in solid shading shows textures",
        default=True,
    )
    show_hud: BoolProperty(name="HUD", description="Show the game's own HUD", default=True)
    show_effects: BoolProperty(name="Effects", description="Show the game's shadows, sparkles, splashes and other effects",
                               default=True)
    show_help: BoolProperty(name="Help", description="Show the keys, and what the player is doing", default=True)

    # --- sound ---
    use_sound: BoolProperty(name="Sound", description="Play what the game's own sound driver makes of its sound effects, music and voices",
                            default=True)
    music: EnumProperty(
        name="Music",
        description="What plays in the level",
        items=[('NONE', "None", "No music")] + sa1.MUSIC_ENUM_ITEMS,
        default='NONE',
    )
    effects_volume: FloatProperty(name="Effects Volume", default=1.0, min=0.0, max=1.0, subtype='FACTOR')
    music_volume: FloatProperty(name="Music Volume", description="Of music and voices", default=1.0, min=0.0, max=1.0, subtype='FACTOR')
    restore_on_exit: BoolProperty(name="Restore On Exit", description="Put the model back where it was when play mode ends", default=True)

    # --- recording ---
    record_on_start: BoolProperty(name="Record From Start", default=False)
    bake_pose: BoolProperty(name="Bake Pose", description="Keyframe the armature's bones too, not just the object", default=True)
    bake_effects: BoolProperty(
        name="Bake Effects",
        description="Also make objects of what else the game drew: trails, afterimages, shadows, sparkles, rings and so on",
        default=True,
    )
    keyframe_every: IntProperty(name="Key Every", description="Keyframe every N scene frames", default=1, min=1, max=30)


classes = (SAS_PlaySettings,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
