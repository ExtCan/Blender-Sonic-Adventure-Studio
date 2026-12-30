# SPDX-License-Identifier: GPL-3.0-or-later
"""Sonic Adventure (SA1) game facts used across Sonic Adventure Studio.

Everything here comes from the SA1 decompilation (reshaped/sonic-adventure):

* surface flags          src/collision/world.h
* character constants    src/player/player.c  (character_constants[])
* event API conventions  src/event/play.h, src/event/event.h
* camera conventions     src/event/play.c     (event_camera_aim)
* music ids              src/sound/stream.h

This module has no bpy dependency so it can be unit tested outside Blender.
"""

import math

from mathutils import Euler, Matrix, Vector

# --------------------------------------------------------------------------
# Time and angles
# --------------------------------------------------------------------------

#: game logic steps per second in play. "A normal 30 fps frame does this twice."
STEPS_PER_SECOND = 60
#: and in an event, whose frames take one step each (event_enter: frame_pacing_init(2, 1)). a motion advances by its
#: speed at each
EVENT_STEPS_PER_SECOND = 30
#: a Ninja Angle: 0x10000 is one full turn.
ANGLE_TURN = 0x10000
TAU = math.pi * 2.0


def rad_to_ang(radians):
    """Radians to a Ninja Angle (0..0xffff)."""
    return int(round(radians * ANGLE_TURN / TAU)) & 0xFFFF


def ang_to_rad(ang):
    """Ninja Angle (any int, wraps) to signed radians in (-pi, pi]."""
    a = int(ang) & 0xFFFF
    if a > 0x8000:
        a -= 0x10000
    return a * TAU / ANGLE_TURN


def ang_hex(ang):
    """Format an angle the way the decomp writes it: 0x0627."""
    return "0x%04x" % (int(ang) & 0xFFFF)


def rad_to_ang8(radians):
    """Radians to an event path point angle: Sint8, 256ths of a turn."""
    a = int(round(radians * 256.0 / TAU)) & 0xFF
    return a - 256 if a > 127 else a


def ang8_to_rad(ang8):
    return int(ang8) * TAU / 256.0


# --------------------------------------------------------------------------
# Coordinates
#
# SA1 is Y-up. Blender is Z-up. Sonic Adventure Blender I/O converts
# SA (x, y, z) <-> Blender (x, -z, y), so we do exactly the same, which keeps
# levels and models imported with SAIO lined up with SAS output.
# --------------------------------------------------------------------------

#: maps a Blender vector to SA axes:  sa = B2S @ blender
B2S = Matrix(((1.0, 0.0, 0.0),
              (0.0, 0.0, 1.0),
              (0.0, -1.0, 0.0)))
#: maps an SA vector to Blender axes: blender = S2B @ sa
S2B = B2S.transposed()


def to_sa(vec_blender, scale=1.0):
    """Blender position (Blender units) to SA position (SA units)."""
    return Vector((vec_blender[0], vec_blender[2], -vec_blender[1])) / scale


def to_blender(vec_sa, scale=1.0):
    """SA position (SA units) to Blender position (Blender units)."""
    return Vector((vec_sa[0], -vec_sa[2], vec_sa[1])) * scale


def sa_dir_to_blender(vec_sa):
    return Vector((vec_sa[0], -vec_sa[2], vec_sa[1]))


def blender_dir_to_sa(vec_b):
    return Vector((vec_b[0], vec_b[2], -vec_b[1]))


# --- Cameras ---------------------------------------------------------------
#
# An SA1 event camera has angles (x, y, z). event_camera_aim gives
#   ang.y = atan2(from.x - to.x, from.z - to.z)
#   ang.x = atan2(to.y - from.y, horizontal distance)
# so the camera's world rotation is  Ry(ang.y) * Rx(ang.x) * Rz(ang.z)
# (looking down -Z, up +Y), which is mathutils Euler order 'ZXY'.
# A Blender camera also looks down its local -Z with +Y up, so the local
# frames agree and only the world axes need converting.


def camera_matrix_to_sa(matrix_world, scale=1.0):
    """Blender camera world matrix -> (SA position, (ang_x, ang_y, ang_z))."""
    loc, rot, _scl = matrix_world.decompose()
    r_sa = B2S @ rot.to_matrix()
    eul = r_sa.to_euler('ZXY')
    pos = to_sa(loc, scale)
    return pos, (rad_to_ang(eul.x), rad_to_ang(eul.y), rad_to_ang(eul.z))


def sa_camera_to_matrix(pos_sa, angles, scale=1.0):
    """SA camera position and angles -> Blender camera world matrix."""
    ax, ay, az = (ang_to_rad(a) for a in angles)
    r_sa = Euler((ax, ay, az), 'ZXY').to_matrix()
    r_b = S2B @ r_sa
    return Matrix.LocRotScale(to_blender(pos_sa, scale), r_b.to_quaternion(), Vector((1, 1, 1)))


def sa_camera_euler_continuous(matrix_world, previous=None):
    """Blender Euler (XYZ) for a camera matrix, kept continuous with previous."""
    eul = matrix_world.to_euler('XYZ', previous) if previous is not None else matrix_world.to_euler('XYZ')
    return eul


# --- Actors ------------------------------------------------------------------
#
# Actors and path points turn as njRotateXYZ turns by their angles: the
# matrix is post-multiplied X, then Y, then Z, so a vertex turns about Z
# first. In mathutils terms that is Euler order 'ZYX' in SA space.


def object_matrix_to_sa_angles(matrix_world):
    """Blender object rotation -> SA (ang_x, ang_y, ang_z) for an actor."""
    rot = matrix_world.to_3x3().normalized()
    r_sa = B2S @ rot @ S2B
    eul = r_sa.to_euler('ZYX')
    return rad_to_ang(eul.x), rad_to_ang(eul.y), rad_to_ang(eul.z)


def sa_angles_to_rotation(angles):
    """SA actor angles -> Blender 3x3 rotation matrix."""
    ax, ay, az = (ang_to_rad(a) for a in angles)
    r_sa = Euler((ax, ay, az), 'ZYX').to_matrix()
    return S2B @ r_sa @ B2S


# An event actor (src/event/event.c) is drawn turned by njRotateZ(ang.z),
# njRotateX(ang.x), njRotateY(0x8000 - ang.y): mathutils order 'YXZ' with
# the y angle taken from a half turn. event_place_actor and event_move_turn
# set ang as it is; event_set_ang and event_create_player set ang.y to a
# quarter turn less the y they are given (0x4000 - y).


def actor_matrix_to_task_angles(matrix_world):
    """Blender object rotation -> the task angles an event actor draws with."""
    rot = matrix_world.to_3x3().normalized()
    r_sa = B2S @ rot @ S2B
    eul = r_sa.to_euler('YXZ')
    return rad_to_ang(eul.x), rad_to_ang(math.pi - eul.y), rad_to_ang(eul.z)


def task_angles_to_actor_rotation(angles):
    """An event actor's task angles -> Blender 3x3 rotation matrix."""
    ax, ay, az = (ang_to_rad(a) for a in angles)
    r_sa = Euler((ax, math.pi - ay, az), 'YXZ').to_matrix()
    return S2B @ r_sa @ B2S


def set_ang_y(task_ang_y):
    """The y to pass event_set_ang / event_create_player for a task ang.y."""
    return (0x4000 - int(task_ang_y)) & 0xFFFF


def object_matrix_to_sa_angles8(matrix_world):
    """Like object_matrix_to_sa_angles, but as event path Sint8 angles."""
    rot = matrix_world.to_3x3().normalized()
    r_sa = B2S @ rot @ S2B
    eul = r_sa.to_euler('ZYX')
    return rad_to_ang8(eul.x), rad_to_ang8(eul.y), rad_to_ang8(eul.z)


# --- Players -------------------------------------------------------------------
#
# A player's heading ang.y faces (cos a, 0, sin a) in SA space: it moves
# along njRotateY(-ang.y) of +x, and an event run aims with atan2(to.z, to.x).
# The model is drawn turned by njRotateY(0x8000 - ang.y), so SA1 player models
# face their local -x, and SAIO (which keeps x) imports them facing Blender -X.

FORWARD_AXES = {
    '-Y': Vector((0.0, -1.0, 0.0)),
    '+Y': Vector((0.0, 1.0, 0.0)),
    '+X': Vector((1.0, 0.0, 0.0)),
    '-X': Vector((-1.0, 0.0, 0.0)),
}


def heading_from_matrix(matrix_world, forward_axis='-X'):
    """Player heading (SA Angle) from a Blender object's facing direction."""
    fwd = matrix_world.to_3x3() @ FORWARD_AXES.get(forward_axis, FORWARD_AXES['-X'])
    d = blender_dir_to_sa(fwd)
    if abs(d.x) < 1e-9 and abs(d.z) < 1e-9:
        return 0
    return rad_to_ang(math.atan2(d.z, d.x))


def blender_yaw_for_heading(heading, forward_axis='-X'):
    """Blender Z rotation that makes an object face an SA player heading."""
    a = ang_to_rad(heading)
    d_b = sa_dir_to_blender(Vector((math.cos(a), 0.0, math.sin(a))))
    f = FORWARD_AXES.get(forward_axis, FORWARD_AXES['-X'])
    return math.atan2(d_b.y, d_b.x) - math.atan2(f.y, f.x)


# --- Field of view -------------------------------------------------------------
#
# njSetPerspective sets the screen distance to w / (2 tan(ang / 2)): the SA1
# angle of view is horizontal.


def horizontal_fov(cam_data, scene):
    """Horizontal angle of view (radians) of a Blender camera in a scene."""
    r = scene.render
    aspect = (r.resolution_x * r.pixel_aspect_x) / max(1e-6, r.resolution_y * r.pixel_aspect_y)
    fit = cam_data.sensor_fit
    if fit == 'AUTO':
        if aspect >= 1.0:
            return 2.0 * math.atan(cam_data.sensor_width / (2.0 * cam_data.lens))
        vfov = 2.0 * math.atan(cam_data.sensor_width / (2.0 * cam_data.lens))
        return 2.0 * math.atan(math.tan(vfov / 2.0) * aspect)
    if fit == 'HORIZONTAL':
        return 2.0 * math.atan(cam_data.sensor_width / (2.0 * cam_data.lens))
    vfov = 2.0 * math.atan(cam_data.sensor_height / (2.0 * cam_data.lens))
    return 2.0 * math.atan(math.tan(vfov / 2.0) * aspect)


def lens_for_horizontal_fov(cam_data, scene, hfov):
    """Lens (mm) giving a horizontal angle of view on a Blender camera."""
    r = scene.render
    aspect = (r.resolution_x * r.pixel_aspect_x) / max(1e-6, r.resolution_y * r.pixel_aspect_y)
    hfov = min(max(hfov, math.radians(1.0)), math.radians(179.0))
    fit = cam_data.sensor_fit
    if fit == 'AUTO' and aspect >= 1.0 or fit == 'HORIZONTAL':
        return cam_data.sensor_width / (2.0 * math.tan(hfov / 2.0))
    vfov = 2.0 * math.atan(math.tan(hfov / 2.0) / aspect)
    sensor = cam_data.sensor_width if fit == 'AUTO' else cam_data.sensor_height
    return sensor / (2.0 * math.tan(vfov / 2.0))


# --------------------------------------------------------------------------
# Surface flags (struct world_object.flags / land entry flags)
# --------------------------------------------------------------------------

class SurfaceFlag:
    __slots__ = ("key", "bit", "label", "decomp", "saio", "description", "gameplay")

    def __init__(self, key, bit, label, decomp, saio, description, gameplay=True):
        self.key = key
        self.bit = bit
        self.label = label
        self.decomp = decomp
        self.saio = saio
        self.description = description
        self.gameplay = gameplay


SURFACE_FLAGS = (
    SurfaceFlag("SOLID", 0x1, "Solid", "WORLD_SOLID", "sf_solid",
                "What a player stands on and runs into"),
    SurfaceFlag("WATER", 0x2, "Water", "WORLD_WATER", "sf_water",
                "Water: a player swims in it, and a carried thing falls through it"),
    SurfaceFlag("GRIP_LEAST", 0x4, "No Grip (Ice)", "WORLD_GRIP_LEAST", "sf_no_friction",
                "The ground a player grips least: they slide on it"),
    SurfaceFlag("GRIP_LOW", 0x8, "Low Grip", "WORLD_GRIP_LOW", "sf_no_acceleration",
                "Ground with little grip: a player slides on it"),
    SurfaceFlag("SAND", 0x10, "Sand", "WORLD_SAND", "sf_low_acceleration",
                "Sand, which a board throws up and a player grips half as well"),
    SurfaceFlag("FAR", 0x20, "Draw Far", "LAND_FAR", "sf_use_sky_draw_distance",
                "Drawn out to Ninja's far clip instead of the land's clip", False),
    SurfaceFlag("CANNOT_LAND", 0x40, "Cannot Land", None, "sf_cannot_land",
                "A player cannot stand on it (SAS treats it as a wall)"),
    SurfaceFlag("GRIP_HIGH", 0x80, "High Grip", "WORLD_GRIP_HIGH", "sf_increased_acceleration",
                "Ground a player grips more than most"),
    SurfaceFlag("DIGGABLE", 0x100, "Diggable", "WORLD_DIGGABLE", "sf_diggable",
                "Ground Knuckles can dig into, unless it also moves"),
    SurfaceFlag("UNKNOWN9", 0x200, "Unknown 0x200", None, "sf_sa1_unknown9",
                "Unknown SA1 flag, kept for round trips", False),
    SurfaceFlag("WATERFALL", 0x400, "Waterfall", None, "sf_waterfall",
                "Waterfall", False),
    SurfaceFlag("UNKNOWN11", 0x800, "Unknown 0x800", None, "sf_sa1_unknown11",
                "Unknown SA1 flag, kept for round trips", False),
    SurfaceFlag("UNCLIMBABLE", 0x1000, "Unclimbable", "WORLD_UNCLIMBABLE", "sf_unclimbable",
                "A gliding Knuckles bounces off it rather than climbing"),
    SurfaceFlag("CHAOS0_LAND", 0x2000, "Chaos 0 Land", None, "sf_chaos0_land",
                "Ground Chaos 0 lands on", False),
    SurfaceFlag("NO_SLOPE", 0x4000, "Stairs (No Slope)", "WORLD_NO_SLOPE", "sf_stairs",
                "A player runs on it as if level, standing square to it at any slope"),
    SurfaceFlag("UNKNOWN15", 0x8000, "Unknown 0x8000", None, "sf_sa1_unknown15",
                "Unknown SA1 flag, kept for round trips", False),
    SurfaceFlag("HURTS", 0x10000, "Hurts", "WORLD_HURTS", "sf_hurt",
                "Ground that hurts a player"),
    SurfaceFlag("CLING", 0x20000, "Cling", "WORLD_CLING", "sf_tube_acceleration",
                "A player clings to it at any slope and falls into it, not along gravity"),
    SurfaceFlag("UNKNOWN18", 0x40000, "Unknown 0x40000", None, "sf_low_depth",
                "Unknown SA1 flag (SAIO's Low Depth), kept for round trips", False),
    SurfaceFlag("UNKNOWN19", 0x80000, "Unknown 0x80000", None, "sf_sa1_unknown19",
                "Unknown SA1 flag, kept for round trips", False),
    SurfaceFlag("FOOTPRINTS", 0x100000, "Footprints", "WORLD_FOOTPRINTS", "sf_footprints",
                "Ground that takes footprints"),
    SurfaceFlag("DEFLECT", 0x200000, "Deflect", "WORLD_DEFLECT", "sf_accelerate",
                "Turns a player who runs into it aside at any speed, never crashing them"),
    SurfaceFlag("THICK_LIQUID", 0x400000, "Thick Liquid", "WORLD_THICK_LIQUID", "sf_water_collision",
                "A liquid thicker than water: it holds a player back more"),
    SurfaceFlag("STEER_DOWNHILL", 0x800000, "Steer Downhill", None, "sf_gravity",
                "The ground steers a running player downhill and lets them turn at full speed"),
    SurfaceFlag("NO_ZWRITE", 0x1000000, "No Z Write", None, "sf_no_zwrite",
                "Drawn without writing depth", False),
    SurfaceFlag("DRAW_BY_MESH", 0x2000000, "Draw By Mesh", None, "sf_draw_by_mesh",
                "Drawn mesh by mesh", False),
    SurfaceFlag("MANIPULATION", 0x4000000, "Enable Manipulation", None, "sf_enable_manipulation",
                "Enable manipulation", False),
    SurfaceFlag("MOVES", 0x8000000, "Dynamic (Moves)", "WORLD_MOVES", "sf_dynamic_collision",
                "Moves or changes shape: its collision mesh is made again each step"),
    SurfaceFlag("TURNED", 0x10000000, "Turned Bounds", "WORLD_TURNED", "sf_transform_bounds",
                "Turned, with its model's center off its origin: the game turns that center "
                "before measuring to it", False),
    SurfaceFlag("SIZE_LARGE", 0x20000000, "Size: Large", "WORLD_LARGE", "sf_bounds_radius_small",
                "Low bit of the object's size (WORLD_SIZE); with Size: Medium it is small", False),
    SurfaceFlag("SIZE_MEDIUM", 0x40000000, "Size: Medium", "WORLD_MEDIUM", "sf_bounds_radius_tiny",
                "High bit of the object's size (WORLD_SIZE); with Size: Large it is small", False),
)

SURFACE_FLAG_BY_KEY = {f.key: f for f in SURFACE_FLAGS}
SURFACE_FLAG_BY_SAIO = {f.saio: f for f in SURFACE_FLAGS if f.saio}

WORLD_SOLID = 0x1
WORLD_WATER = 0x2
WORLD_GRIP_LEAST = 0x4
WORLD_GRIP_LOW = 0x8
WORLD_SAND = 0x10
WORLD_CANNOT_LAND = 0x40
WORLD_GRIP_HIGH = 0x80
WORLD_DIGGABLE = 0x100
WORLD_UNCLIMBABLE = 0x1000
WORLD_NO_SLOPE = 0x4000
WORLD_HURTS = 0x10000
WORLD_CLING = 0x20000
WORLD_FOOTPRINTS = 0x100000
WORLD_DEFLECT = 0x200000
WORLD_THICK_LIQUID = 0x400000
WORLD_STEER_DOWNHILL = 0x800000
WORLD_MOVES = 0x08000000
WORLD_LIQUID = WORLD_WATER | WORLD_THICK_LIQUID
WORLD_SLIPPERY = WORLD_GRIP_LEAST | WORLD_GRIP_LOW | WORLD_SAND
WORLD_COLLIDES = WORLD_SOLID | WORLD_LIQUID
LAND_DRAWN = 0x80000000


def flags_to_names(flags):
    return [f.decomp or f.key for f in SURFACE_FLAGS if flags & f.bit]


# --------------------------------------------------------------------------
# Surface types: what a material tag means in flags, plus cosmetic info
# --------------------------------------------------------------------------

# key, label, description, flags, debug colour (r, g, b), icon
SURFACE_TYPES = (
    ("DEFAULT", "Default", "Plain solid ground", WORLD_SOLID, (0.55, 0.55, 0.6), 'MESH_PLANE'),
    ("GRASS", "Grass", "Solid grass", WORLD_SOLID, (0.30, 0.70, 0.25), 'STRANDS'),
    ("DIRT", "Dirt", "Solid dirt that takes footprints", WORLD_SOLID | WORLD_FOOTPRINTS, (0.55, 0.38, 0.22), 'MOD_DISPLACE'),
    ("STONE", "Stone / Concrete", "Solid stone or concrete", WORLD_SOLID, (0.62, 0.62, 0.58), 'MESH_CUBE'),
    ("METAL", "Metal", "Solid metal", WORLD_SOLID, (0.50, 0.60, 0.72), 'MOD_BUILD'),
    ("WOOD", "Wood", "Solid wood", WORLD_SOLID, (0.62, 0.45, 0.25), 'OUTLINER_OB_FORCE_FIELD'),
    ("SAND", "Sand", "Sand: half grip and footprints", WORLD_SOLID | WORLD_SAND | WORLD_FOOTPRINTS, (0.90, 0.80, 0.50), 'SEQ_HISTOGRAM'),
    ("SNOW", "Snow", "Snow: low grip and footprints", WORLD_SOLID | WORLD_GRIP_LOW | WORLD_FOOTPRINTS, (0.92, 0.95, 1.00), 'FREEZE'),
    ("ICE", "Ice", "Ice: the least grip", WORLD_SOLID | WORLD_GRIP_LEAST, (0.55, 0.85, 1.00), 'FREEZE'),
    ("GRIPPY", "High Grip", "Ground a player grips more than most", WORLD_SOLID | WORLD_GRIP_HIGH, (0.85, 0.55, 0.20), 'SNAP_ON'),
    ("STAIRS", "Stairs", "Run on it as if level at any slope", WORLD_SOLID | WORLD_NO_SLOPE, (0.75, 0.70, 0.50), 'LINENUMBERS_ON'),
    ("CLING", "Cling Wall", "Stick to it at any slope (Lost World walls)", WORLD_SOLID | WORLD_CLING, (0.70, 0.35, 0.85), 'MOD_SHRINKWRAP'),
    ("SPEED", "Speed Path", "Steers a running player downhill", WORLD_SOLID | WORLD_STEER_DOWNHILL, (0.20, 0.90, 0.90), 'FORWARD'),
    ("HURT", "Hurt", "Lava, spikes, electricity", WORLD_SOLID | WORLD_HURTS, (0.95, 0.20, 0.15), 'ERROR'),
    ("DEFLECT", "Deflect", "Turns a player aside, never crashing them", WORLD_SOLID | WORLD_DEFLECT, (0.95, 0.85, 0.20), 'MOD_PHYSICS'),
    ("NO_LAND", "Cannot Land", "Solid, but nobody can stand on it", WORLD_SOLID | WORLD_CANNOT_LAND, (0.40, 0.40, 0.40), 'CANCEL'),
    ("WATER", "Water", "Swim in it", WORLD_WATER, (0.15, 0.40, 0.95), 'MOD_FLUIDSIM'),
    ("THICK_LIQUID", "Thick Liquid", "Mud, quicksand: holds a player back more", WORLD_THICK_LIQUID, (0.45, 0.30, 0.15), 'MOD_FLUID'),
    ("NONE", "Pass Through", "No collision for these faces", 0, (0.0, 0.0, 0.0), 'GHOST_ENABLED'),
    ("CUSTOM", "Custom Flags", "Pick the SA1 flags yourself", WORLD_SOLID, (1.0, 1.0, 1.0), 'PREFERENCES'),
)

SURFACE_TYPE_BY_KEY = {t[0]: t for t in SURFACE_TYPES}


def surface_type_flags(key):
    t = SURFACE_TYPE_BY_KEY.get(key)
    return t[3] if t else WORLD_SOLID


def surface_type_color(key):
    t = SURFACE_TYPE_BY_KEY.get(key)
    return t[4] if t else (1.0, 0.0, 1.0)


def surface_type_for_flags(flags):
    """Best surface type for a set of flags (exact match first)."""
    for t in SURFACE_TYPES:
        if t[0] != "CUSTOM" and t[3] == flags:
            return t[0]
    return "CUSTOM"


# --------------------------------------------------------------------------
# Characters
# --------------------------------------------------------------------------

CONSTANT_FIELDS = (
    "jump_hold_steps", "snap", "speed_limit", "fall_limit", "top_speed", "push_speed",
    "jump_speed", "launch_speed", "slide_speed", "trot_speed", "running_speed",
    "sprint_speed", "crash_speed", "full_speed", "jump_hold_speed", "ground_accel",
    "air_accel", "ground_drag", "brake_drag", "air_brake", "air_resist",
    "resist_x", "resist_y", "resist_z", "moving_grip", "side_grip", "still_grip",
    "unk_6c", "radius", "height", "gravity", "eye_height", "center_y",
)

_RAW_CONSTANTS = {
    # character_constants[] in src/player/player.c, resist expanded to x, y, z
    "SONIC": (60, 2.0, 16.0, 16.0, 3.0, 0.6, 1.66, 3.0, 0.23, 0.46, 1.39, 2.3, 3.7, 5.09, 0.076,
              0.05, 0.031, -0.06, -0.18, -0.17, -0.028, -0.008, -0.01, -0.4, -0.1, -0.6, -0.2825, 0.3,
              4.0, 10.0, 0.08, 7.0, 5.4),
    "EGGMAN": (60, 3.0, 16.0, 16.0, 3.0, 1.0, 1.66, 3.0, 0.23, 0.46, 1.39, 2.3, 3.7, 5.09, 0.076,
               0.06, 0.031, -0.06, -0.18, -0.17, -0.028, -0.008, -0.01, -0.4, -0.1, -0.6, -0.3375, 0.3,
               8.5, 18.0, 0.08, 7.0, 5.3),
    "TAILS": (60, 1.5, 16.0, 16.0, 2.0, 0.6, 1.66, 3.0, 0.23, 0.46, 1.39, 2.8, 3.7, 5.09, 0.076,
              0.06, 0.031, -0.06, -0.18, -0.17, -0.028, -0.008, -0.01, -0.4, -0.1, -0.6, -0.3375, 0.3,
              3.5, 9.0, 0.08, 6.0, 4.5),
    "KNUCKLES": (60, 2.0, 16.0, 16.0, 2.5, 0.6, 1.66, 3.0, 0.23, 0.46, 1.39, 3.1, 3.7, 5.09, 0.076,
                 0.05, 0.031, -0.06, -0.18, -0.17, -0.028, -0.008, -0.01, -0.4, -0.1, -0.6, -0.3375, 0.3,
                 4.0, 11.4, 0.08, 9.0, 5.7),
    "TIKAL": (60, 2.0, 16.0, 16.0, 3.0, 1.0, 1.66, 3.0, 0.23, 0.46, 1.39, 2.3, 3.7, 5.09, 0.076,
              0.06, 0.031, -0.06, -0.18, -0.17, -0.028, -0.008, -0.01, -0.4, -0.1, -0.6, -0.3375, 0.3,
              4.0, 10.0, 0.08, 7.0, 5.0),
    "AMY": (60, 1.5, 16.0, 16.0, 0.05, 0.5, 1.3, 3.0, 0.23, 0.46, 1.39, 2.3, 3.7, 5.09, 0.013,
            0.045, 0.031, -0.06, -0.18, -0.17, -0.028, -0.008, -0.01, -0.4, -0.1, -0.6, -0.3375, 0.3,
            3.5, 10.0, 0.04, 7.0, 5.0),
    "E102": (60, 2.0, 16.0, 16.0, 2.5, 0.6, 2.0, 3.0, 0.23, 1.0, 2.0, 2.5, 3.7, 5.09, 0.09,
             0.06, 0.031, -0.06, -0.25, -0.17, -0.028, -0.008, -0.01, -0.4, -0.1, -0.6, -0.9, 0.3,
             4.0, 21.0, 0.1, 20.0, 14.0),
    "BIG": (60, 2.0, 5.0, 8.0, 1.0, 0.2, 2.0, 3.0, 0.23, 0.32, 1.39, 2.3, 3.7, 5.09, 0.1,
            0.08, 0.031, -0.08, -0.18, -0.17, -0.028, -0.04, -0.01, -0.4, -0.1, -0.6, -0.2, 0.3,
            9.5, 17.0, 0.135, 15.0, 8.0),
}


#: sonic_super_start raises his shape's middle
_RAW_CONSTANTS["SUPER_SONIC"] = (*_RAW_CONSTANTS["SONIC"][:-1], 6.4)


def character_constants(key):
    raw = _RAW_CONSTANTS.get(key, _RAW_CONSTANTS["SONIC"])
    return dict(zip(CONSTANT_FIELDS, raw))


# key, label, player step function, texlist, actions (role -> symbol)
CHARACTERS = (
    ("SONIC", "Sonic", "sonic_step", "sonic_texlist", {
        "stand": "sonic_stand_action", "walk": "sonic_walk_action", "trot": "sonic_trot_action",
        "run": "sonic_run_action", "sprint": "sonic_sprint_action", "skid": "sonic_skid_action",
        "turn": "sonic_turn_action", "land": "sonic_land_action", "jump_land": "sonic_jump_land_action",
        "ready": "sonic_ready_action"}),
    ("TAILS", "Tails", "tails_step", "tails_texlist", {
        "stand": "tails_stand_action", "walk": "tails_walk_action", "run": "tails_run_action",
        "sprint": "tails_sprint_action", "skid": "tails_skid_action", "turn": "tails_turn_action"}),
    ("KNUCKLES", "Knuckles", "knuckles_step", "knuckles_texlist", {
        "stand": "knuckles_stand_action", "walk": "knuckles_walk_action", "run": "knuckles_run_action",
        "sprint": "knuckles_sprint_action", "skid": "knuckles_skid_action"}),
    ("AMY", "Amy", "amy_step", "amy_texlist", {
        "stand": "amy_stand_action", "walk": "amy_walk_action", "trot": "amy_trot_action",
        "run": "amy_run_action", "stop": "amy_stop_action", "clear": "amy_clear_action"}),
    ("E102", "E-102 Gamma", "e102_step", "e102_texlist", {
        "stand": "e102_stand_action", "walk": "e102_walk_action", "run": "e102_run_action",
        "slide_stand": "e102_slide_stand_action", "slide_stop": "e102_slide_stop_action",
        "hover": "e102_hover_action", "pull": "e102_pull_action"}),
    ("BIG", "Big", "big_step", "big_texlist", {
        "stand": "big_stand_action", "walk": "big_walk_action", "run": "big_run_action"}),
    ("EGGMAN", "Dr. Eggman", "eggman_step", "eggman_texlist", {
        "stand": "eggman_stand_action", "walk": "eggman_walk_action", "skid": "eggman_skid_action",
        "turn": "eggman_turn_action"}),
    ("TIKAL", "Tikal", "tikal_player_step", "tikal_texlist", {
        "walk": "tikal_walk_action"}),
    ("SUPER_SONIC", "Super Sonic", "sonic_step", "super_sonic_texlist", {
        "stand": "super_sonic_stand_action", "walk": "super_sonic_walk_action", "trot": "super_sonic_trot_action",
        "run": "super_sonic_run_action", "spring": "super_sonic_spring_action", "fall": "super_sonic_fall_action",
        "clear": "super_sonic_clear_action"}),
)

#: what a character finds on the way: (key, name, character, the event flag the game keeps it by, what it does)
UPGRADES = (
    ("light_shoes", "Light Speed Shoes", 'SONIC', 141, "Hold B until the charge is full, then let go by a line of rings: the light speed dash"),
    ("crystal_ring", "Crystal Ring", 'SONIC', 142, "The light speed dash charges in less time"),
    ("ancient_light", "Ancient Light", 'SONIC', 159, "A charged light speed dash goes for the enemies near by"),
    ("jet_anklet", "Jet Anklet", 'TAILS', 205, "Tails flies faster"),
    ("rhythm_badge", "Rhythm Badge", 'TAILS', 219, "Holding B keeps his tail attack going"),
    ("shovel_claw", "Shovel Claw", 'KNUCKLES', 281, "Hold B and press A to dig, on ground with the Diggable flag (Add Flags)"),
    ("fighting_gloves", "Fighting Gloves", 'KNUCKLES', 282, "Hold B on the ground to charge the Maximum Heat attack"),
    ("warrior_feather", "Warrior Feather", 'AMY', 338, "Hold B through a swing of the hammer to go on spinning with it"),
    ("long_hammer", "Long Hammer", 'AMY', 350, "A bigger hammer"),
    ("jet_booster", "Jet Booster", 'E102', 393, "Hold A in the air to hover down"),
    ("laser_blaster", "Laser Blaster", 'E102', 394, "Laser shots"),
    ("life_belt", "Life Belt", 'BIG', 464, "Big floats on water"),
    ("power_rod", "Power Rod", 'BIG', 465, "Casts the line farther"),
)

CHARACTER_BY_KEY = {c[0]: c for c in CHARACTERS}

CHARACTER_ENUM_ITEMS = [(c[0], c[1], c[1]) for c in CHARACTERS]
#: the kinds of actor that are one of the game's players: there already, made by the event, or turned super by it
PLAYER_KINDS = ('PLAYER', 'NEW_PLAYER', 'SUPER')
#: the six with a story of their own, whom the game lets a player be
PLAYER_ENUM_ITEMS = [(c[0], c[1], "Play as %s" % c[1]) for c in CHARACTERS if c[0] not in ("EGGMAN", "TIKAL")]


def builtin_action_symbols():
    out = []
    for key, label, _step, texlist, actions in CHARACTERS:
        for role, sym in actions.items():
            out.append((sym, texlist, label, role))
    return out


# --------------------------------------------------------------------------
# Event constants
# --------------------------------------------------------------------------

EVENT_EASE_ITEMS = (
    ('LINEAR', "Linear", "EVENT_EASE_LINEAR: at an even pace"),
    ('SMOOTH', "Smooth", "EVENT_EASE_SMOOTH: slow at both ends, along half a cosine"),
)
EASE_C = {'LINEAR': "EVENT_EASE_LINEAR", 'SMOOTH': "EVENT_EASE_SMOOTH"}
C_EASE = {v: k for k, v in EASE_C.items()}

GROUND_ITEMS = (
    ('GROUND', "Ground", "EVENT_GROUND: stand on the ground"),
    ('SLOPE', "Ground + Slope", "EVENT_GROUND | EVENT_SLOPE: stand on the ground and lean with it"),
    ('IGNORE', "Ignore Ground", "EVENT_IGNORE_GROUND: keep its own height and tilt"),
)
GROUND_C = {'GROUND': "EVENT_GROUND", 'SLOPE': "EVENT_GROUND | EVENT_SLOPE", 'IGNORE': "EVENT_IGNORE_GROUND"}

TEXT_LANGUAGES = ("japanese", "english", "french", "spanish", "german")
TEXT_LANGUAGE_LABELS = ("Japanese", "English", "French", "Spanish", "German")
#: byte encodings for each language's text in the generated C strings
TEXT_ENCODINGS = ("cp932", "latin-1", "latin-1", "latin-1", "latin-1")

MUSIC_IDS = (
    "MUSIC_ADVAMY", "MUSIC_ADVBIG", "MUSIC_ADVE102", "MUSIC_ADVKNKLS", "MUSIC_ADVMILES",
    "MUSIC_ADVSONIC", "MUSIC_AMY", "MUSIC_BIG", "MUSIC_BOSSALL", "MUSIC_BOSSE101",
    "MUSIC_BOSSEVNT", "MUSIC_BOSSTRGT", "MUSIC_CASINO1", "MUSIC_CASINO2", "MUSIC_CASINO3",
    "MUSIC_CASINO4", "MUSIC_CHAO", "MUSIC_CHAOGOAL", "MUSIC_CHAOHALL", "MUSIC_CHAORACE",
    "MUSIC_CHAOS", "MUSIC_CHAOS_6", "MUSIC_CHAOS_P1", "MUSIC_CHAOS_P2", "MUSIC_CHARACTR",
    "MUSIC_CIRCUIT", "MUSIC_CONTINUE", "MUSIC_E102", "MUSIC_ECOAST1", "MUSIC_ECOAST2",
    "MUSIC_ECOAST3", "MUSIC_EGCARER1", "MUSIC_EGCARER2", "MUSIC_EGGMAN", "MUSIC_EGGMBL23",
    "MUSIC_EGGROBO", "MUSIC_EVTBGM00", "MUSIC_EVTBGM01", "MUSIC_EVTBGM02", "MUSIC_EVTBGM03",
    "MUSIC_EVTBGM04", "MUSIC_EVTBGM05", "MUSIC_FINALEG1", "MUSIC_FINALEG2", "MUSIC_FISHGET",
    "MUSIC_FISHING", "MUSIC_FISHMISS", "MUSIC_HAMMER", "MUSIC_HIGHWAY1", "MUSIC_HIGHWAY2",
    "MUSIC_HIGHWAY3", "MUSIC_HURRYUP", "MUSIC_ICECAP1", "MUSIC_ICECAP2", "MUSIC_ICECAP3",
    "MUSIC_INVNCIBL", "MUSIC_ITEM1", "MUSIC_JINGLE_1", "MUSIC_JINGLE_2", "MUSIC_JINGLE_3",
    "MUSIC_JINGLE_4", "MUSIC_JINGLE_5", "MUSIC_KNUCKLES", "MUSIC_LSTWRLD1", "MUSIC_LSTWRLD2",
    "MUSIC_LSTWRLD3", "MUSIC_MAINTHEM", "MUSIC_MSTCLN", "MUSIC_NIGHTS_A", "MUSIC_NIGHTS_K",
    "MUSIC_NIGHTS_S", "MUSIC_ONE_UP", "MUSIC_OPTION", "MUSIC_REDMNTN1", "MUSIC_REDMNTN2",
    "MUSIC_RNDCLEAR", "MUSIC_S_SQUARE", "MUSIC_SANDHILL", "MUSIC_SCRAMBLE", "MUSIC_SHELTER1",
    "MUSIC_SHELTER2", "MUSIC_SKYDECK1", "MUSIC_SKYDECK2", "MUSIC_SONIC", "MUSIC_SONIC_CD",
    "MUSIC_SPEEDUP", "MUSIC_SPRSONIC", "MUSIC_SSRACING", "MUSIC_TAILS", "MUSIC_THEAMY",
    "MUSIC_THEBIG", "MUSIC_THEE102", "MUSIC_THEKNKLS", "MUSIC_THEMILES", "MUSIC_THESONIC",
    "MUSIC_TICAL", "MUSIC_TIMER", "MUSIC_TITL_EGG", "MUSIC_TITL_MR1", "MUSIC_TITL_MR2",
    "MUSIC_TITL_SS", "MUSIC_TITLE", "MUSIC_TITLE2", "MUSIC_TRIAL", "MUSIC_TWNKLPK1",
    "MUSIC_TWNKLPK2", "MUSIC_TWNKLPK3", "MUSIC_WNDYVLY1", "MUSIC_WNDYVLY2", "MUSIC_WNDYVLY3",
)

MUSIC_ENUM_ITEMS = [(m, m[6:].replace("_", " ").title(), m) for m in MUSIC_IDS]


def c_float(value):
    """Format a float the way the decomp writes it: 362.5F, 0.0F, 1450.72F."""
    v = float(value)
    if v != v or v in (float("inf"), float("-inf")):
        v = 0.0
    r = round(v, 2)
    if abs(r - v) > 1e-4:
        r = round(v, 4)
    if r == 0:
        r = 0.0
    text = repr(float(r))
    if "e" in text or "E" in text:
        text = "%.6f" % r
        text = text.rstrip("0")
        if text.endswith("."):
            text += "0"
    return text + "F"


def c_identifier(name, fallback="item"):
    """Turn any text into a C identifier."""
    out = []
    for ch in name.strip().lower():
        if ch.isalnum() and ch.isascii():
            out.append(ch)
        else:
            out.append("_")
    ident = "".join(out).strip("_")
    while "__" in ident:
        ident = ident.replace("__", "_")
    if not ident:
        ident = fallback
    if ident[0].isdigit():
        ident = "_" + ident
    return ident


#: how the message window sets a text's lines (bitmap_print in src/system/bitmap.c), and the mark it starts with
MESSAGE_ALIGN_ITEMS = (
    ('LEFT', "Left", "Lines start at the left of the window"),
    ('LINES', "Centered", "Each line in the middle of the screen"),
    ('BLOCK', "Centered Block", "The longest line in the middle, the others starting below its first letter"),
)
ALIGN_MARKS = {'LEFT': "", 'LINES': "\t", 'BLOCK': "\a"}


def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb(c):
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1.0 / 2.4) - 0.055


def message_text(text, align='LEFT'):
    """A message as the game takes it, from one as it is typed: a new line is typed as \\n."""
    return (ALIGN_MARKS[align] if text else "") + text.replace("\\n", "\n")


def read_message(text):
    """(align, text as it is typed) of a message of the game's."""
    align = next((k for k, mark in ALIGN_MARKS.items() if mark and text.startswith(mark)), 'LEFT')
    return align, text[1 if align != 'LEFT' else 0:].replace("\n", "\\n")


def c_string(text, encoding="latin-1"):
    """A C string literal, escaping anything outside printable ASCII."""
    data = text.encode(encoding, errors="replace")
    out = ['"']
    previous_hex = False
    for b in data:
        ch = chr(b)
        if ch == '"':
            out.append('\\"')
            previous_hex = False
        elif ch == "\\":
            out.append("\\\\")
            previous_hex = False
        elif ch == "\n":
            out.append("\\n")
            previous_hex = False
        elif 32 <= b < 127:
            if previous_hex and ch in "0123456789abcdefABCDEF":
                # keep a hex escape from swallowing the next character
                out.append('" "')
            out.append(ch)
            previous_hex = False
        else:
            out.append("\\x%02x" % b)
            previous_hex = True
    out.append('"')
    return "".join(out)
