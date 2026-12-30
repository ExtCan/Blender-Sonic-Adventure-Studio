# SPDX-License-Identifier: GPL-3.0-or-later
"""Panels, lists and menus of Sonic Adventure Studio."""

import pathlib

import bpy

from ..collision.props import face_surface
from ..core import saio_bridge, sa1
from ..cutscene import builder, faces, motions, preview, sounds, timeline
from ..cutscene.props import COMMAND_BY_KEY, COMMANDS
from ..disc import faces as disc_faces
from ..disc import motions as disc_motions
from ..disc import mouth
from ..disc import ops as disc_ops

CATEGORY = "SAS"


def _cs(context):
    return preview.active_cutscene(context.scene)


class _SidebarPanel:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

class SAS_OT_manual(bpy.types.Operator):
    """Open the manual in your web browser. It is a page on your computer: it needs no internet"""

    bl_idname = "sas.manual"
    bl_label = "Manual"

    def execute(self, context):
        page = pathlib.Path(__file__).resolve().parents[1] / "manual" / "index.html"
        if not page.is_file():
            self.report({'ERROR'}, "The manual is missing: %s" % page)
            return {'CANCELLED'}
        bpy.ops.wm.url_open(url=page.as_uri())
        return {'FINISHED'}


class SAS_PT_main(_SidebarPanel, bpy.types.Panel):
    bl_idname = "SAS_PT_main"
    bl_label = "Sonic Adventure Studio"

    def draw(self, context):
        layout = self.layout
        sas = context.scene.sas
        col = layout.column(align=True)
        col.operator("sas.manual", icon='HELP')
        col.separator()
        col.prop(sas, "unit_scale")
        box = layout.box()
        if saio_bridge.saio_available():
            box.label(text="Sonic Adventure I/O found", icon='CHECKMARK')
            box.prop(sas, "use_saio_flags")
            box.prop(sas, "saio_auto_sync")
            row = box.row(align=True)
            row.operator("sas.saio_push", icon='EXPORT')
            row.operator("sas.saio_pull", icon='IMPORT')
        else:
            box.label(text="Sonic Adventure I/O not installed", icon='INFO')
            box.label(text="SAS works without it")


class SAS_PT_disc(_SidebarPanel, bpy.types.Panel):
    bl_idname = "SAS_PT_disc"
    bl_label = "Game Disc"

    def draw(self, context):
        layout = self.layout
        text, icon = disc_ops.status_line(context)
        layout.label(text=text, icon=icon)
        layout.operator("sas.disc_select", icon='FILEBROWSER')
        if disc_ops.disc_path(context):
            layout.operator_menu_enum("sas.load_character", "character", icon='ARMATURE_DATA')
        else:
            col = layout.column(align=True)
            col.label(text="Choose your Sonic Adventure .gdi to use")
            col.label(text="the game's own models and animations")


# --------------------------------------------------------------------------
# Collision
# --------------------------------------------------------------------------

def draw_flags(layout, data, prop):
    grid = layout.grid_flow(columns=2, even_columns=True, align=True)
    for i, flag in enumerate(sa1.SURFACE_FLAGS):
        grid.prop(data, prop, index=i, text=flag.label, toggle=True)


def draw_object_collision(layout, context, obj):
    sas = obj.sas
    row = layout.row()
    row.prop(sas, "collidable", toggle=True, icon='MOD_PHYSICS')
    row.prop(sas, "role", text="")
    if sas.role == 'GEOMETRY':
        col = layout.column()
        col.active = sas.collidable
        col.prop(sas, "default_surface")
        if sas.default_surface == 'CUSTOM':
            draw_flags(col.box(), sas, "custom_flags")
        col.prop(sas, "use_material_tags")
        col.prop(sas, "motion")
        col.prop(sas, "solid_sides")
        col.prop(sas, "visible_in_game")
        col.prop(sas, "use_extra_flags")
        if sas.use_extra_flags:
            draw_flags(col.box(), sas, "extra_flags")
        if sas.collidable and obj.type == 'MESH':
            groups = saio_bridge.object_surface_groups(obj)
            box = col.box()
            for flags, mats in sorted(groups.items()):
                slots = obj.material_slots
                keys = list(dict.fromkeys(face_surface(obj, slots[i].material if i < len(slots) else None, flags) for i in mats)) \
                    if flags else ['NONE']
                key, label = keys[0], ", ".join(sa1.SURFACE_TYPE_BY_KEY[k][1] for k in keys)
                names = ", ".join(sa1.flags_to_names(flags)) or "no collision"
                box.label(text="%s: %s" % (label, names), icon=sa1.SURFACE_TYPE_BY_KEY[key][5])
            if len([g for g in groups if g]) > 1:
                box.label(text="Several surfaces: Split By Surface for SAIO export", icon='INFO')
    elif sas.role == 'TRIGGER':
        layout.prop_search(sas, "trigger_cutscene", context.scene.sas, "cutscenes", icon='SEQUENCE')
        layout.prop(sas, "trigger_message")
        layout.prop(sas, "trigger_once")
    elif sas.role == 'SPRING':
        layout.prop(sas, "spring_power")
        layout.prop(sas, "spring_lock_steps")
        layout.label(text="Launches along local +Z", icon='EMPTY_SINGLE_ARROW')
    elif sas.role == 'DASH_PANEL':
        layout.prop(sas, "dash_speed")
        layout.label(text="Boosts along local +Y", icon='FORWARD')
    elif sas.role == 'PLAYER_START':
        layout.prop(sas, "start_character")
        layout.label(text="The player faces local +Y", icon='EMPTY_ARROWS')
    if saio_bridge.saio_available() and obj.type == 'MESH':
        bits = saio_bridge.saio_flags(obj)
        if bits:
            layout.label(text="SAIO: " + (", ".join(sa1.flags_to_names(bits)) or "none"), icon='LINKED')


def draw_material_surface(layout, mat):
    msp = mat.sas_surface
    layout.prop(msp, "surface")
    if msp.surface == 'CUSTOM':
        draw_flags(layout.box(), msp, "custom_flags")
    flags = msp.flags()
    if flags is not None:
        layout.label(text=", ".join(sa1.flags_to_names(flags)) or "no collision", icon='INFO')


class SAS_PT_collision(_SidebarPanel, bpy.types.Panel):
    bl_idname = "SAS_PT_collision"
    bl_label = "Collision"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        sas = context.scene.sas
        row = layout.row(align=True)
        row.prop(sas, "show_surfaces", toggle=True, icon='SHADING_RENDERED')
        sub = row.row(align=True)
        sub.active = sas.show_surfaces
        sub.prop(sas, "surface_alpha", slider=True)
        obj = context.active_object
        if obj is None:
            layout.label(text="Select an object")
        else:
            layout.label(text=obj.name, icon='OBJECT_DATA')
            draw_object_collision(layout, context, obj)
            mat = obj.active_material
            if mat is not None and obj.sas.role == 'GEOMETRY':
                box = layout.box()
                box.label(text="Material: %s" % mat.name, icon='MATERIAL')
                draw_material_surface(box, mat)
        col = layout.column(align=True)
        col.operator("sas.mark_collidable", icon='CHECKBOX_HLT').collidable = True
        col.operator("sas.set_material_surface", icon='MATERIAL')
        col.operator_menu_enum("sas.new_surface_material", "surface", icon='ADD')
        col.operator("sas.split_by_surface", icon='MOD_EXPLODE')
        col.operator_menu_enum("sas.select_collidable", "surface", icon='RESTRICT_SELECT_OFF')
        col.operator_menu_enum("sas.add_role_object", "role", icon='ADD')


class SAS_PT_collision_world(_SidebarPanel, bpy.types.Panel):
    bl_label = "Play Area"
    bl_parent_id = "SAS_PT_collision"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        sas = context.scene.sas
        layout = self.layout
        layout.prop(sas, "collide_hidden")
        row = layout.row(align=True)
        row.prop(sas, "use_kill_height", text="")
        sub = row.row()
        sub.active = sas.use_kill_height
        sub.prop(sas, "kill_height")


class SAS_PT_collision_legend(_SidebarPanel, bpy.types.Panel):
    bl_label = "Surface Types"
    bl_parent_id = "SAS_PT_collision"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        col = self.layout.column(align=True)
        for key, label, desc, flags, _color, icon in sa1.SURFACE_TYPES:
            if key == 'CUSTOM':
                continue
            row = col.row()
            row.label(text=label, icon=icon)
            row.label(text=", ".join(sa1.flags_to_names(flags)) or "none")


# --------------------------------------------------------------------------
# Play
# --------------------------------------------------------------------------

class SAS_PT_play(_SidebarPanel, bpy.types.Panel):
    bl_idname = "SAS_PT_play"
    bl_label = "Play"

    def draw(self, context):
        layout = self.layout
        p = context.scene.sas.play
        if not disc_ops.disc_path(context):
            box = layout.box()
            box.label(text="Play mode runs the game from your disc", icon='DISC')
            box.operator("sas.disc_select", icon='FILEBROWSER')
        col = layout.column()
        col.prop(p, "character")
        col.prop(p, "start_object")
        row = layout.row(align=True)
        row.scale_y = 1.6
        row.operator("sas.play", text="Play", icon='PLAY')
        op = row.operator("sas.play", text="From Cursor", icon='CURSOR')
        op.from_cursor = True
        layout.operator("sas.add_player_start", icon='EMPTY_ARROWS')
        col = layout.box().column(align=True)
        for text in ("WASD, left stick: run", "Space, A: jump", "Shift, B: action", "Q, E, triggers: turn camera",
                     "Ctrl: walk   R: respawn", "P: pause   Tab: record", "H: HUD   F1: help   Esc: stop"):
            col.label(text=text)


class SAS_PT_play_upgrades(_SidebarPanel, bpy.types.Panel):
    bl_label = "Upgrades"
    bl_parent_id = "SAS_PT_play"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        who = context.scene.sas.play.character
        return any(u[2] == who for u in sa1.UPGRADES)

    def draw(self, context):
        p = context.scene.sas.play
        col = self.layout.column()
        for key, _name, who, _flag, _about in sa1.UPGRADES:
            if who == p.character:
                col.prop(p, "has_" + key)


class SAS_PT_play_camera(_SidebarPanel, bpy.types.Panel):
    bl_label = "Camera & Controls"
    bl_parent_id = "SAS_PT_play"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        p = context.scene.sas.play
        col = self.layout.column()
        col.prop(p, "camera_mode")
        col.prop(p, "use_gamepad")
        sub = col.column()
        sub.active = p.use_gamepad
        sub.prop(p, "deadzone")
        col.prop(p, "time_scale")
        col.prop(p, "play_timeline")
        col.prop(p, "show_textures")
        row = col.row(align=True)
        row.prop(p, "show_hud", toggle=True)
        row.prop(p, "show_effects", toggle=True)
        row.prop(p, "show_help", toggle=True)
        col.prop(p, "restore_on_exit")


class SAS_PT_play_sound(_SidebarPanel, bpy.types.Panel):
    bl_label = "Sound"
    bl_parent_id = "SAS_PT_play"
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.prop(context.scene.sas.play, "use_sound", text="")

    def draw(self, context):
        p = context.scene.sas.play
        col = self.layout.column()
        col.active = p.use_sound
        col.prop(p, "music", icon='SOUND')
        col.prop(p, "effects_volume")
        col.prop(p, "music_volume")


def _colors(layout, context):
    """Offer to turn Blender's grading of colors off, where it is on."""
    if context.scene.view_settings.view_transform != 'Standard':
        layout.operator("sas.game_colors", icon='COLOR')


class SAS_PT_play_record(_SidebarPanel, bpy.types.Panel):
    bl_label = "Recording"
    bl_parent_id = "SAS_PT_play"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        p = context.scene.sas.play
        col = self.layout.column()
        col.prop(p, "record_on_start")
        col.prop(p, "bake_pose")
        col.prop(p, "bake_effects")
        col.prop(p, "keyframe_every")
        col.operator("sas.bake_recording", icon='REC')
        _colors(col, context)
        col.operator("sas.recording_to_cutscene", icon='SEQUENCE')


# --------------------------------------------------------------------------
# Cutscenes
# --------------------------------------------------------------------------

def command_summary(cs, c):
    t = c.type
    who = c.actor + ": " if c.actor and t not in ('MESSAGE',) else ""
    if t in ('CAMERA_POS', 'CAMERA_ANG', 'CAMERA_LOOK_AT', 'CAMERA_LOOK_ACTOR', 'MOVE'):
        tail = "at once" if c.duration == 0 else "%d steps %s" % (c.duration, c.ease.lower())
        return "%s%s (%s)" % (who, COMMAND_BY_KEY[t][1], tail)
    if t == 'PLAY_ACTION':
        name = c.symbol or (c.action.name if c.action else "?")
        return "%s%s%s" % (who, name, " (repeat)" if c.flags_repeat else "")
    if t == 'PLAY_MOTION':
        return "%s%s" % (who, c.symbol or "?")
    if t == 'MESSAGE':
        text = c.display_text()
        return '"%s"' % (text[:40] + ("..." if len(text) > 40 else ""))
    if t in ('VOICE', 'SOUND', 'SOUND_START'):
        return "%s %d" % (COMMAND_BY_KEY[t][1], c.ivalue)
    if t == 'MUSIC':
        return "Music %s" % c.music[6:]
    if t == 'FADE':
        return "Fade %s (%d steps)" % (c.fade_mode.lower(), c.duration)
    if t == 'CUSTOM':
        return c.code[:48] if c.code else (c.text_block.name if c.text_block else "Custom C")
    if t == 'COMMENT':
        return "/* %s */" % c.note[:40]
    if t == 'TALK_START':
        return "%sTalk %s" % (who, c.text_symbol or c.mouth)
    if t == 'FACE':
        actor = c.id_data.path_resolve(c.path_from_id().rsplit(".commands[", 1)[0]).actor(c.actor)
        return "%s%s" % (who, disc_faces.name_of(actor.object if actor is not None else None, c.ivalue))
    return who + COMMAND_BY_KEY[t][1]


class SAS_UL_cutscenes(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False, icon='SEQUENCE')
        row.label(text=item.event_name().upper())


class SAS_UL_actors(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        icons = {'PLAYER': 'USER', 'NEW_PLAYER': 'COMMUNITY', 'SUPER': 'LIGHT_SUN',
                 'ACTOR': 'ARMATURE_DATA', 'TASK': 'OBJECT_DATA'}
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False, icon=icons.get(item.kind, 'OBJECT_DATA'))
        row.label(text=item.object.name if item.object else "-")


class SAS_UL_commands(bpy.types.UIList):
    filter_type: bpy.props.EnumProperty(
        name="Category",
        items=(('ALL', "All", ""), ('Camera', "Camera", ""), ('Actor', "Actors", ""),
               ('Text & Sound', "Text & Sound", ""), ('Script', "Script", "")),
        default='ALL')

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        cs = data
        row = layout.row(align=True)
        row.active = item.enabled
        sub = row.row(align=True)
        sub.ui_units_x = 2.0
        sub.label(text=str(item.step))  # a field would cut the longer ones
        row.label(text=command_summary(cs, item), icon=COMMAND_BY_KEY[item.type][3])
        row.prop(item, "enabled", text="", emboss=False, icon='HIDE_OFF' if item.enabled else 'HIDE_ON')

    def draw_filter(self, context, layout):
        row = layout.row()
        row.prop(self, "filter_type", expand=True)
        row = layout.row()
        row.prop(self, "filter_name", text="")

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        flt = [self.bitflag_filter_item] * len(items)
        if self.filter_type != 'ALL':
            for i, c in enumerate(items):
                if COMMAND_BY_KEY[c.type][4] != self.filter_type:
                    flt[i] = 0
        if self.filter_name:
            needle = self.filter_name.lower()
            for i, c in enumerate(items):
                if needle not in command_summary(data, c).lower():
                    flt[i] = 0
        return flt, []


class SAS_UL_textures(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False, icon='TEXTURE')
        row.prop(item, "texlist", text="", emboss=False)


def _list_buttons(layout, which):
    col = layout.column(align=True)
    for action, icon in (('ADD', 'ADD'), ('REMOVE', 'REMOVE'), ('COPY', 'DUPLICATE'), ('UP', 'TRIA_UP'),
                         ('DOWN', 'TRIA_DOWN')):
        op = col.operator("sas.cutscene_list_op", text="", icon=icon)
        op.list = which
        op.action = action
        if action == 'COPY':
            col.separator()
    return col


class SAS_PT_cutscene(_SidebarPanel, bpy.types.Panel):
    bl_idname = "SAS_PT_cutscene"
    bl_label = "Cutscenes"

    def draw(self, context):
        layout = self.layout
        sas = context.scene.sas
        row = layout.row()
        row.template_list("SAS_UL_cutscenes", "", sas, "cutscenes", sas, "active_cutscene", rows=3)
        col = row.column(align=True)
        col.operator("sas.cutscene_add", text="", icon='ADD')
        col.operator("sas.cutscene_remove", text="", icon='REMOVE')
        cs = _cs(context)
        row = layout.row(align=True)
        row.operator("sas.cutscene_import_c", icon='IMPORT')
        row.operator("sas.cutscene_import_json", text="JSON", icon='FILE')
        if cs is None:
            return
        col = layout.column()
        col.prop(cs, "event_id")
        col.label(text="Script: events/%s/script.c" % cs.event_name())
        col.prop(cs, "description")
        row = col.row(align=True)
        row.prop(cs, "start_frame")
        row.prop(cs, "length")
        scene = context.scene
        step = timeline.frame_to_step(scene, cs, scene.frame_current)
        secs = cs.length / sa1.EVENT_STEPS_PER_SECOND
        col.label(text="Step %d of %d, %.1f s in all" % (max(0, min(step, cs.length)), cs.length, secs), icon='TIME')
        if abs(timeline.scene_fps(scene) - sa1.EVENT_STEPS_PER_SECOND) > 1e-3:
            col.label(text="Scene is %.3g fps: 30 makes one frame a step" % timeline.scene_fps(scene), icon='INFO')
        play = layout.column(align=True)
        play.scale_y = 1.3
        play.operator("sas.cutscene_play_game", icon='PLAY').from_current = False
        row = play.row(align=True)
        row.operator("sas.cutscene_play_game", text="From Here", icon='TRIA_RIGHT_BAR').from_current = True
        if cs.take is None:
            row.operator("sas.cutscene_take", icon='REC')
        else:
            row = play.row(align=True)
            row.prop(cs, "show_take", toggle=True, icon='HIDE_OFF' if cs.show_take else 'HIDE_ON')
            row.operator("sas.cutscene_take", text="Again", icon='FILE_REFRESH')
            row.operator("sas.cutscene_take_remove", text="", icon='TRASH')
        if not disc_ops.disc_path(context):
            layout.label(text="The game plays it from your disc: choose it above", icon='INFO')
        col = layout.column()
        row = col.row(align=True)
        row.operator("sas.cutscene_setup_scene", text="Set Up Scene", icon='SCENE_DATA')
        row.operator("sas.cutscene_fit_range", text="Frame Range", icon='PREVIEW_RANGE')
        row.operator("sas.cutscene_length_from_range", text="", icon='FILE_REFRESH')


class SAS_PT_cutscene_camera(_SidebarPanel, bpy.types.Panel):
    bl_label = "Shots"
    bl_parent_id = "SAS_PT_cutscene"

    @classmethod
    def poll(cls, context):
        return _cs(context) is not None

    def draw(self, context):
        cs, scene = _cs(context), context.scene
        layout = self.layout
        row = layout.row(align=True)
        row.operator("sas.cutscene_shot_add", text="New Shot", icon='OUTLINER_OB_CAMERA')
        row.operator("sas.cutscene_shot_key", text="Key Shot", icon='KEYFRAME_HLT')
        if cs.camera_source == 'MARKERS':
            found = builder.shots(scene, cs)
            on = builder.shot_at(scene, cs, scene.frame_current)
            col = layout.column(align=True)
            for m in found[:40]:
                row = col.row(align=True)
                op = row.operator("sas.cutscene_shot_go", text="%d   %s" % (m.frame, m.name),
                                  icon='RADIOBUT_ON' if m == on else 'RADIOBUT_OFF')
                op.marker, op.frame = m.name, m.frame
                row.prop(m, "camera", text="")
                op = row.operator("sas.cutscene_shot_remove", text="", icon='X')
                op.marker, op.frame = m.name, m.frame
            if not found:
                col.label(text="Look somewhere, press New Shot", icon='INFO')
        col = layout.column()
        col.prop(cs, "camera_source")
        if cs.camera_source == 'OBJECT':
            col.prop(cs, "camera_object")
        if cs.camera_source != 'NONE':
            col.prop(cs, "camera_sample")
            if cs.camera_sample == 'EVERY':
                col.prop(cs, "camera_every")
            col.prop(cs, "camera_tolerance")
            col.prop(cs, "camera_fov")
        if cs.camera_source == 'MARKERS':
            col.operator("sas.cutscene_bind_camera", icon='MARKER_HLT')
        elif cs.camera_source == 'NONE':
            col.label(text="Camera commands drive the event camera", icon='INFO')


class SAS_PT_cutscene_actors(_SidebarPanel, bpy.types.Panel):
    bl_label = "Cast"
    bl_parent_id = "SAS_PT_cutscene"

    @classmethod
    def poll(cls, context):
        return _cs(context) is not None

    def draw(self, context):
        layout = self.layout
        cs = _cs(context)
        layout.operator_menu_enum("sas.cutscene_cast", "character", icon='ARMATURE_DATA')
        row = layout.row()
        row.template_list("SAS_UL_actors", "", cs, "actors", cs, "active_actor", rows=3)
        _list_buttons(row, "actors")
        if not (0 <= cs.active_actor < len(cs.actors)):
            return
        a = cs.actors[cs.active_actor]
        if builder.sonic_of(cs) is not None:
            layout.operator("sas.cutscene_go_super", icon='LIGHT_SUN')
        col = layout.column()
        col.prop(a, "kind")
        col.prop(a, "object")
        if a.kind in sa1.PLAYER_KINDS:
            col.prop(a, "player_index")
            if a.kind != 'SUPER':
                col.prop(a, "character")
            col.prop(a, "forward_axis")
        if a.kind == 'TASK':
            col.prop(a, "custom_spawn")
            sub = col.column()
            sub.active = not a.custom_spawn
            sub.prop(a, "create_symbol")
        col.prop(a, "texlist", placeholder=a.default_texlist())
        col.prop(a, "transform_export")
        if a.transform_export == 'PATH':
            col.prop(a, "path_speed")
        col.prop(a, "pose_export")
        col.prop(a, "ground")
        if a.kind in ('ACTOR', 'TASK'):
            col.prop(a, "shadow")
        row = col.row(align=True)
        row.prop(a, "spawn_step")
        row.prop(a, "despawn_step")
        col.label(text="In the script: %s" % (
            "event_get_player(%d)" % a.player_index if a.kind in sa1.PLAYER_KINDS else a.symbol(cs.event_name())))


class SAS_PT_motion(_SidebarPanel, bpy.types.Panel):
    bl_idname = "SAS_PT_motion"
    bl_label = "Motion"

    @classmethod
    def poll(cls, context):
        obj = motions._performer(context)
        return obj is not None and (len(obj.sas_motion.motions) > 0 or disc_motions.is_rig(obj))

    def draw(self, context):
        layout = self.layout
        obj = motions._performer(context)
        m = obj.sas_motion
        layout.label(text=obj.name, icon='ARMATURE_DATA')
        row = layout.row()
        row.scale_y = 1.3
        row.operator("sas.motion_key", icon='KEYFRAME_HLT')
        col = layout.column()
        col.use_property_split = True
        col.prop(m, "motion")
        col.prop(m, "play")
        col.prop(m, "speed")
        col.prop(m, "blend")
        row = layout.row(align=True)
        row.operator("sas.motion_key_current", icon='KEY_HLT')
        row.operator("sas.motion_key_remove", text="Remove Key", icon='KEY_DEHLT')
        keys = motions.key_list(obj)
        if keys:
            now = context.scene.frame_current
            on = max((i for i, (f, _a) in enumerate(keys) if f <= now), default=-1)
            first = max(0, min(on - 5, len(keys) - 12))
            col = layout.column(align=True)
            for i, (frame, action) in enumerate(keys[first:first + 12], first):
                row = col.row()
                row.alignment = 'LEFT'
                row.operator("sas.motion_key_go", text="%d   %s" % (frame, motions.label(action) if action else "None"),
                             emboss=False, icon='KEYFRAME_HLT' if i == on else 'KEYFRAME').frame = frame
            if len(keys) > 12:
                col.label(text="%d keys in all" % len(keys))
        row = layout.row(align=True)
        row.operator("sas.motion_add", icon='ADD')
        row.operator("sas.motion_edit", icon='DUPLICATE')


class SAS_PT_face(_SidebarPanel, bpy.types.Panel):
    bl_idname = "SAS_PT_face"
    bl_label = "Face"

    @classmethod
    def poll(cls, context):
        obj = motions._performer(context)
        return obj is not None and obj.type == 'ARMATURE' and bool(mouth.held(obj)["heads"])

    def draw(self, context):
        layout = self.layout
        obj = motions._performer(context)
        m = obj.sas_motion
        now = faces.shown(context, obj)
        cs, actor = faces.actor_of(context, obj)
        order = faces.order_at(cs, actor, faces.step_now(context, cs)) if actor is not None else None
        split = layout.split(factor=0.42)
        split.column().template_icon_view(m, "face", show_labels=True, scale=6.0, scale_popup=4.0)
        col = split.column()
        col.label(text=actor.name if actor is not None else obj.name, icon='MONKEY')
        if now is not None:
            col.label(text=disc_faces.name_of(obj, now))
        else:
            col.label(text="Talking" if order is not None and order.type == 'TALK_START' else "Its usual face")
        if actor is not None:
            col.prop(m, "face_ease")
        col.operator("sas.face_relax", icon='LOOP_BACK')
        if actor is not None:
            col.operator("sas.face_remove", icon='X')
            if now is not None and faces.step_now(context, cs) < order.step + order.duration:
                col.label(text="There at frame %d" % round(
                    timeline.step_to_frame(context.scene, cs, order.step + order.duration)), icon='TIME')  # beside the picture: below, it would move the others
        head = disc_faces.head_of(obj)
        pictures = disc_faces.icons(head)
        unit = 20.0 * context.preferences.system.ui_scale
        across = max(3, min(8, int(context.region.width / (4.0 * unit)))) if context.region is not None else 4
        grid = layout.grid_flow(row_major=True, columns=across, even_columns=True, even_rows=True, align=True)
        for n in disc_faces.shapes_of(head):
            cell = grid.column(align=True)
            cell.template_icon(icon_value=pictures.get(n, 0), scale=3.6)
            cell.operator("sas.face_pick", text=disc_faces.name_of(obj, n), depress=n == now).shape = n
        if actor is None:
            layout.label(text="Not in the cutscene: key the face", icon='INFO')
            layout.label(text="under Mix Faces to keep it", icon='BLANK1')
            return
        own = [c for c in faces.orders(cs, actor) if c.type == 'FACE']
        if own:
            on = own.index(order) if order in own else -1
            first = max(0, min(on - 4, len(own) - 10))
            col = layout.column(align=True)
            for c in own[first:first + 10]:
                row = col.row()
                row.alignment = 'LEFT'
                row.operator("sas.face_go", text="%d   %s" % (c.step, disc_faces.name_of(obj, c.ivalue)), emboss=False,
                             icon='KEYFRAME_HLT' if c == order else 'KEYFRAME').step = c.step
            if len(own) > 10:
                col.label(text="%d faces in all" % len(own))


class SAS_PT_face_mix(_SidebarPanel, bpy.types.Panel):
    bl_idname = "SAS_PT_face_mix"
    bl_label = "Mix Faces"
    bl_parent_id = "SAS_PT_face"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        obj = motions._performer(context)
        on = mouth.is_talking(obj)
        row = layout.row(align=True)
        row.operator("sas.face_pose", icon='HIDE_OFF' if on else 'HIDE_ON', depress=on)
        row.operator("sas.face_key", icon='KEY_HLT')
        col = layout.column(align=True)
        col.active = on
        for o in mouth.talkers(obj):
            if o.get(mouth.TALK) == 'HEAD' and "fly" not in o.name:
                for n, b in enumerate(o.data.shape_keys.key_blocks[2:], 1):
                    col.prop(b, "value", text=disc_faces.name_of(obj, n), slider=True)
        layout.label(text="For renders only: the game", icon='INFO')
        layout.label(text="has the faces you pick above", icon='BLANK1')


def _hear(row):
    row.operator("sas.cutscene_hear", text="", icon='SNAP_FACE' if sounds.is_playing() else 'PLAY_SOUND')


def draw_command(layout, context, cs, c):
    t = c.type
    col = layout.column()
    row = col.row(align=True)
    row.prop(c, "type", text="")
    row.prop(c, "step")
    col.label(text=COMMAND_BY_KEY[t][2], icon='INFO')

    def actor_field(prop="actor", text="Actor"):
        col.prop_search(c, prop, cs, "actors", text=text, icon='USER')

    def point(label="Point"):
        col.prop(c, "use_object")
        if c.use_object:
            col.prop(c, "target_object")
        else:
            col.prop(c, "vec", text=label)

    def timing():
        row = col.row(align=True)
        row.prop(c, "duration")
        row.prop(c, "ease", text="")

    if t == 'CAMERA_POS':
        point("Position")
        timing()
    elif t == 'CAMERA_ANG':
        col.prop(c, "use_object", text="From Camera Object")
        if c.use_object:
            col.prop(c, "target_object")
        else:
            col.prop(c, "sa_angles")
        timing()
    elif t == 'CAMERA_FOV':
        col.prop(c, "fov")
        timing()
    elif t == 'CAMERA_LOOK_AT':
        point()
        col.prop(c, "roll")
        timing()
    elif t == 'CAMERA_LOOK_ACTOR':
        actor_field()
        col.prop(c, "offset")
        col.prop(c, "roll")
        timing()
    elif t == 'CAMERA_FOLLOW':
        actor_field()
        col.prop(c, "follow_mode")
    elif t in ('SET_POS', 'RUN_TO', 'LOOK_AT'):
        actor_field()
        point()
    elif t in ('SET_ANG',):
        actor_field()
        col.prop(c, "use_object", text="From Object")
        if c.use_object:
            col.prop(c, "target_object")
        else:
            col.prop(c, "sa_angles", text="Task Angles")
    elif t == 'TURN_TO':
        actor_field()
        col.prop(c, "sa_angles", index=1, text="Heading")
    elif t == 'MOVE':
        actor_field()
        col.prop(c, "use_object", text="To Object")
        if c.use_object:
            col.prop(c, "target_object")
        else:
            col.prop(c, "vec", text="From")
            col.prop(c, "vec2", text="To")
        col.prop(c, "duration")
    elif t == 'PLAY_ACTION':
        actor_field()
        col.prop(c, "action")
        col.prop(c, "symbol", placeholder=sa1.c_identifier(c.action.name) if c.action else "sonic_stand_action")
        a = cs.actor(c.actor)
        col.prop(c, "texlist", placeholder=a.default_texlist() if a else "")
        row = col.row(align=True)
        row.prop(c, "speed")
        row.prop(c, "blend")
        col.prop(c, "flags_repeat")
        if a is not None:
            ch = sa1.CHARACTER_BY_KEY.get(a.character)
            if ch is not None and ch[4]:
                col.label(text="Built in: " + ", ".join(sorted(ch[4].values())[:3]) + "...")
    elif t == 'PLAY_MOTION':
        actor_field()
        col.prop(c, "symbol2")
        col.prop(c, "symbol")
        col.prop(c, "texlist")
        col.prop(c, "action")
        row = col.row(align=True)
        row.prop(c, "speed")
        row.prop(c, "blend")
        col.prop(c, "flags_repeat")
    elif t in ('CLEAR_MOTIONS', 'LOOK_CLEAR', 'TALK_STOP'):
        actor_field()
    elif t == 'LOOK_ACTOR':
        actor_field()
        actor_field("target_actor", "Look At")
        col.prop(c, "offset")
    elif t == 'TALK_START':
        actor_field()
        col.prop(c, "mouth")
        col.operator("sas.cutscene_fit_mouth", icon='SOUND')
        faces = sorted(set(c.mouth) & set(mouth.FACES))
        for letter in faces[:6]:
            col.label(text="%s: %s" % (letter, mouth.FACES[letter]))
        col.prop(c, "text_symbol")
    elif t == 'FACE':
        actor_field()
        col.template_icon_view(c, "face", show_labels=True, scale=6.0, scale_popup=4.0)
        actor = cs.actor(c.actor)
        col.label(text=disc_faces.name_of(actor.object if actor is not None else None, c.ivalue))
        col.prop(c, "duration", text="Ease")
    elif t == 'SET_GROUND':
        actor_field()
        col.prop(c, "ground")
    elif t == 'SET_SHADOW':
        actor_field()
        col.prop(c, "fvalue")
    elif t == 'MESSAGE':
        for lang, label in zip(sa1.TEXT_LANGUAGES, sa1.TEXT_LANGUAGE_LABELS):
            col.prop(c, "text_" + lang, text=label)
        col.prop(c, "align")
        col.prop(c, "text_symbol")
        col.prop(c, "duration", text="Close After")
    elif t == 'VOICE':
        row = col.row(align=True)
        row.prop(c, "ivalue", text="Voice")
        _hear(row)
        row.operator("sas.cutscene_say_line", text="", icon='VIEWZOOM').replace = True
        col.prop(c, "after_voice")
        col.prop(c, "sound")
    elif t == 'SOUND':
        row = col.row(align=True)
        row.prop(c, "ivalue", text="Sound Effect")
        _hear(row)
        col.prop(c, "ivalue2", text="Volume")
        col.prop(c, "ivalue3", text="Pan")
        col.prop(c, "ivalue4", text="Pitch")
        col.prop(c, "sound")
    elif t == 'SOUND_START':
        col.prop(c, "ivalue3", text="Slot")
        row = col.row(align=True)
        row.prop(c, "ivalue", text="Sound Effect")
        _hear(row)
        col.prop(c, "duration", text="Up To Steps")
        col.prop(c, "sound")
    elif t == 'SOUND_VOLUME':
        col.prop(c, "ivalue3", text="Slot")
        col.prop(c, "ivalue2", text="Volume")
        col.prop(c, "duration")
    elif t == 'SOUND_STOP':
        col.prop(c, "ivalue3", text="Slot")
    elif t == 'MUSIC':
        row = col.row(align=True)
        row.prop(c, "music")
        _hear(row)
        col.prop(c, "sound")
    elif t == 'FADE':
        col.prop(c, "fade_mode")
        if c.fade_mode != 'CLEAR':
            col.prop(c, "color")
        if c.fade_mode in ('IN', 'OUT'):
            col.prop(c, "duration")
    elif t == 'WAIT':
        col.prop(c, "duration")
    elif t == 'COMMENT':
        pass
    elif t == 'CUSTOM':
        col.prop(c, "code")
        col.prop(c, "text_block")
    col.prop(c, "note")


class SAS_PT_cutscene_commands(_SidebarPanel, bpy.types.Panel):
    bl_label = "Timeline"
    bl_parent_id = "SAS_PT_cutscene"

    @classmethod
    def poll(cls, context):
        return _cs(context) is not None

    def draw(self, context):
        layout = self.layout
        cs = _cs(context)
        row = layout.row(align=True)
        row.scale_y = 1.2
        row.operator("sas.cutscene_say", icon='OUTLINER_DATA_SPEAKER')
        row.operator("sas.cutscene_say_line", icon='VIEWZOOM').replace = False
        row = layout.row(align=True)
        row.operator_menu_enum("sas.cutscene_command_add", "type", text="Add Command", icon='ADD')
        row.menu("SAS_MT_add_command", text="", icon='DOWNARROW_HLT')
        row = layout.row()
        row.template_list("SAS_UL_commands", "", cs, "commands", cs, "active_command", rows=8)
        _list_buttons(row, "commands")
        row = layout.row(align=True)
        row.operator("sas.cutscene_jump", icon='TIME')
        row.operator("sas.cutscene_command_retime", text="To Frame", icon='KEYFRAME')
        row.operator("sas.cutscene_command_capture", text="Capture", icon='EYEDROPPER')
        row.operator("sas.cutscene_sort", text="", icon='SORTTIME')
        if 0 <= cs.active_command < len(cs.commands):
            draw_command(layout.box(), context, cs, cs.commands[cs.active_command])
        row = layout.row(align=True)
        row.operator("sas.cutscene_sounds", text="Get Sounds", icon='SPEAKER')
        row.prop(cs, "voice_language", text="")
        if any(c.type == 'CUSTOM' for c in cs.commands):
            layout.operator("sas.cutscene_time_waits", icon='TIME')


class SAS_MT_add_command(bpy.types.Menu):
    bl_label = "Add Command"

    def draw(self, context):
        layout = self.layout
        row = layout.row()
        cats = []
        for c in COMMANDS:
            if c[4] not in cats:
                cats.append(c[4])
        for cat in cats:
            col = row.column()
            col.label(text=cat)
            for key, label, _desc, icon, c4 in COMMANDS:
                if c4 == cat:
                    col.operator("sas.cutscene_command_add", text=label, icon=icon).type = key


class SAS_PT_cutscene_script(_SidebarPanel, bpy.types.Panel):
    bl_label = "Script & Export"
    bl_parent_id = "SAS_PT_cutscene"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return _cs(context) is not None

    def draw(self, context):
        layout = self.layout
        cs = _cs(context)
        col = layout.column()
        col.prop(cs, "take_control")
        col.prop(cs, "reset_player")
        col.prop(cs, "lead_in")
        col.prop(cs, "sound_bank")
        col.prop(cs, "sound_slots")
        col.prop(cs, "declarations")
        col.prop(cs, "local_declarations")
        col.label(text="Textures (PVM, texlist):")
        row = col.row()
        row.template_list("SAS_UL_textures", "", cs, "textures", cs, "active_texture", rows=2)
        _list_buttons(row, "textures")
        col = layout.column(align=True)
        col.scale_y = 1.3
        col.operator("sas.cutscene_export_c", icon='EXPORT')
        row = col.row(align=True)
        row.operator("sas.cutscene_export_text", icon='TEXT')
        row.operator("sas.cutscene_export_json", text="Save JSON", icon='FILE')


class SAS_PT_cutscene_preview(_SidebarPanel, bpy.types.Panel):
    bl_label = "Preview"
    bl_parent_id = "SAS_PT_cutscene"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return _cs(context) is not None

    def draw(self, context):
        layout = self.layout
        cs = _cs(context)
        col = layout.column()
        col.operator("sas.cutscene_load_models", icon='DISC')
        col.operator("sas.cutscene_preview", icon='PLAY')
        col.prop(cs, "show_subtitles")
        sub = col.column()
        sub.active = cs.show_subtitles
        sub.prop(cs, "preview_language")
        col.label(text="Messages and fades show in camera view", icon='INFO')


# --------------------------------------------------------------------------
# Properties editor
# --------------------------------------------------------------------------

class SAS_PT_object_collision(bpy.types.Panel):
    bl_label = "SAS Collision"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def draw(self, context):
        draw_object_collision(self.layout, context, context.object)


class SAS_PT_material_surface(bpy.types.Panel):
    bl_label = "SAS Surface"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.material is not None

    def draw(self, context):
        draw_material_surface(self.layout, context.material)


class SAS_MT_add(bpy.types.Menu):
    bl_idname = "SAS_MT_add"
    bl_label = "Sonic Adventure"

    def draw(self, context):
        layout = self.layout
        layout.operator("sas.add_player_start", icon='EMPTY_ARROWS')
        layout.operator_enum("sas.add_role_object", "role")


def _add_menu(self, context):
    self.layout.menu("SAS_MT_add", icon='EVENT_S')


classes = (
    SAS_OT_manual,
    SAS_PT_main,
    SAS_PT_disc,
    SAS_PT_collision,
    SAS_PT_collision_world,
    SAS_PT_collision_legend,
    SAS_PT_play,
    SAS_PT_play_upgrades,
    SAS_PT_play_camera,
    SAS_PT_play_sound,
    SAS_PT_play_record,
    SAS_UL_cutscenes,
    SAS_UL_actors,
    SAS_UL_commands,
    SAS_UL_textures,
    SAS_MT_add_command,
    SAS_PT_cutscene,
    SAS_PT_cutscene_actors,
    SAS_PT_cutscene_camera,
    SAS_PT_cutscene_commands,
    SAS_PT_cutscene_script,
    SAS_PT_cutscene_preview,
    SAS_PT_motion,
    SAS_PT_face,
    SAS_PT_face_mix,
    SAS_PT_object_collision,
    SAS_PT_material_surface,
    SAS_MT_add,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.VIEW3D_MT_add.append(_add_menu)


def unregister():
    bpy.types.VIEW3D_MT_add.remove(_add_menu)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
