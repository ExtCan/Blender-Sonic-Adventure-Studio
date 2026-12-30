# SPDX-License-Identifier: GPL-3.0-or-later
"""Turns the scene into a level of the game's: collision, objects, start.

Blender's (x, y, z) is SA's (x, z, -y), a turn that keeps faces' winding.
"""

import math

import bpy
import numpy as np
from mathutils import Matrix, Vector

from ..collision import world
from ..core import sa1
from ..game import level as level_mod

TO_SA = Matrix(((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)))
TO_SA_ARRAY = np.array(TO_SA, np.float64)
HALF_TURN = Matrix.Rotation(math.pi, 3, 'Y')
# the euler orders (of mathutils) that turn as the game turns a model, and a placed object
MODEL_ORDER, PLACED_ORDER = 'XYZ', 'YXZ'

ZONE_REACH = 30.0  # a death zone takes who is this far under it
FALL = 300.0  # how far under the lowest ground the kill plane is at most
SPRING_SPEED = 5.0  # the game's spring adds its setting to this
ITEM_5_RINGS = 2
#: the roles the game has an object for, which it draws in the marker's place
GAME_OBJECTS = {'RING', 'SPRING', 'DASH_PANEL', 'CHECKPOINT', 'HOMING_TARGET'}


def angles(turn, order):
    """A rotation in SA's axes as the game's x, y and z angles."""
    return tuple(level_mod.signed(level_mod.angle(a)) for a in turn.to_euler(order))


def heading(direction):
    """The game's angle about y for a direction in Blender's axes: 0 faces +x."""
    d = TO_SA @ direction
    return level_mod.signed(level_mod.angle(math.atan2(d.z, d.x)))


def find_start(context, settings):
    scene = context.scene
    if settings.start_object is not None and settings.start_object.name in scene.objects:
        return settings.start_object
    return next((o for o in scene.objects if getattr(o, "sas", None) and o.sas.role == 'PLAYER_START'), None)


class _Moving:
    """A moving or deforming object, and the colliders made of it: one for each kind of surface it has."""

    __slots__ = ("name", "deforms", "parts", "scale", "corners", "count", "broken")


class Stage:
    """The scene as a level.Level, and what of it moves or waits for the player."""

    def __init__(self, context, start=None, cursor=False, skip=()):
        scene = context.scene
        self.scale = scene.sas.unit_scale
        self.level = level_mod.Level()
        self.moving = []
        self.triggers = []
        self.markers = []  # names of the objects the game draws its own in place of
        self.colliders = 0
        self.lowest = None
        depsgraph = context.evaluated_depsgraph_get()
        for obj in world.shown_objects(context, scene):
            if obj.name in skip:
                continue
            role = obj.sas.role if getattr(obj, "sas", None) else 'GEOMETRY'
            if role == 'GEOMETRY':
                if world.is_collidable(obj, scene):
                    self._add_collider(obj, depsgraph)
            else:
                self._add_role(obj, role)
        self._add_kill_plane(scene)
        if start is not None and not cursor:
            place, facing = start.matrix_world.translation, start.matrix_world.to_3x3() @ Vector((0.0, 1.0, 0.0))
        else:
            place, facing = scene.cursor.location, Vector((0.0, -1.0, 0.0))
        self.level.start = self.point(place)
        self.level.start_ang = heading(facing)

    # units and axes --------------------------------------------------------
    def point(self, v):
        return tuple(TO_SA @ v / self.scale)

    def _sa_corners(self, corners):
        return corners.astype(np.float64) @ TO_SA_ARRAY.T / self.scale

    # collision ---------------------------------------------------------------
    def _add_collider(self, obj, depsgraph):
        found = world.triangles(obj, depsgraph)
        if found is None:
            return
        corners, flags = found
        flags = flags & ~sa1.LAND_DRAWN & 0xFFFFFFFF
        keep = (flags & sa1.WORLD_COLLIDES) != 0
        if not keep.any():
            return
        sides = obj.sas.solid_sides
        two_sided = sides == 'BOTH' or sides == 'AUTO' and not world.is_closed(corners)
        self.colliders += 1
        matrix = obj.evaluated_get(depsgraph).matrix_world
        motion = obj.sas.motion if obj.sas.collidable else 'STATIC'
        if motion == 'STATIC':
            m = np.array(matrix, np.float64)
            placed = self._sa_corners(corners[keep] @ m[:3, :3].T + m[:3, 3])
            if matrix.determinant() < 0.0:
                placed = placed[:, ::-1]  # mirrored: its faces turned inside out
            self.level.add_land(placed, flags[keep], two_sided)
            low = float(placed[:, :, 1].min())
        else:
            place, turn, scale = self._decompose(matrix)
            mv = _Moving()
            mv.name, mv.deforms, mv.scale, mv.corners, mv.count = obj.name, motion == 'DEFORMING', scale, corners, len(corners)
            mv.parts, mv.broken = [], False
            for f in np.unique(flags[keep]):
                pick = np.nonzero(flags == f)[0]
                mover = level_mod.Mover(obj.name, self._shaped(corners[pick], scale), int(f), two_sided, mv.deforms)
                # twice, so it starts without a speed
                mover.move(place, turn)
                mover.move(place, turn)
                self.level.movers.append(mover)
                mv.parts.append((mover, pick))
            self.moving.append(mv)
            low = place[1]
        self.lowest = low if self.lowest is None else min(self.lowest, low)

    def _decompose(self, matrix):
        place, turn, scale = matrix.decompose()
        return self.point(place), angles(TO_SA @ turn.to_matrix() @ TO_SA.transposed(), MODEL_ORDER), np.array(scale)

    def _shaped(self, corners, scale):
        """A moving object's corners with its scale in them, which the game doesn't take."""
        out = self._sa_corners(corners * scale)
        return out[:, ::-1] if np.prod(scale) < 0.0 else out

    def move(self, context, session):
        """Have the moving colliders follow their objects."""
        if not self.moving:
            return
        depsgraph = context.evaluated_depsgraph_get()
        for mv in self.moving:
            obj = bpy.data.objects.get(mv.name)
            if obj is None:
                continue
            place, turn, scale = self._decompose(obj.evaluated_get(depsgraph).matrix_world)
            reshape = mv.deforms or np.abs(scale - mv.scale).max() > 1e-5
            if mv.deforms:
                found = world.triangles(obj, depsgraph)
                # a mesh that gains or loses faces can't be followed: it keeps the shape it had
                mv.broken = found is None or len(found[0]) != mv.count
                if not mv.broken:
                    mv.corners = found[0]
            mv.scale = scale
            for mover, pick in mv.parts:
                mover.move(place, turn)
                if reshape:
                    session.reshape(mover, self._shaped(mv.corners[pick], scale))

    # objects -----------------------------------------------------------------
    def _add_role(self, obj, role):
        sas = obj.sas
        matrix = obj.matrix_world
        if role in GAME_OBJECTS:
            self.markers.append(obj.name)
            place = self.point(matrix.translation)
            turn = TO_SA @ matrix.to_quaternion().to_matrix() @ TO_SA.transposed()
            if role == 'RING':
                self.level.place("ring", place)
            elif role == 'SPRING':
                power = sas.spring_power - SPRING_SPEED
                # a spring that holds the player's control back sends it along its axis, whichever way that is
                kind = "spring_b" if sas.spring_lock_steps > 0 else "spring"
                self.level.place(kind, place, angles(turn, PLACED_ORDER), (float(sas.spring_lock_steps), power, 0.0))
            elif role == 'DASH_PANEL':
                self.level.place("dash_panel", place, angles(turn @ HALF_TURN, PLACED_ORDER), (sas.dash_speed, 0.0, 0.0))
            elif role == 'CHECKPOINT':
                self.level.place("checkpoint", place, angles(turn, PLACED_ORDER))
            else:
                self.level.place("item_box_air", place, (0, 0, 0), (ITEM_5_RINGS, 0.0, 0.0))
        elif role == 'TRIGGER':
            self.triggers.append(world.RoleVolume(obj))
        elif role == 'DEATH_ZONE':
            self._add_zone(world.RoleVolume(obj))

    def _add_zone(self, volume):
        """A death zone's volume, as surfaces close enough for the game to find who is between them."""
        corners = [np.array(self.point(c)) for c in volume.corners()]
        # the box's axis nearest to upright runs from its floor to its roof
        axis = max(range(3), key=lambda i: abs(volume.matrix.col[i].xyz.normalized().z))
        a, b = [1 << i for i in range(3) if i != axis]
        floor, roof = 0, 1 << axis
        if corners[roof][1] < corners[floor][1]:
            floor, roof = roof, floor
        ring = (0, a, a | b, b)
        low, high = (np.array([corners[end | r] for r in ring]) for end in (floor, roof))
        tall = float((high - low)[:, 1].max())
        count = max(1, math.ceil(tall / ZONE_REACH))
        for i in range(count):
            q = high + (low - high) * (i / count)
            self.level.zones.append(np.array([(q[0], q[1], q[2]), (q[0], q[2], q[3])]))

    def _add_kill_plane(self, scene):
        if not scene.sas.use_kill_height:
            return
        height = scene.sas.kill_height
        if self.lowest is not None:
            height = max(height, self.lowest - FALL)
        far = 30000.0
        q = [(-far, height, -far), (-far, height, far), (far, height, far), (far, height, -far)]
        self.level.zones.append(np.array([(q[0], q[1], q[2]), (q[0], q[2], q[3])]))

    # triggers ------------------------------------------------------------------
    def touched(self, center, radius):
        """The names of the triggers the player has just come to touch."""
        out = []
        point = TO_SA.transposed() @ Vector(center) * self.scale
        for t in self.triggers:
            obj = bpy.data.objects.get(t.name)
            if obj is None:
                continue
            t.set_matrix(obj.matrix_world)
            inside = t.contains_sphere(point, radius * self.scale)
            if inside and not t.used:
                out.append(t.name)
            # one that fires again waits for the player to leave
            t.used = inside or t.used and obj.sas.trigger_once
        return out

    def stats(self):
        s = self.level.stats
        moving = sum(len(m.corners) for m in self.level.movers)
        text = "%d colliders, %d triangles, %d objects" % (self.colliders, s.get("triangles", 0) + moving, len(self.level.placed))
        if "thinned" in s:
            text += ". Too dense for the game in places: it gets %d triangles" % (s["thinned"] + moving)
        return text
