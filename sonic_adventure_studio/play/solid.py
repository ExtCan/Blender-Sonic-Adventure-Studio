# SPDX-License-Identifier: GPL-3.0-or-later
"""Shows the game's effects that takes and recordings keep in Solid view.

Solid view has one flat color for each material: no glow, no texture that lets
light through. There SAS draws them itself, as play mode does, and their
materials' own color for Solid view is clear.
"""

import bpy
import gpu
import numpy as np
from bpy.app.handlers import persistent

from . import drawn, record, screen

_layers = {}    # object's name -> (what it was made of, its screen.Layer)
_textures = {}  # image's name -> GPUTexture
_handle = None


def effects():
    """The objects that have what the video chip got."""
    for coll in bpy.data.collections:
        if coll.get("sas_take") or coll.get(record.RECORDED):
            for obj in coll.objects:
                if obj.get(drawn.EFFECTS) and obj.type == 'MESH':
                    yield obj


def _array(data, name, size, count):
    out = np.empty(count * size, np.float32)
    data.foreach_get(name, out)
    return out.reshape(-1, size)


def _pixels(img):
    width, height = img.size
    out = np.empty(width * height * 4, np.float32)
    img.pixels.foreach_get(out)
    return out.reshape(height, width, 4)[::-1]


def layer(obj, depsgraph):
    """An effects object's triangles at the scene's frame, ready to draw."""
    mesh = obj.evaluated_get(depsgraph).data
    n = len(mesh.polygons)
    if not n or "sas_color" not in mesh.attributes:
        return None
    corners = np.empty(n * 3, np.int32)
    mesh.loops.foreach_get("vertex_index", corners)
    places = _array(mesh.vertices, "co", 3, len(mesh.vertices))[corners]
    uv = _array(mesh.uv_layers[0].data, "uv", 2, n * 3)
    uv[:, 1] = 1.0 - uv[:, 1]
    color, glow = (_array(mesh.attributes[k].data, "color", 4, n * 3) if k in mesh.attributes else np.zeros((n * 3, 4), np.float32)
                   for k in ("sas_color", "sas_glow"))
    slots = np.empty(n, np.int32)
    mesh.polygons.foreach_get("material_index", slots)
    starts = [0, *(np.nonzero(np.diff(slots))[0] + 1).tolist(), n]
    runs = []
    for a, b in zip(starts, starts[1:]):
        mat = obj.data.materials[int(slots[a])] if slots[a] < len(obj.data.materials) else None
        if mat is None or drawn.MODE not in mat:
            continue
        node = next((x for x in mat.node_tree.nodes if x.type == 'TEX_IMAGE' and x.image is not None), None)
        runs.append((a * 3, (b - a) * 3, mat[drawn.MODE], node.image.name if node is not None else None))
    return screen.Layer(places, uv, color, glow, runs)


def _texture(name):
    made = _textures.get(name)
    if made is None:
        img = bpy.data.images.get(name) if name else None
        if img is None or not img.size[0]:
            return screen.white()
        made = _textures[name] = screen.texture_from(_pixels(img))
    return made


def draw():
    context = bpy.context
    space = context.space_data
    if space is None or space.type != 'VIEW_3D' or space.shading.type != 'SOLID':
        return
    shown = [o for o in effects() if o.visible_get(view_layer=context.view_layer, viewport=space)]
    if not shown:
        return
    depsgraph = context.evaluated_depsgraph_get()
    view = gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix()
    gpu.state.depth_test_set('LESS_EQUAL')
    for obj in shown:
        made_of = (obj.data.as_pointer(), len(obj.data.polygons), context.scene.frame_current_final)
        have = _layers.get(obj.name)
        if have is None or have[0] != made_of:
            have = _layers[obj.name] = (made_of, layer(obj, depsgraph))
        if have[1] is not None:
            have[1].draw(view @ obj.evaluated_get(depsgraph).matrix_world, _texture, True)
    gpu.state.depth_mask_set(False)
    gpu.state.depth_test_set('NONE')


@persistent
def forget(*_args):
    """Let go of what was made for drawing: another file has other objects by the same names."""
    _layers.clear()
    _textures.clear()


def register():
    global _handle
    _handle = bpy.types.SpaceView3D.draw_handler_add(draw, (), 'WINDOW', 'POST_VIEW')
    bpy.app.handlers.load_pre.append(forget)


def unregister():
    global _handle
    if _handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handle, 'WINDOW')
        _handle = None
    if forget in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(forget)
    forget()
