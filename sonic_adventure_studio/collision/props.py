# SPDX-License-Identifier: GPL-3.0-or-later
"""Collision attributes on objects and surface tags on materials."""

import bpy
from bpy.props import (
    BoolProperty,
    BoolVectorProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
)

from ..core import sa1

FLAG_COUNT = len(sa1.SURFACE_FLAGS)


def _surface_items(include_inherit):
    items = []
    if include_inherit:
        items.append(('INHERIT', "Object Default", "Use the object's default surface", 'OBJECT_DATA', 0))
    for i, (key, label, desc, flags, _color, icon) in enumerate(sa1.SURFACE_TYPES):
        names = ", ".join(sa1.flags_to_names(flags)) or "no collision"
        items.append((key, label, "%s (%s)" % (desc, names), icon, i + 1))
    return items


SURFACE_ITEMS = _surface_items(False)
SURFACE_ITEMS_INHERIT = _surface_items(True)

ROLE_ITEMS = (
    ('GEOMETRY', "Geometry", "Level geometry: stand on it, run into it", 'MESH_DATA', 0),
    ('DEATH_ZONE', "Death Zone", "Being inside its bounds sends the player back to the last checkpoint", 'GHOST_DISABLED', 1),
    ('TRIGGER', "Trigger", "Touching its bounds fires a cutscene or a message", 'LIGHT_AREA', 2),
    ('SPRING', "Spring", "The game's spring: launches the player along the object's local +Z", 'FORCE_HARMONIC', 3),
    ('DASH_PANEL', "Dash Panel", "The game's dash panel: sends the player along the object's local +Y", 'FORWARD', 4),
    ('RING', "Ring", "One of the game's rings", 'MESH_TORUS', 5),
    ('HOMING_TARGET', "Homing Target", "One of the game's floating item boxes, which Sonic's homing attack aims at", 'PIVOT_CURSOR', 6),
    ('PLAYER_START', "Player Start", "Where play mode starts, facing local +Y", 'ARMATURE_DATA', 7),
    ('CHECKPOINT', "Checkpoint", "The game's checkpoint: passing it saves where the player comes back", 'BOOKMARKS', 8),
)

MOTION_ITEMS = (
    ('STATIC', "Static", "Never moves: built once when play starts", 'PINNED', 0),
    ('MOVING', "Moving", "Moves, turns or scales as a whole: platforms carry the player", 'ANIM', 1),
    ('DEFORMING', "Deforming", "Changes shape (modifiers, shape keys, rigs): rebuilt every step", 'MOD_SIMPLEDEFORM', 2),
)


SIDE_ITEMS = (
    ('AUTO', "Automatic", "The outside of closed meshes, and both sides of open ones such as planes"),
    ('FRONT', "Front", "Only the side faces point to, as SA1's own levels are"),
    ('BOTH', "Both", "Both sides of every face"),
)


def flags_from_vector(vector):
    bits = 0
    for i, flag in enumerate(sa1.SURFACE_FLAGS):
        if vector[i]:
            bits |= flag.bit
    return bits


def vector_from_flags(bits):
    return [bool(bits & flag.bit) for flag in sa1.SURFACE_FLAGS]


def _tag_overlay(_self, _context):
    from . import overlay
    overlay.mark_dirty()


def _collidable_update(self, context):
    _tag_overlay(self, context)
    scene = context.scene if context else None
    if scene is not None and getattr(scene, "sas", None) and scene.sas.saio_auto_sync:
        from ..core import saio_bridge
        obj = self.id_data
        if isinstance(obj, bpy.types.Object):
            saio_bridge.push_object(obj)


class SAS_MaterialProps(bpy.types.PropertyGroup):
    """Surface tag of a material: what faces using it are in SA1."""

    surface: EnumProperty(
        name="Surface",
        description="Surface type of faces using this material on collidable objects",
        items=SURFACE_ITEMS_INHERIT,
        default='INHERIT',
        update=_tag_overlay,
    )
    custom_flags: BoolVectorProperty(
        name="Custom Flags",
        description="SA1 surface flags used when the surface is Custom Flags",
        size=FLAG_COUNT,
        default=vector_from_flags(sa1.WORLD_SOLID),
        update=_tag_overlay,
    )

    def flags(self, fallback=sa1.WORLD_SOLID):
        if self.surface == 'INHERIT':
            return None
        if self.surface == 'CUSTOM':
            return flags_from_vector(self.custom_flags)
        return sa1.surface_type_flags(self.surface)


class SAS_ObjectProps(bpy.types.PropertyGroup):
    """SAS attributes of an object: collision, gameplay role, cutscene trigger."""

    collidable: BoolProperty(
        name="Collidable",
        description=(
            "The player collides with this object in play mode, and it exports "
            "as an SA1 collision land entry"
        ),
        default=False,
        update=_collidable_update,
    )
    role: EnumProperty(
        name="Role",
        description="What this object does in play mode",
        items=ROLE_ITEMS,
        default='GEOMETRY',
        update=_tag_overlay,
    )
    default_surface: EnumProperty(
        name="Default Surface",
        description="Surface for faces with no material, or materials left at Object Default",
        items=SURFACE_ITEMS,
        default='DEFAULT',
        update=_collidable_update,
    )
    custom_flags: BoolVectorProperty(
        name="Object Custom Flags",
        description="SA1 surface flags used when the default surface is Custom Flags",
        size=FLAG_COUNT,
        default=vector_from_flags(sa1.WORLD_SOLID),
        update=_collidable_update,
    )
    use_material_tags: BoolProperty(
        name="Use Material Tags",
        description="Let each material's surface tag decide the flags of its faces",
        default=True,
        update=_collidable_update,
    )
    use_extra_flags: BoolProperty(
        name="Add Flags",
        description="Add these flags to every face of the object",
        default=False,
        update=_collidable_update,
    )
    extra_flags: BoolVectorProperty(
        name="Extra Flags",
        size=FLAG_COUNT,
        default=[False] * FLAG_COUNT,
        update=_collidable_update,
    )
    motion: EnumProperty(
        name="Motion",
        description="How this collision moves while playing",
        items=MOTION_ITEMS,
        default='STATIC',
        update=_collidable_update,
    )
    solid_sides: EnumProperty(
        name="Solid Sides",
        description="Which sides of faces collide",
        items=SIDE_ITEMS,
        default='AUTO',
    )
    visible_in_game: BoolProperty(
        name="Visible In Game",
        description="SA1 draws this land entry (LAND_DRAWN). Off for invisible collision",
        default=True,
        update=_collidable_update,
    )

    # --- role parameters ---
    trigger_cutscene: StringProperty(
        name="Cutscene",
        description="Cutscene to play when the player touches this trigger",
        default="",
    )
    trigger_message: StringProperty(
        name="Message",
        description="Text shown on screen when the player touches this trigger",
        default="",
    )
    trigger_once: BoolProperty(
        name="Once",
        description="Fire only the first time it is touched",
        default=True,
    )
    spring_power: FloatProperty(
        name="Power",
        description="Launch speed in SA units per step (the game's plain spring: 5)",
        default=6.0, min=0.0, soft_max=20.0,
    )
    spring_lock_steps: IntProperty(
        name="No Control",
        description="Steps the player cannot steer after launching",
        default=30, min=0, soft_max=180,
    )
    dash_speed: FloatProperty(
        name="Speed",
        description="Speed the dash panel sets, in SA units per step",
        default=8.0, min=0.0, soft_max=20.0,
    )
    start_character: EnumProperty(
        name="Character",
        description="Character play mode starts with at this start",
        items=[('SCENE', "Scene Setting", "Use the character chosen in the Play panel")] + sa1.PLAYER_ENUM_ITEMS,
        default='SCENE',
    )

    def base_flags(self):
        if self.default_surface == 'CUSTOM':
            return flags_from_vector(self.custom_flags)
        return sa1.surface_type_flags(self.default_surface)

    def added_flags(self):
        bits = flags_from_vector(self.extra_flags) if self.use_extra_flags else 0
        if self.motion != 'STATIC':
            bits |= sa1.WORLD_MOVES
        return bits


def face_surface(obj, mat, flags):
    """The surface type to show for faces that collide with these flags.

    Grass, stone, metal and wood are all the same flag to the game: what tells them apart is the tag."""
    key = 'INHERIT'
    if mat is not None and obj.sas.use_material_tags:
        key = mat.sas_surface.surface
    if key == 'INHERIT':
        key = obj.sas.default_surface
    if key != 'CUSTOM' and sa1.surface_type_flags(key) | obj.sas.added_flags() == flags:
        return key
    return sa1.surface_type_for_flags(flags)


def object_face_flags(obj, material):
    """SA1 flags for a face of a collidable object using a material."""
    props = obj.sas
    flags = None
    if props.use_material_tags and material is not None:
        msp = getattr(material, "sas_surface", None)
        if msp is not None:
            flags = msp.flags()
    if flags is None:
        flags = props.base_flags()
    if flags == 0:
        return 0
    return flags | props.added_flags()


classes = (
    SAS_MaterialProps,
    SAS_ObjectProps,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Material.sas_surface = bpy.props.PointerProperty(type=SAS_MaterialProps)
    bpy.types.Object.sas = bpy.props.PointerProperty(type=SAS_ObjectProps)


def unregister():
    del bpy.types.Object.sas
    del bpy.types.Material.sas_surface
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
