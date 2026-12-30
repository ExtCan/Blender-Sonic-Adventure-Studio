# SPDX-License-Identifier: GPL-3.0-or-later
"""What in a scene collides: its triangles with their SA1 flags, and the
volumes of objects that have a role."""

import bpy
import numpy as np
from mathutils import Vector

from ..core import saio_bridge
from . import props as cprops


class RoleVolume:
    """The box around an object with a role, turned as the object is."""

    __slots__ = ("name", "role", "matrix", "matrix_inv", "bmin", "bmax", "used")

    def __init__(self, obj):
        self.name = obj.name
        self.role = obj.sas.role
        if obj.type == 'EMPTY':
            size = obj.empty_display_size
            self.bmin = Vector((-size, -size, -size))
            self.bmax = Vector((size, size, size))
        else:
            box = [Vector(c) for c in obj.bound_box]
            self.bmin = Vector(min(c[i] for c in box) for i in range(3))
            self.bmax = Vector(max(c[i] for c in box) for i in range(3))
        self.used = False
        self.set_matrix(obj.matrix_world)

    def set_matrix(self, matrix):
        self.matrix = matrix.copy()
        self.matrix_inv = matrix.inverted_safe()

    def corners(self):
        """The box's corners in the world, (x, y, z) low or high by the bits 1, 2, 4 of their index."""
        ends = (self.bmin, self.bmax)
        return [self.matrix @ Vector(ends[i >> axis & 1][axis] for axis in range(3)) for i in range(8)]

    def contains_sphere(self, point, radius):
        """Whether a sphere (world space, Blender units) touches the box."""
        p = self.matrix_inv @ point
        near = Vector(min(max(p[i], self.bmin[i]), self.bmax[i]) for i in range(3))
        return (self.matrix @ near - point).length <= radius


def is_collidable(obj, scene=None):
    if obj.type not in {'MESH', 'CURVE', 'SURFACE', 'META', 'FONT'}:
        return False
    sas = getattr(obj, "sas", None)
    if sas is not None and sas.role != 'GEOMETRY':
        return False
    if sas is not None and sas.collidable:
        return True
    if scene is None:
        scene = bpy.context.scene
    if scene is not None and scene.sas.use_saio_flags:
        return saio_bridge.object_flags_if_saio_only(obj) is not None
    return False


def triangles(obj, depsgraph):
    """(corners (n, 3, 3) in the object's space, SA1 flags (n,)) of a collidable object as modified, or None."""
    obj_eval = obj.evaluated_get(depsgraph)
    try:
        mesh = obj_eval.to_mesh()
    except RuntimeError:
        return None
    if mesh is None:
        return None
    try:
        mesh.calc_loop_triangles()
        count = len(mesh.loop_triangles)
        if not count:
            return None
        points = np.empty(len(mesh.vertices) * 3, np.float32)
        mesh.vertices.foreach_get("co", points)
        index = np.empty(count * 3, np.int32)
        mesh.loop_triangles.foreach_get("vertices", index)
        slot = np.empty(count, np.int32)
        mesh.loop_triangles.foreach_get("material_index", slot)
        saio = saio_bridge.object_flags_if_saio_only(obj)
        flags = np.zeros(count, np.int64)
        for i in np.unique(slot):
            if saio is not None:
                f = saio
            else:
                slots = obj_eval.material_slots
                f = cprops.object_face_flags(obj, slots[i].material if i < len(slots) else None)
            flags[slot == i] = f
        return points.reshape(-1, 3)[index].reshape(-1, 3, 3), flags
    finally:
        obj_eval.to_mesh_clear()


def is_closed(corners):
    """Whether triangles (n, 3, 3) shut a space in, all facing one way: each edge has its other side."""
    flat = corners.reshape(-1, 3)
    size = max(float(np.ptp(flat, axis=0).max()), 1e-9)
    _points, index = np.unique(np.round(flat / size * 1e5).astype(np.int64), axis=0, return_inverse=True)
    tri = np.asarray(index).reshape(-1, 3)
    a = np.concatenate([tri[:, 0], tri[:, 1], tri[:, 2]]).astype(np.int64)
    b = np.concatenate([tri[:, 1], tri[:, 2], tri[:, 0]]).astype(np.int64)
    keep = a != b
    a, b = a[keep], b[keep]
    n = int(tri.max()) + 1
    one, other = np.sort(a * n + b), np.sort(b * n + a)
    return bool(len(one)) and bool((one == other).all()) and bool((np.diff(one) > 0).all())


def shown_objects(context, scene=None):
    """The scene's objects that take part in play: those shown, or all with Collide Hidden."""
    scene = scene or context.scene
    for obj in scene.objects:
        if scene.sas.collide_hidden or obj.visible_get(view_layer=context.view_layer):
            yield obj
