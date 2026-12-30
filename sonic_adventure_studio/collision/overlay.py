# SPDX-License-Identifier: GPL-3.0-or-later
"""Viewport overlay: collidable faces tinted by their SA1 surface type."""

import bpy
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix

from ..core import sa1
from . import props as cprops

#: how much nearer to the eye the tint lies than its own faces, so that it doesn't flicker against them: a part of the
#: distance, as a depth buffer's own steps grow with it. The rest is a few of those steps, for what is far away
NEARER = 0.997
DEPTH_BIAS = 2e-7
FLAT_BIAS = 2e-5  # of the whole depth of a view without perspective, whose steps are all alike

#: play mode hides the tint, which would cover the feet of whatever stands on it
playing = False

_handle = None
_cache = {}      # object name -> (key, batch, edge_batch)
_dirty_all = False


def mark_dirty(name=None):
    global _dirty_all
    if name is None:
        _dirty_all = True
        _cache.clear()
    else:
        _cache.pop(name, None)
    try:
        from ..core import compat
        compat.tag_redraw_all_3d()
    except Exception:  # pylint: disable=broad-except
        pass


def _face_color(obj, mat, flags, alpha):
    if not flags:
        return None
    r, g, b = sa1.surface_type_color(cprops.face_surface(obj, mat, flags))
    return (r, g, b, alpha)


def _object_flags_fn(obj, use_saio):
    from ..core import saio_bridge
    saio = saio_bridge.object_flags_if_saio_only(obj) if use_saio else None
    if saio is not None:
        return lambda _mat: saio
    return lambda mat: cprops.object_face_flags(obj, mat)


def _build(obj, depsgraph, alpha, use_saio):
    ob_eval = obj.evaluated_get(depsgraph)
    try:
        mesh = ob_eval.to_mesh()
    except RuntimeError:
        return None
    if mesh is None:
        return None
    try:
        mesh.calc_loop_triangles()
        flags_of = _object_flags_fn(obj, use_saio)
        slots = ob_eval.material_slots
        colors_by_mi = {}
        pos = []
        col = []
        verts = mesh.vertices
        for tri in mesh.loop_triangles:
            mi = tri.material_index
            c = colors_by_mi.get(mi, False)
            if c is False:
                mat = slots[mi].material if mi < len(slots) else None
                c = _face_color(obj, mat, flags_of(mat), alpha)
                colors_by_mi[mi] = c
            if c is None:
                continue
            n = tri.normal * 0.002
            for vi in tri.vertices:
                pos.append(tuple(verts[vi].co + n))
                col.append(c)
        if not pos:
            return None
        shader = gpu.shader.from_builtin('SMOOTH_COLOR')
        return batch_for_shader(shader, 'TRIS', {"pos": pos, "color": col})
    finally:
        ob_eval.to_mesh_clear()


def _object_key(obj):
    mats = tuple(s.material.name if s.material else "" for s in obj.material_slots)
    sas = obj.sas
    mat_tags = []
    for s in obj.material_slots:
        m = s.material
        if m is not None and getattr(m, "sas_surface", None) is not None:
            mat_tags.append((m.sas_surface.surface, tuple(m.sas_surface.custom_flags)))
    return (mats, tuple(mat_tags), sas.collidable, sas.default_surface, tuple(sas.custom_flags),
            sas.use_material_tags, sas.use_extra_flags, tuple(sas.extra_flags), sas.role)


def draw():
    context = bpy.context
    scene = context.scene
    sas = getattr(scene, "sas", None)
    if sas is None or not sas.show_surfaces or playing:
        return
    space = context.space_data
    if space is not None and getattr(space, "overlay", None) is not None and not space.overlay.show_overlays:
        return
    depsgraph = context.evaluated_depsgraph_get()
    shader = gpu.shader.from_builtin('SMOOTH_COLOR')
    proj = gpu.matrix.get_projection_matrix()
    if proj[3][3] == 0.0:  # with perspective, a scene smaller about the eye looks the same
        biased = proj @ Matrix.Diagonal((NEARER, NEARER, NEARER, 1.0))
        biased[2] = biased[2] - DEPTH_BIAS * biased[3]
    else:
        biased = proj.copy()
        biased[2] = proj[2] - FLAT_BIAS * proj[3]
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('LESS_EQUAL')
    gpu.state.depth_mask_set(False)
    try:
        with gpu.matrix.push_pop_projection():
            gpu.matrix.load_projection_matrix(biased)
            _draw_objects(scene, context.view_layer, depsgraph, shader,
                          sas.surface_alpha, sas.use_saio_flags)
    finally:
        gpu.state.depth_mask_set(True)
        gpu.state.depth_test_set('NONE')
        gpu.state.blend_set('NONE')


def _draw_objects(scene, view_layer, depsgraph, shader, alpha, use_saio):
    from .world import is_collidable
    for obj in scene.objects:
        if obj.type != 'MESH' or not obj.visible_get(view_layer=view_layer):
            continue
        if not is_collidable(obj, scene):
            continue
        key = (_object_key(obj), alpha)
        cached = _cache.get(obj.name)
        if cached is None or cached[0] != key:
            batch = _build(obj, depsgraph, alpha, use_saio)
            cached = (key, batch)
            _cache[obj.name] = cached
        batch = cached[1]
        if batch is None:
            continue
        with gpu.matrix.push_pop():
            gpu.matrix.multiply_matrix(obj.matrix_world)
            shader.bind()
            batch.draw(shader)


@bpy.app.handlers.persistent
def _on_depsgraph(scene, depsgraph):
    if not _cache:
        return
    for update in depsgraph.updates:
        idb = update.id
        if isinstance(idb, bpy.types.Object) and update.is_updated_geometry:
            _cache.pop(idb.original.name if hasattr(idb, "original") else idb.name, None)
        elif isinstance(idb, (bpy.types.Mesh, bpy.types.Material)):
            _cache.clear()
            return


@bpy.app.handlers.persistent
def _on_load(_dummy):
    _cache.clear()


def register():
    global _handle
    if _handle is None:
        _handle = bpy.types.SpaceView3D.draw_handler_add(draw, (), 'WINDOW', 'POST_VIEW')
    if _on_depsgraph not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)


def unregister():
    global _handle
    if _handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handle, 'WINDOW')
        _handle = None
    if _on_depsgraph in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph)
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    _cache.clear()
