# SPDX-License-Identifier: GPL-3.0-or-later
"""A level in the game's own form: land table, set file, death zones.

Takes triangles in SA's axes and units and lays them out as the models the
game collides with. The game keeps up to 128 pieces of land and 8192 of their
triangles around the player, and tests up to 96 triangles at once, so land is
cut into pieces small enough to stay within that, and thinned where it is
denser than any level of the game.
"""

import math
import struct

import numpy as np

# the game's limits (src/collision/world.c, src/collision/polygon.c)
NEAR_LAND = 128
MESH_POLYGONS = 8192
NEAR_RADIUS = 400.0
LEAST_NEAR_RADIUS = 60.0
PLACEMENTS = 1023
#: triangles the game can have within a box of three cells around the player before it misses some: it lists 96, and
#: with 86 around, Sonic was seen to fall through the ground
CELL, CROWD = 10.0, 60

#: the longest side a triangle can have. The game works a wall's push out in single precision: on ground made of
#: triangles with sides of 11000, Sonic was seen to stand 1.15 too low
LONGEST, MOST_CUT = 1500.0, 80000

#: land lies this far to the side of where it is in Blender. The game finds no ground right on the line between two
#: triangles, and in Blender things stand on round numbers, as the lines do. No one sees a hundredth of a unit
NUDGE = np.array([0.0137, 0.0, 0.0091], np.float32)

SOLID, LIQUID, MOVES = 0x1, 0x2 | 0x400000, 0x08000000
DOUBLE_SIDE = 0x00800000

OBJECT_SIZE, MODEL_SIZE, MESHSET_SIZE, MATERIAL_SIZE, ENTRY_SIZE = 52, 40, 24, 20, 36
EVAL_UNIT = 0x7  # no position, angles or scale of its own

#: the objects of the game a level can place: (task_create's flags, level, step). These are how the game's own
#: stages list them
KINDS = (
    ("ring", 2, 3, "ring_step"),
    ("ring_group", 2, 3, "ring_group_step"),
    ("spring", 2, 2, "spring_step"),
    ("spring_b", 2, 2, "spring_b_step"),
    ("dash_panel", 3, 3, "dash_panel_step"),
    ("dash_ring", 14, 3, "dash_ring_step"),
    ("checkpoint", 15, 3, "savepoint_step"),
    ("balloon", 2, 3, "balloon_step"),
    ("item_box", 2, 3, "item_box_step"),
    ("item_box_air", 15, 3, "item_box_air_step"),
    ("spinner", 2, 3, "spina_a_step"),
    ("mover", 6, 2, None),
)
KIND_INDEX = {k[0]: i for i, k in enumerate(KINDS)}
KIND_ALWAYS = 2  # placed however far it is


def angle(radians):
    """Radians as the game's angles, 65536 to a turn."""
    return int(round(radians * 32768.0 / math.pi)) & 0xFFFF


def signed(a):
    return a - 0x10000 if a >= 0x8000 else a


class Memory:
    """Lays data out from an address up, to be written in one go."""

    def __init__(self, base, end):
        self.base = base
        self.end = end
        self.data = bytearray()

    @property
    def at(self):
        return self.base + len(self.data)

    def add(self, data, align=4):
        while len(self.data) % align:
            self.data.append(0)
        at = self.at
        self.data += data
        if self.at > self.end:
            raise MemoryError("This level's collision doesn't fit in memory")
        return at

    def patch(self, address, data):
        o = address - self.base
        self.data[o:o + len(data)] = data


def cut_long(corners, longest=LONGEST):
    """Triangles (n, 3, 3) with their long sides halved until none is too long, and which each came from.

    Two that share a side halve it at the same point, so no gap opens. Returns the length it stopped at as well:
    land without end is rather coarse than more than the game can hold."""
    left = np.asarray(corners, np.float64)
    source = np.arange(len(left))
    done, origin = [], []
    while len(left):
        sides = np.linalg.norm(np.roll(left, -1, axis=1) - left, axis=2)
        long = sides.max(1) > longest
        done.append(left[~long])
        origin.append(source[~long])
        at, left, source = sides.argmax(1)[long], left[long], source[long]
        if sum(map(len, done)) + 2 * len(left) > len(corners) + MOST_CUT:
            return cut_long(corners, longest * 2.0)
        rows = np.arange(len(left))
        a, b, c = (left[rows, (at + i) % 3] for i in range(3))
        middle = (a + b) * 0.5
        left = np.concatenate([np.stack([a, middle, c], 1), np.stack([middle, b, c], 1)])
        source = np.concatenate([source, source])
    return np.concatenate(done).astype(np.float32), np.concatenate(origin), longest


def _crowds(mids):
    """How many triangles are around each triangle, by their middles."""
    cells = np.floor(mids / CELL).astype(np.int64)
    cells -= cells.min(0) - 1
    span = cells.max(0) + 2
    keys = (cells[:, 0] * span[1] + cells[:, 1]) * span[2] + cells[:, 2]
    here, back, held = np.unique(keys, return_inverse=True, return_counts=True)
    total = np.zeros(len(here), np.int64)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dz in (-1, 0, 1):
                want = here + (dx * span[1] + dy) * span[2] + dz
                at = np.minimum(np.searchsorted(here, want), len(here) - 1)
                total += held[at] * (here[at] == want)
    return total[np.asarray(back).reshape(-1)]


def thin(corners, kinds=None):
    """Leave out detail where triangles (n, 3, 3) are denser than the game can test.

    Points close together become one of them, more so until few enough triangles are around any place; the rest
    stays as it is. kinds tells triangles apart that lie on each other. Returns which corner each corner left is, in
    the flat list of all of them, (k, 3), and which triangle each is from, or None if nothing is too dense."""
    corners = np.asarray(corners, np.float64).reshape(-1, 3, 3)
    if len(corners) <= CROWD:
        return None
    crowded = _crowds(corners.mean(1)) > CROWD
    if not crowded.any():
        return None
    flat = corners.reshape(-1, 3)
    points, first, index = np.unique(np.round(flat, 4), axis=0, return_index=True, return_inverse=True)
    index = np.asarray(index).reshape(-1, 3)
    kinds = np.zeros(len(corners), np.int64) if kinds is None else np.asarray(kinds, np.int64)
    loose = np.zeros(len(points), bool)
    size = 3.0
    source = np.arange(len(corners))
    while True:
        loose[index[source[crowded]]] = True
        move = np.nonzero(loose)[0]
        _u, group = np.unique(np.floor(points[move] / size).astype(np.int64), axis=0, return_inverse=True)
        group = np.asarray(group).reshape(-1)
        count = np.bincount(group)
        middle = np.stack([np.bincount(group, points[move, i]) for i in range(3)], 1) / count[:, None]
        order = np.lexsort((((points[move] - middle[group]) ** 2).sum(1), group))
        starts = np.concatenate([[0], np.cumsum(count)[:-1]])
        stays = np.arange(len(points))
        stays[move] = move[order[starts]][group]
        tris = stays[index]
        source = np.nonzero((tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 2] != tris[:, 0]))[0]
        tris = tris[source]
        turned = np.take_along_axis(tris, (tris.argmin(1)[:, None] + np.arange(3)) % 3, 1)
        _u, once = np.unique(np.concatenate([turned, kinds[source][:, None]], 1), axis=0, return_index=True)
        once.sort()
        source, tris = source[once], tris[once]
        if not len(tris):
            return first[tris], source
        crowded = _crowds(points[tris].mean(1)) > CROWD
        if not crowded.any() or size > 40.0:
            return first[tris], source
        size *= 1.3


def add_model(mem, corners, two_sided, center=None, merge=True):
    """An NJS_OBJECT for triangles (n, 3, 3). Returns its address, its points' address and the point of each corner."""
    flat = np.asarray(corners, np.float32).reshape(-1, 3)
    if merge:
        points, index = np.unique(flat, axis=0, return_inverse=True)
        index = np.asarray(index).reshape(-1)
    else:
        # corners that share a place now may not later
        points, index = flat, np.arange(len(flat))
    if len(points) > 0x7FFF:
        raise ValueError("A piece of land has too many points")
    if center is None:
        center = (points.min(0) + points.max(0)) * 0.5
    radius = float(np.sqrt(((points - center) ** 2).sum(1).max())) if len(points) else 0.0
    p = mem.add(points.astype("<f4").tobytes())
    tris = mem.add(index.astype("<i2").tobytes())
    mats = mem.add(struct.pack("<IIfII", 0xFFFFFFFF, 0, 0.0, 0, DOUBLE_SIDE if two_sided else 0))
    sets = mem.add(struct.pack("<HHIIIII", 0, len(corners), tris, 0, 0, 0, 0))
    model = mem.add(struct.pack("<IIiIIHH4f", p, 0, len(points), sets, mats, 1, 1, *map(float, center), radius))
    obj = mem.add(struct.pack("<II3f3i3fII", EVAL_UNIT, model, 0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0))
    return obj, p, index, np.asarray(center, np.float64), radius


class Mover:
    """A moving or deforming collider: the game rebuilds its mesh each step."""

    __slots__ = ("name", "corners", "flags", "two_sided", "pos", "ang", "speed", "turn", "object", "points", "index",
                 "model", "deforms", "pick")

    def __init__(self, name, corners, flags, two_sided=True, deforms=False):
        self.name = name
        self.deforms = deforms
        self.corners = np.asarray(corners, np.float32).reshape(-1, 3, 3)  # in the object's own space, its scale applied
        thinned = thin(self.corners)
        self.pick = None
        if thinned is not None and len(thinned[0]):
            self.pick = thinned[0].reshape(-1)
            self.corners = self.corners.reshape(-1, 3)[self.pick].reshape(-1, 3, 3)
        self.flags = flags | MOVES
        self.two_sided = two_sided
        self.pos, self.ang = (0.0, 0.0, 0.0), (0, 0, 0)
        self.speed, self.turn = (0.0, 0.0, 0.0), (0, 0, 0)

    def move(self, pos, ang):
        """Go to a place and angles a step from the last."""
        self.speed = tuple(float(b - a) for a, b in zip(self.pos, pos))
        self.turn = tuple(signed((b - a) & 0xFFFF) for a, b in zip(self.ang, ang))
        self.pos, self.ang = tuple(map(float, pos)), tuple(signed(a & 0xFFFF) for a in ang)

    def reshape(self, corners):
        """(its points' bytes, its radius) with its corners elsewhere."""
        flat = np.asarray(corners, np.float32).reshape(-1, 3)
        if self.pick is not None:
            flat = flat[self.pick]
        points = np.zeros((int(self.index.max()) + 1, 3), "<f4")
        points[self.index] = flat
        return points.tobytes(), float(np.sqrt((points ** 2).sum(1).max()))


class Level:
    def __init__(self):
        self.parts = []  # (corners, flags, two_sided per triangle)
        self.movers = []
        self.placed = []  # (kind, pos, (ang x, y, z), scl)
        self.zones = []  # death zones: corners (n, 3, 3)
        self.start = (0.0, 0.0, 0.0)
        self.start_ang = 0
        self.warnings = []
        self.near_radius = NEAR_RADIUS
        self.stats = {}

    def add_land(self, corners, flags, two_sided):
        """Triangles (n, 3, 3) in SA's axes, their world flags and whether both of their sides are solid."""
        corners = np.asarray(corners, np.float32).reshape(-1, 3, 3)
        if len(corners):
            self.parts.append((corners, np.broadcast_to(np.asarray(flags, np.int64), len(corners)),
                               np.broadcast_to(np.asarray(two_sided, bool), len(corners))))

    def place(self, kind, pos, ang=(0, 0, 0), scl=(0.0, 0.0, 0.0)):
        self.placed.append((kind, tuple(pos), tuple(ang), tuple(scl)))

    # cutting land up ------------------------------------------------------
    def _pieces(self):
        if not self.parts:
            return []
        corners = np.concatenate([p[0] for p in self.parts]) + NUDGE
        flags = np.concatenate([p[1] for p in self.parts])
        sides = np.concatenate([p[2] for p in self.parts])
        area = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
        keep = (area > 1e-7) & np.isfinite(area)
        corners, flags, sides = corners[keep], flags[keep], sides[keep]
        self.stats["triangles"] = len(corners)
        thinned = thin(corners, flags * 2 + sides) if len(corners) else None
        if thinned is not None:
            pick, source = thinned
            corners, flags, sides = corners.reshape(-1, 3)[pick], flags[source], sides[source]
            self.stats["thinned"] = len(corners)
        if len(corners):
            corners, source, longest = cut_long(corners)
            if longest > LONGEST:
                self.warnings.append("The collidable ground reaches further than the game can work with: the player can fall through it. Make it smaller")
            flags, sides = flags[source], sides[source]
        out = []
        for key in np.unique(np.stack([flags, sides], 1), axis=0) if len(flags) else ():
            pick = np.nonzero((flags == key[0]) & (sides == key[1]))[0]
            group = corners[pick]
            mid = group.mean(1)
            reach = np.sqrt(((group - mid[:, None]) ** 2).sum(2).max(1))
            # a triangle far larger than a piece would make its piece reach everywhere: keep those together
            big = reach > 250.0
            for part in (np.nonzero(big)[0], np.nonzero(~big)[0]):
                self._split(group, mid, part, int(key[0]), bool(key[1]), out)
        return out

    def _split(self, corners, mid, pick, flags, sides, out):
        stack = [pick]
        while stack:
            pick = stack.pop()
            if not len(pick):
                continue
            size = np.ptp(mid[pick], axis=0)
            if len(pick) <= 24 or len(pick) <= 400 and size.max() <= 220.0:
                out.append((corners[pick], flags, sides))
                continue
            axis = int(size.argmax())
            if size[axis] < 1e-3:
                for i in range(0, len(pick), 400):
                    out.append((corners[pick[i:i + 400]], flags, sides))
                continue
            order = pick[np.argsort(mid[pick, axis], kind="stable")]
            half = len(order) // 2
            stack += [order[:half], order[half:]]

    def _fit_radius(self, spheres, counts):
        """The widest reach around the player that keeps what is near within the game's limits."""
        if not len(spheres):
            return NEAR_RADIUS
        centers, radii = spheres[:, :3], spheres[:, 3]
        # look from the middles of pieces: where there is land, there can be a player
        probe = centers[np.linspace(0, len(centers) - 1, min(len(centers), 400)).astype(int)]
        gap = np.sqrt(((probe[:, None] - centers[None]) ** 2).sum(2)) - radii[None]
        radius = NEAR_RADIUS
        room = MESH_POLYGONS - 512 - sum(len(m.corners) for m in self.movers)
        while True:
            near = gap < radius
            entries, tris = near.sum(1).max(), (near * counts[None]).sum(1).max()
            if entries <= NEAR_LAND - 8 and tris <= room:
                break
            if radius <= LEAST_NEAR_RADIUS:
                self.warnings.append("The collision is denser than the game can hold around the player "
                                     "(%d triangles of its %d): simplify it, or the player can fall through"
                                     % (tris, MESH_POLYGONS))
                break
            radius = max(LEAST_NEAR_RADIUS, radius * 0.8)
        return radius

    # writing --------------------------------------------------------------
    def build(self, base, end, steps, mover_step):
        """Lay the level out. steps gives a step function's address by name.

        Returns (memory, {what: address})."""
        mem = Memory(base, end)
        pieces = self._pieces()
        entries, spheres, counts = [], [], []
        for corners, flags, sides in pieces:
            obj, _p, _i, center, radius = add_model(mem, corners, sides)
            # a radius of 0 would have the game take the model's sphere again
            radius = max(radius, 0.01)
            entries.append(struct.pack("<3f3fIII", *center, radius, 0.0, 0.0, obj, 0, flags & 0xFFFFFFFF))
            spheres.append((*center, radius))
            counts.append(len(corners))
        self.near_radius = self._fit_radius(np.asarray(spheres), np.asarray(counts))
        if len(entries) > 0x7FFF:
            raise ValueError("This level has too many pieces of collision for the game")
        self.stats["pieces"] = len(entries)
        table = mem.add(b"".join(entries)) if entries else 0
        out = {"land": mem.add(struct.pack("<hhhhfIIIIII", len(entries), 0, 0, 0, 0.0, table, 0, 0, 0, 0, 0))}

        # what the level places
        name = mem.add(b"SAS\0")
        kinds = b"".join(struct.pack("<BBhfIII", create, level, KIND_ALWAYS if step is None else 0, 0.0, 0,
                                     mover_step if step is None else steps[step], name)
                         for _n, create, level, step in KINDS)
        out["objects"] = mem.add(struct.pack("<hhI", len(KINDS), 0, mem.add(kinds)))
        rows = [struct.pack("<Hhhh3f3f", KIND_INDEX["mover"], 0, 0, 0, 0, 0, 0, i, 0, 0)
                for i in range(len(self.movers))]
        for kind, pos, ang, scl in self.placed:
            rows.append(struct.pack("<Hhhh3f3f", KIND_INDEX[kind], *(signed(a & 0xFFFF) for a in ang), *pos, *scl))
        if len(rows) > PLACEMENTS:
            self.warnings.append("The game places up to %d objects in a level: the last %d are left out"
                                 % (PLACEMENTS, len(rows) - PLACEMENTS))
            rows = rows[:PLACEMENTS]
        self.set_file = struct.pack("<I28x", len(rows)) + b"".join(rows)

        for m in self.movers:
            m.object, m.points, m.index, _c, _r = add_model(mem, m.corners, m.two_sided, center=np.zeros(3), merge=not m.deforms)
            m.model = struct.unpack_from("<I", mem.data, m.object + 4 - mem.base)[0]
            mem.patch(m.object, struct.pack("<I", 4))  # it has a position and angles, and no scale

        zones = []
        for corners in self.zones:
            obj = add_model(mem, np.asarray(corners, np.float32), True)[0]
            zones.append(struct.pack("<II", 0xFFFFFFFF, obj))
        out["zones"] = mem.add(struct.pack("<8I", *([mem.add(b"".join(zones) + bytes(8))] * 8)))
        return mem, out


def mover_program(host, world_add):
    """The step of a moving collider, as the game's processor runs it.

    It asks the host where the collider is now. The first time, it then puts
    the collider in the game's collision world, whose call the host has left
    in the argument registers."""
    code = struct.pack("<12H", 0x4F22,          # sts.l pr,@-r15
                       0xD105, 0x410B, 0x0009,  # mov.l host,r1; jsr @r1; nop
                       0x4F26, 0x2008, 0x8902,  # lds.l @r15+,pr; tst r0,r0; bt done
                       0xD103, 0x412B, 0x0009,  # mov.l world_add,r1; jmp @r1; nop
                       0x000B, 0x0009)          # done: rts; nop
    return code + struct.pack("<II", host, world_add)
