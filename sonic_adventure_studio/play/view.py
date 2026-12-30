# SPDX-License-Identifier: GPL-3.0-or-later
"""The viewport while the game runs in it: it looks where the game's camera does."""

import bpy
import gpu
from bpy_extras.view3d_utils import location_3d_to_region_2d
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

#: how far in front of the game's camera the viewport's turning point is, in SA units
VIEW_DISTANCE = 40.0


#: what Blender draws over a scene that the game doesn't have
UNSEEN = ("show_bones", "show_text", "show_cursor", "show_extras", "show_outline_selected", "show_object_origins",
          "show_relationship_lines", "show_motion_paths", "show_floor", "show_axis_x", "show_axis_y")


class GameView:
    """A 3D view as it was, to go back to, and how to have it follow the game's camera."""

    def __init__(self, area, textures=True):
        self.area = area
        space = area.spaces.active
        rv3d = space.region_3d
        self.saved = (rv3d.view_location.copy(), rv3d.view_rotation.copy(), rv3d.view_distance, rv3d.view_perspective, space.lens)
        unseen = UNSEEN
        self.overlays = space.overlay.show_overlays
        if not self.overlays:
            # without overlays Blender leaves out the drawing of add-ons, and so the game's effects: have them on, but empty
            unseen = [p.identifier for p in space.overlay.bl_rna.properties
                      if p.type == 'BOOLEAN' and not p.is_readonly and not p.is_array and p.identifier.startswith("show_")
                      and p.identifier != "show_overlays"]
        self.shown = {k: getattr(space.overlay, k) for k in unseen if hasattr(space.overlay, k)}
        for k in self.shown:
            setattr(space.overlay, k, False)
        space.overlay.show_overlays = True
        self.colors = None
        shading = space.shading
        if textures and shading.type == 'SOLID' and shading.color_type != 'TEXTURE':
            self.colors = shading.color_type
            shading.color_type = 'TEXTURE'

    def follow(self, place, turn, tangent, scale):
        """Look from place (in Blender's axes), as wide as the game's camera."""
        space = self.area.spaces.active
        rv3d = space.region_3d
        far = VIEW_DISTANCE * scale
        if rv3d.view_perspective != 'PERSP':
            rv3d.view_perspective = 'PERSP'
        rv3d.view_rotation = turn
        rv3d.view_distance = far
        rv3d.view_location = place + turn @ Vector((0.0, 0.0, -far))
        space.lens = viewport_lens(self.area, tangent)

    def restore(self, view=True):
        """Put the view back; without view, leave where it looks."""
        if self.area is None or self.area.type != 'VIEW_3D':
            return
        space = self.area.spaces.active
        for k, v in self.shown.items():
            setattr(space.overlay, k, v)
        space.overlay.show_overlays = self.overlays
        if self.colors is not None and space.shading.type == 'SOLID':
            space.shading.color_type = self.colors
        rv3d = space.region_3d
        if view and rv3d is not None:
            rv3d.view_location, rv3d.view_rotation, rv3d.view_distance, rv3d.view_perspective, space.lens = self.saved
        self.area.tag_redraw()


def viewport_lens(area, tangent):
    """The lens that shows as much as the game's 4:3 screen would, in a view of any shape."""
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    if region is None or region.height < 1:
        return 36.0 / tangent
    aspect = region.width / region.height
    across = max(tangent, tangent * 0.75 * aspect)
    # Blender's lens is for the longer side of the view
    return 36.0 / (across if aspect >= 1.0 else across / aspect)


def game_screen(area, region):
    """Where the game's 4:3 screen lies in the region: x, y, width and height in pixels."""
    left, bottom, wide, high = 0.0, 0.0, float(region.width), float(region.height)
    space = area.spaces.active
    camera = bpy.context.scene.camera
    if space.region_3d.view_perspective == 'CAMERA' and camera is not None and camera.type == 'CAMERA':
        corners = [location_3d_to_region_2d(region, space.region_3d, camera.matrix_world @ c)
                   for c in camera.data.view_frame(scene=bpy.context.scene)]
        if None not in corners:
            left, bottom = min(c.x for c in corners), min(c.y for c in corners)
            wide, high = max(c.x for c in corners) - left, max(c.y for c in corners) - bottom
    height = min(high, wide * 0.75)
    width = height / 0.75
    return left + (wide - width) / 2, bottom + (high - height) / 2, width, height


def below_headers(area, x, y, w, h):
    """The part of a game's screen that the view's own headers leave free, for the HUD: of the same shape, centered."""
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    if region is None:
        return x, y, w, h
    bars = [r.y for r in area.regions if r.type in {'HEADER', 'TOOL_HEADER'} and r.height > 1 and
            r.y > region.y + region.height / 2 and r.y < region.y + region.height]
    over = y + h - (min(bars) - region.y) if bars else 0.0
    if over <= 0.0:
        return x, y, w, h
    small = max(1.0, h - over)
    return x + (w - small / 0.75) / 2, y, small / 0.75, small


def box(x, y, w, h, color):
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    verts = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
    batch = batch_for_shader(shader, 'TRIS', {"pos": verts}, indices=((0, 1, 2), (0, 2, 3)))
    gpu.state.blend_set('ALPHA')
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)
    gpu.state.blend_set('NONE')
