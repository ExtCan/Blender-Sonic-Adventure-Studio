# SPDX-License-Identifier: GPL-3.0-or-later
"""Operators for collision: marking objects, tagging materials, SAIO sync."""

import bpy
from bpy.props import BoolProperty, EnumProperty

from ..core import saio_bridge, sa1
from . import overlay
from .props import ROLE_ITEMS, SURFACE_ITEMS, SURFACE_ITEMS_INHERIT


def _meshes(context):
    return [o for o in context.selected_objects if o.type in {'MESH', 'CURVE', 'SURFACE', 'META', 'FONT'}]


class SAS_OT_mark_collidable(bpy.types.Operator):
    """Make the selected objects collidable (or not), with a default surface"""

    bl_idname = "sas.mark_collidable"
    bl_label = "Mark Collidable"
    bl_options = {'REGISTER', 'UNDO'}

    collidable: BoolProperty(name="Collidable", default=True)
    set_surface: BoolProperty(name="Set Default Surface", default=False)
    surface: EnumProperty(name="Default Surface", items=SURFACE_ITEMS, default='DEFAULT')

    @classmethod
    def poll(cls, context):
        return bool(_meshes(context))

    def execute(self, context):
        objs = _meshes(context)
        for obj in objs:
            obj.sas.collidable = self.collidable
            if self.collidable:
                obj.sas.role = 'GEOMETRY'
            if self.set_surface:
                obj.sas.default_surface = self.surface
        overlay.mark_dirty()
        self.report({'INFO'}, "%d objects %s" % (len(objs), "collidable" if self.collidable else "not collidable"))
        return {'FINISHED'}


class SAS_OT_set_material_surface(bpy.types.Operator):
    """Tag a material with a surface type: every collidable face using it gets that surface"""

    bl_idname = "sas.set_material_surface"
    bl_label = "Set Material Surface"
    bl_options = {'REGISTER', 'UNDO'}

    surface: EnumProperty(name="Surface", items=SURFACE_ITEMS_INHERIT, default='DEFAULT')
    scope: EnumProperty(
        name="Materials",
        items=(
            ('ACTIVE', "Active Material", "The active material of the active object"),
            ('SELECTED', "All on Selected", "Every material on the selected objects"),
        ),
        default='ACTIVE',
    )

    @classmethod
    def poll(cls, context):
        return context.active_object is not None

    def execute(self, context):
        mats = set()
        if self.scope == 'ACTIVE':
            m = context.active_object.active_material
            if m is not None:
                mats.add(m)
        else:
            for o in context.selected_objects:
                for s in o.material_slots:
                    if s.material is not None:
                        mats.add(s.material)
        if not mats:
            self.report({'WARNING'}, "No material to tag")
            return {'CANCELLED'}
        for m in mats:
            m.sas_surface.surface = self.surface
        overlay.mark_dirty()
        self.report({'INFO'}, "Tagged %d materials" % len(mats))
        return {'FINISHED'}


class SAS_OT_new_surface_material(bpy.types.Operator):
    """Add a material tagged with a surface type, colored like the overlay, to the selected faces or objects"""

    bl_idname = "sas.new_surface_material"
    bl_label = "New Surface Material"
    bl_options = {'REGISTER', 'UNDO'}

    surface: EnumProperty(name="Surface", items=SURFACE_ITEMS, default='GRASS')

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.active_object.type == 'MESH'

    def execute(self, context):
        obj = context.active_object
        label = sa1.SURFACE_TYPE_BY_KEY[self.surface][1]
        name = "SAS %s" % label
        mat = bpy.data.materials.get(name)
        if mat is None:
            mat = bpy.data.materials.new(name)
            r, g, b = sa1.surface_type_color(self.surface)
            mat.diffuse_color = (r, g, b, 1.0)
            mat.sas_surface.surface = self.surface
        slot = None
        for i, s in enumerate(obj.material_slots):
            if s.material == mat:
                slot = i
                break
        if slot is None:
            obj.data.materials.append(mat)
            slot = len(obj.material_slots) - 1
        if obj.mode == 'EDIT':
            obj.active_material_index = slot
            bpy.ops.object.material_slot_assign()
        elif len(obj.material_slots) == 1:
            pass
        else:
            for p in obj.data.polygons:
                p.material_index = slot
        obj.sas.collidable = True
        overlay.mark_dirty()
        return {'FINISHED'}


class SAS_OT_set_role(bpy.types.Operator):
    """Give the selected objects a play mode role"""

    bl_idname = "sas.set_role"
    bl_label = "Set Role"
    bl_options = {'REGISTER', 'UNDO'}

    role: EnumProperty(name="Role", items=ROLE_ITEMS, default='RING')

    @classmethod
    def poll(cls, context):
        return bool(context.selected_objects)

    def execute(self, context):
        for o in context.selected_objects:
            o.sas.role = self.role
        overlay.mark_dirty()
        return {'FINISHED'}


class SAS_OT_add_role_object(bpy.types.Operator):
    """Add a gameplay object at the 3D cursor"""

    bl_idname = "sas.add_role_object"
    bl_label = "Add Gameplay Object"
    bl_options = {'REGISTER', 'UNDO'}

    role: EnumProperty(name="Role", items=[r for r in ROLE_ITEMS if r[0] not in ('GEOMETRY', 'PLAYER_START')],
                       default='RING')

    def execute(self, context):
        scale = context.scene.sas.unit_scale
        loc = context.scene.cursor.location.copy()
        name = dict((r[0], r[1]) for r in ROLE_ITEMS)[self.role]
        if self.role == 'RING':
            bpy.ops.mesh.primitive_torus_add(location=loc, major_radius=5.0 * scale, minor_radius=1.0 * scale,
                                             rotation=(1.5708, 0.0, 0.0))
        elif self.role in ('DEATH_ZONE', 'TRIGGER', 'CHECKPOINT'):
            bpy.ops.mesh.primitive_cube_add(location=loc, size=20.0 * scale)
        elif self.role == 'SPRING':
            bpy.ops.mesh.primitive_cylinder_add(location=loc, radius=5.0 * scale, depth=4.0 * scale)
        elif self.role == 'DASH_PANEL':
            bpy.ops.mesh.primitive_plane_add(location=loc, size=12.0 * scale)
        else:
            bpy.ops.mesh.primitive_ico_sphere_add(location=loc, radius=5.0 * scale)
        obj = context.active_object
        obj.name = "SAS %s" % name
        obj.sas.role = self.role
        obj.sas.collidable = False
        # a marker for the game's own object, which play mode and a recording's effects show in its place
        obj.display_type, obj.hide_render = 'WIRE', True
        return {'FINISHED'}


class SAS_OT_split_by_surface(bpy.types.Operator):
    """Split each selected mesh into one object per surface, so each part has exact flags as one SA1 land entry"""

    bl_idname = "sas.split_by_surface"
    bl_label = "Split By Surface"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        made = []
        for obj in [o for o in context.selected_objects if o.type == 'MESH']:
            made += saio_bridge.split_by_surface(context, obj)
        if not made:
            self.report({'INFO'}, "Nothing to split: each object has one surface")
            return {'CANCELLED'}
        for o in context.selected_objects:
            o.select_set(False)
        for o in made:
            o.select_set(True)
        context.view_layer.objects.active = made[0]
        overlay.mark_dirty()
        self.report({'INFO'}, "Made %d objects" % len(made))
        return {'FINISHED'}


class SAS_OT_saio_push(bpy.types.Operator):
    """Write SAS collision onto Sonic Adventure I/O's land entry flags, for SAIO's level export"""

    bl_idname = "sas.saio_push"
    bl_label = "SAS To SAIO"
    bl_options = {'REGISTER', 'UNDO'}

    scope: EnumProperty(
        name="Objects",
        items=(('SELECTED', "Selected", ""), ('SCENE', "Whole Scene", "")),
        default='SCENE',
    )

    @classmethod
    def poll(cls, context):
        return saio_bridge.saio_available()

    def execute(self, context):
        objs = context.selected_objects if self.scope == 'SELECTED' else context.scene.objects
        n = 0
        mixed = 0
        for obj in objs:
            if obj.type != 'MESH':
                continue
            ok, msg = saio_bridge.push_object(obj)
            if ok:
                n += 1
                if "union" in msg:
                    mixed += 1
        saio_bridge.set_scene_landtable(context.scene)
        if mixed:
            self.report({'WARNING'}, "%d objects have several surfaces: SAIO got their union. Split By Surface "
                                     "for exact flags" % mixed)
        self.report({'INFO'}, "Updated %d objects for SAIO" % n)
        return {'FINISHED'}


class SAS_OT_saio_pull(bpy.types.Operator):
    """Read Sonic Adventure I/O's land entry flags into SAS collision, e.g. after importing a level with SAIO"""

    bl_idname = "sas.saio_pull"
    bl_label = "SAIO To SAS"
    bl_options = {'REGISTER', 'UNDO'}

    scope: EnumProperty(
        name="Objects",
        items=(('SELECTED', "Selected", ""), ('SCENE', "Whole Scene", "")),
        default='SCENE',
    )

    @classmethod
    def poll(cls, context):
        return saio_bridge.saio_available()

    def execute(self, context):
        objs = context.selected_objects if self.scope == 'SELECTED' else context.scene.objects
        n = 0
        solid = 0
        for obj in objs:
            if obj.type != 'MESH':
                continue
            ok, _msg = saio_bridge.pull_object(obj)
            if ok:
                n += 1
                solid += obj.sas.collidable
        overlay.mark_dirty()
        self.report({'INFO'}, "Read %d objects from SAIO, %d collidable" % (n, solid))
        return {'FINISHED'}


class SAS_OT_select_collidable(bpy.types.Operator):
    """Select every collidable object, optionally of one surface"""

    bl_idname = "sas.select_collidable"
    bl_label = "Select Collidable"
    bl_options = {'REGISTER', 'UNDO'}

    surface: EnumProperty(name="Surface", items=[('ANY', "Any", "")] + list(SURFACE_ITEMS), default='ANY')

    def execute(self, context):
        from .world import is_collidable
        n = 0
        for obj in context.view_layer.objects:
            hit = is_collidable(obj, context.scene)
            if hit and self.surface != 'ANY':
                hit = obj.sas.default_surface == self.surface or any(
                    s.material is not None and s.material.sas_surface.surface == self.surface
                    for s in obj.material_slots)
            try:
                obj.select_set(hit)
            except RuntimeError:
                continue
            n += hit
        self.report({'INFO'}, "%d collidable objects" % n)
        return {'FINISHED'}


classes = (
    SAS_OT_mark_collidable,
    SAS_OT_set_material_surface,
    SAS_OT_new_surface_material,
    SAS_OT_set_role,
    SAS_OT_add_role_object,
    SAS_OT_split_by_surface,
    SAS_OT_saio_push,
    SAS_OT_saio_pull,
    SAS_OT_select_collidable,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
