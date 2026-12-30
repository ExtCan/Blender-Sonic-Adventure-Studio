# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional bridge to Sonic Adventure Blender I/O (X-Hax/SonicAdventureBlenderIO).

SAS never needs SAIO. When SAIO is installed, SAS:

* treats SAIO land entries with Solid or Water set as collidable,
* can copy SAS collision attributes into SAIO's land entry flags and back,
* can split a collidable object by surface so each part exports from SAIO
  as its own SA1 land entry with the right flags,
* can switch the scene to SAIO's Landtable scene type.

Only SAIO's Blender properties are touched; SAIO's .NET side is never called.
"""

import bmesh
import bpy

from . import sa1

SAIO_LAND = "saio_land_entry"
SAIO_SCENE = "saio_scene"


def saio_available():
    return hasattr(bpy.types.Object, SAIO_LAND)


def saio_operator_available(idname):
    category, _, name = idname.partition(".")
    ops = getattr(bpy.ops, category, None)
    if ops is None:
        return False
    try:
        getattr(ops, name).get_rna_type()
        return True
    except (AttributeError, KeyError):
        return False


def saio_flags(obj):
    """SA1 flags from an object's SAIO land entry, or None without SAIO."""
    land = getattr(obj, SAIO_LAND, None)
    if land is None:
        return None
    bits = 0
    for flag in sa1.SURFACE_FLAGS:
        if flag.saio and getattr(land, flag.saio, False):
            bits |= flag.bit
    if getattr(land, "sf_visible", False):
        bits |= sa1.LAND_DRAWN
    return bits


def object_flags_if_saio_only(obj):
    """Collision flags SAIO gives an object that SAS itself doesn't mark."""
    sas = getattr(obj, "sas", None)
    if sas is not None and sas.collidable:
        return None
    bits = saio_flags(obj)
    if bits is None or not bits & sa1.WORLD_COLLIDES:
        return None
    return bits & ~sa1.LAND_DRAWN


def _write_saio_flags(obj, bits, visible):
    land = getattr(obj, SAIO_LAND, None)
    if land is None:
        return False
    for flag in sa1.SURFACE_FLAGS:
        if flag.saio and hasattr(land, flag.saio):
            setattr(land, flag.saio, bool(bits & flag.bit))
    if hasattr(land, "sf_visible"):
        land.sf_visible = bool(visible)
    return True


def object_surface_groups(obj):
    """{flags: [material indices]} for every material slot of an object."""
    from ..collision import props as cprops
    groups = {}
    slots = obj.material_slots
    count = max(1, len(slots))
    for i in range(count):
        mat = slots[i].material if i < len(slots) else None
        flags = cprops.object_face_flags(obj, mat)
        groups.setdefault(flags, []).append(i)
    return groups


def push_object(obj):
    """Copy SAS collision attributes into SAIO's land entry of one object.

    Returns (ok, message). An object whose materials give different flags
    gets the union; split it by surface for exact flags.
    """
    if not saio_available():
        return False, "Sonic Adventure I/O is not installed"
    sas = obj.sas
    if not sas.collidable or sas.role != 'GEOMETRY':
        _write_saio_flags(obj, 0, sas.visible_in_game if obj.type == 'MESH' else True)
        return True, "%s: visual only" % obj.name
    groups = object_surface_groups(obj)
    union = 0
    for flags in groups:
        union |= flags
    _write_saio_flags(obj, union, sas.visible_in_game)
    if len([g for g in groups if g]) > 1:
        return True, "%s has %d surfaces: SAIO gets their union. Split by Surface for exact flags" % (
            obj.name, len(groups))
    return True, "%s: %s" % (obj.name, ", ".join(sa1.flags_to_names(union)) or "no collision")


def pull_object(obj):
    """Copy SAIO's land entry flags into SAS attributes."""
    bits = saio_flags(obj)
    if bits is None:
        return False, "Sonic Adventure I/O is not installed"
    from ..collision import props as cprops
    sas = obj.sas
    collide = bits & sa1.WORLD_COLLIDES
    sas.visible_in_game = bool(bits & sa1.LAND_DRAWN)
    clean = bits & ~(sa1.LAND_DRAWN | sa1.WORLD_MOVES)
    if collide:
        key = sa1.surface_type_for_flags(clean)
        sas.default_surface = key
        if key == 'CUSTOM':
            sas.custom_flags = cprops.vector_from_flags(clean)
        sas.motion = 'MOVING' if bits & sa1.WORLD_MOVES else 'STATIC'
        sas.use_material_tags = False
    sas.collidable = bool(collide)
    return True, "%s: %s" % (obj.name, ", ".join(sa1.flags_to_names(bits)) or "visual only")


def split_by_surface(context, obj):
    """Split a mesh into one object per distinct set of surface flags.

    Each part keeps its materials, gets the object's transform, parent and
    collections, and its SAS default surface (and SAIO flags) set to that
    surface. The original object is kept and hidden from collision.
    Returns the new objects.
    """
    if obj.type != 'MESH':
        return []
    groups = object_surface_groups(obj)
    if len(groups) <= 1:
        return []
    from ..collision import props as cprops
    created = []
    for flags, mat_indices in groups.items():
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        keep = set(mat_indices)
        if not obj.material_slots:
            keep = {0}
        doomed = [f for f in bm.faces if f.material_index not in keep]
        bmesh.ops.delete(bm, geom=doomed, context='FACES')
        loose = [v for v in bm.verts if not v.link_faces]
        if loose:
            bmesh.ops.delete(bm, geom=loose, context='VERTS')
        if not bm.faces:
            bm.free()
            continue
        names = sa1.flags_to_names(flags)
        label = sa1.surface_type_for_flags(flags).lower() if flags else "visual"
        mesh = bpy.data.meshes.new("%s_%s" % (obj.data.name, label))
        bm.to_mesh(mesh)
        bm.free()
        for mat in obj.data.materials:
            mesh.materials.append(mat)
        part = bpy.data.objects.new("%s_%s" % (obj.name, label), mesh)
        part.matrix_world = obj.matrix_world.copy()
        part.parent = obj.parent
        if obj.parent is not None:
            part.matrix_parent_inverse = obj.matrix_parent_inverse.copy()
        for coll in obj.users_collection:
            coll.objects.link(part)
        sas = part.sas
        sas.visible_in_game = obj.sas.visible_in_game
        sas.motion = obj.sas.motion
        sas.use_material_tags = False
        sas.use_extra_flags = False
        clean = flags & ~sa1.WORLD_MOVES
        key = sa1.surface_type_for_flags(clean) if clean else 'NONE'
        sas.default_surface = key
        if key == 'CUSTOM':
            sas.custom_flags = cprops.vector_from_flags(clean)
        sas.collidable = bool(flags)
        if saio_available():
            _write_saio_flags(part, flags, obj.sas.visible_in_game)
        part["sas_split_from"] = obj.name
        part["sas_flags"] = ", ".join(names)
        created.append(part)
    if created:
        obj.sas.collidable = False
        obj.hide_set(True)
        obj.hide_render = True
    return created


def set_scene_landtable(scene):
    sp = getattr(scene, SAIO_SCENE, None)
    if sp is None:
        return False
    try:
        sp.scene_type = 'LVL'
        return True
    except TypeError:
        return False
