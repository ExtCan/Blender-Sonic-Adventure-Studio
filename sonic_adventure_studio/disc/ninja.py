# SPDX-License-Identifier: GPL-3.0-or-later
"""Ninja basic models and motions, read from the game's memory images.

Data stays in SA1's own axes (y up) and units here; characters.py turns it
into Blender's. Layouts are the SDK's njtypes.h.
"""

import math
import struct

import numpy as np

EVAL_UNIT_POS = 0x01
EVAL_UNIT_ANG = 0x02
EVAL_UNIT_SCL = 0x04
EVAL_HIDE = 0x08
EVAL_BREAK = 0x10
EVAL_ZXY_ANG = 0x20
EVAL_SKIP = 0x40

MTYPE_POS = 0x1
MTYPE_ANG = 0x2
MTYPE_SCL = 0x4

# how a see-through face adds to what is behind it: the top bits of a material's flags
BLEND_ONE = 1
BLEND_TO_SHIFT = 26  # 3 bits: what is behind is kept times this

FLAG_DOUBLE_SIDE = 0x00800000
FLAG_USE_ENV = 0x00400000
FLAG_USE_TEXTURE = 0x00200000
FLAG_USE_ALPHA = 0x00100000
FLAG_FLIP_U = 0x00040000
FLAG_FLIP_V = 0x00020000
FLAG_CLAMP_U = 0x00010000
FLAG_CLAMP_V = 0x00008000

ANG_TO_RAD = math.pi / 32768.0
ADDRESS_MASK = 0x1FFFFFFF  # the cached and uncached views are one memory
MAX_NODES = 4096


class NinjaError(Exception):
    pass


class Memory:
    """The files the game would have loaded, each at its address."""

    def __init__(self):
        self.segments = []

    def add(self, name, base, data):
        self.segments.append((base & ADDRESS_MASK, data, name))

    def locate(self, address, size=1):
        a = address & ADDRESS_MASK
        # the last loaded file wins, as it would overwrite the one before
        for base, data, _name in reversed(self.segments):
            if base <= a and a + size <= base + len(data):
                return data, a - base
        raise NinjaError("0x%08x isn't in a loaded file" % address)

    def valid(self, address, size=1):
        if not address:
            return False
        try:
            self.locate(address, size)
            return True
        except NinjaError:
            return False

    def unpack(self, fmt, address):
        data, at = self.locate(address, struct.calcsize(fmt))
        return struct.unpack_from(fmt, data, at)

    def u32(self, address):
        return self.unpack("<I", address)[0]

    def array(self, dtype, address, count):
        dt = np.dtype(dtype)
        data, at = self.locate(address, dt.itemsize * count)
        return np.frombuffer(data, dt, count, at)

    def string(self, address, limit=64):
        data, at = self.locate(address)
        end = data.find(b"\0", at, at + limit)
        return data[at:end if end >= 0 else at + limit].decode("latin-1")


class Material:
    __slots__ = ("diffuse", "specular", "exponent", "texture", "flags")


class Model:
    """A node's NJS_MODEL: points, normals, materials, and corners of faces."""

    __slots__ = ("points", "normals", "materials", "faces")


class Node:
    __slots__ = ("address", "flags", "pos", "ang", "scl", "model", "model_address", "parent", "index")


def read_model(mem, address):
    points, normals, count, meshsets, mats, n_sets, n_mats = mem.unpack("<IIiIIHH", address)
    m = Model()
    if count <= 0 or count > 65535 or not points:
        return None
    m.points = mem.array("<f4", points, count * 3).reshape(-1, 3).astype(np.float64)
    m.normals = (mem.array("<f4", normals, count * 3).reshape(-1, 3).astype(np.float64)
                 if normals else None)
    m.materials = []
    if mats and not n_mats and mem.valid(mats, 20) and mem.valid(meshsets, 24 * max(n_sets, 1)):
        # some say they have none, and draw with some all the same
        n_mats = max(((mem.unpack("<H", meshsets + i * 24)[0] & 0x3FFF) + 1 for i in range(n_sets)), default=0)
        n_mats = n_mats if mem.valid(mats, 20 * n_mats) else 0
    for i in range(n_mats if mats else 0):
        diffuse, specular, exponent, tex, flags = mem.unpack("<IIfII", mats + i * 20)
        mat = Material()
        mat.diffuse = tuple(((diffuse >> s) & 255) / 255.0 for s in (16, 8, 0, 24))
        mat.specular = tuple(((specular >> s) & 255) / 255.0 for s in (16, 8, 0, 24))
        mat.exponent = exponent
        mat.texture = tex & 0x3FFFFFFF
        mat.flags = flags
        m.materials.append(mat)
    # faces: (point indices, [(u, v)] or None, [(r, g, b, a)] or None, material)
    m.faces = []
    for i in range(n_sets):
        type_mat, n_mesh, meshes, _attrs, _nrm, colors, uvs = mem.unpack("<HHIIIII", meshsets + i * 24)
        _faces(mem, m, type_mat, n_mesh, meshes, colors, uvs)
    return m


def _faces(mem, m, type_mat, n_mesh, meshes, colors, uvs):
    kind = type_mat & 0xC000
    material = type_mat & 0x3FFF
    polys = []  # (corner numbers, point indices)
    corner = 0
    at = meshes
    if kind in (0x0000, 0x4000):
        size = 3 if kind == 0 else 4
        idx = mem.array("<u2", at, size * n_mesh).tolist()
        for i in range(n_mesh):
            c = i * size
            order = (c, c + 1, c + 2) if size == 3 else (c, c + 1, c + 3, c + 2)
            polys.append((order, tuple(idx[k] for k in order)))
        corner = size * n_mesh
    else:
        for _ in range(n_mesh):
            head = mem.unpack("<H", at)[0]
            count = head & 0x7FFF
            idx = mem.array("<u2", at + 2, count).tolist()
            at += 2 + 2 * count
            if kind == 0x8000:
                polys.append((tuple(range(corner, corner + count)), tuple(idx)))
            else:
                flip = bool(head & 0x8000)
                for k in range(count - 2):
                    tri = (k + 1, k, k + 2) if flip else (k, k + 1, k + 2)
                    flip = not flip
                    polys.append((tuple(corner + t for t in tri), tuple(idx[t] for t in tri)))
            corner += count
    uv = mem.array("<i2", uvs, corner * 2).reshape(-1, 2).tolist() if uvs else None
    col = mem.array("<u1", colors, corner * 4).reshape(-1, 4).tolist() if colors else None
    n_points = len(m.points)
    for order, idx in polys:
        if len(set(idx)) < 3 or max(idx) >= n_points:
            continue  # strips turn corners with empty triangles
        m.faces.append((
            idx,
            [(uv[c][0] / 256.0, uv[c][1] / 256.0) for c in order] if uv else None,
            [(col[c][2] / 255.0, col[c][1] / 255.0, col[c][0] / 255.0, col[c][3] / 255.0) for c in order] if col else None,
            material,
        ))


def read_tree(mem, root, models=True):
    """The nodes of an NJS_OBJECT tree in the order the game walks them."""
    nodes = []
    seen = set()
    # (address, parent) with a node's child walked before its sibling
    stack = [(root, None)]
    while stack:
        address, parent = stack.pop()
        if not address:
            continue
        if address in seen or len(nodes) > MAX_NODES:
            raise NinjaError("the model at 0x%08x loops" % root)
        seen.add(address)
        v = mem.unpack("<II3f3i3fII", address)
        node = Node()
        node.address = address
        node.flags = v[0]
        node.model_address = v[1]
        node.pos = (0.0, 0.0, 0.0) if v[0] & EVAL_UNIT_POS else v[2:5]
        node.ang = (0, 0, 0) if v[0] & EVAL_UNIT_ANG else v[5:8]
        node.scl = (1.0, 1.0, 1.0) if v[0] & EVAL_UNIT_SCL else v[8:11]
        if not all(math.isfinite(f) for f in v[2:5] + v[8:11]):
            raise NinjaError("0x%08x isn't a model" % address)
        node.parent = parent
        node.index = len(nodes)
        node.model = read_model(mem, v[1]) if models and v[1] else None
        nodes.append(node)
        child, sibling = v[11], v[12]
        if sibling and parent is not None:
            stack.append((sibling, parent))
        if child and not node.flags & EVAL_BREAK:
            stack.append((child, node))
    return nodes


class Motion:
    """Each node's keys: tracks[i] = {'pos'|'ang'|'scl': (frames, values)}."""

    __slots__ = ("frames", "type", "tracks", "address")


def read_action(mem, address):
    """(object address, motion address) of an NJS_ACTION."""
    return mem.unpack("<II", address)


def read_motion(mem, address, nodes):
    mdata, n_frame, kind, inp_fn = mem.unpack("<IIHH", address)
    factors = inp_fn & 0xF
    if not mdata or not 0 < n_frame < 100000 or not 1 <= factors <= 4:
        raise NinjaError("0x%08x isn't a motion" % address)
    m = Motion()
    m.address = address
    m.frames = n_frame
    m.type = kind
    m.tracks = [{} for _ in nodes]
    order = [k for bit, k in ((MTYPE_POS, 'pos'), (MTYPE_ANG, 'ang'), (MTYPE_SCL, 'scl')) if kind & bit]
    size = factors * 8
    at = mdata
    for node in nodes:
        if node.flags & EVAL_SKIP:
            continue
        rec = mem.unpack("<%dI" % (factors * 2), at)
        at += size
        for f, key in enumerate(order[:factors]):
            p, n = rec[f], rec[factors + f]
            if not p or not n:
                continue
            raw = mem.array([("frame", "<u4"), ("key", "<i4" if key == 'ang' else "<f4", (3,))], p, n)
            m.tracks[node.index][key] = (raw["frame"].astype(np.float64), raw["key"].astype(np.float64))
    return m


def sample(track, key, default, frames):
    """A factor at each of frames, blended linearly between its keys as the
    game blends them (angles too, without turning the short way)."""
    keys = track.get(key)
    if keys is None:
        return np.tile(np.asarray(default, np.float64), (len(frames), 1))
    at, values = keys
    return np.stack([np.interp(frames, at, values[:, i]) for i in range(3)], axis=1)


def quat_mul(a, b):
    aw, ax, ay, az = np.moveaxis(a, -1, 0)
    bw, bx, by, bz = np.moveaxis(b, -1, 0)
    return np.stack([
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    ], axis=-1)


def quats(angles, zxy):
    """Quaternions (w, x, y, z) of SA angle triples: the point turns about x,
    then y, then z, or z, x, y under NJD_EVAL_ZXY_ANG."""
    half = np.asarray(angles, np.float64) * (ANG_TO_RAD * 0.5)
    c, s = np.cos(half), np.sin(half)
    zero = np.zeros(len(half))
    qx = np.stack([c[:, 0], s[:, 0], zero, zero], axis=-1)
    qy = np.stack([c[:, 1], zero, s[:, 1], zero], axis=-1)
    qz = np.stack([c[:, 2], zero, zero, s[:, 2]], axis=-1)
    if zxy:
        return quat_mul(qy, quat_mul(qx, qz))
    return quat_mul(qz, quat_mul(qy, qx))


def quat_matrix(q):
    w, x, y, z = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


def local_matrix(pos, ang, scl, zxy):
    m = np.eye(4)
    m[:3, :3] = quat_matrix(quats([ang], zxy)[0]) * np.asarray(scl, np.float64)
    m[:3, 3] = pos
    return m


def rest_matrices(nodes):
    out = []
    for n in nodes:
        m = local_matrix(n.pos, n.ang, n.scl, bool(n.flags & EVAL_ZXY_ANG))
        out.append(m if n.parent is None else out[n.parent.index] @ m)
    return out


WELD_BOTH, WELD_TO_A, WELD_TO_B = 1, 2, 3


def read_welds(mem, address, limit=64):
    """[(root, object a, object b, kind, [(index a, index b)])]: the vertex
    pairs a player's joints share."""
    out = []
    for i in range(limit):
        base, a, b, count, kind, _na, _nb, _verts, indices = mem.unpack("<IIIBbBBII", address + i * 24)
        if not base:
            break
        if kind in (WELD_BOTH, WELD_TO_A, WELD_TO_B) and a and b and indices:
            pairs = mem.array("<u2", indices, count * 2).reshape(-1, 2).tolist()
            out.append((base, a, b, kind, [tuple(p) for p in pairs]))
    return out


def read_texlist(mem, address):
    names, count = mem.unpack("<II", address)
    if not names or count > 512:
        raise NinjaError("0x%08x isn't a texlist" % address)
    out = []
    for i in range(count):
        p = mem.u32(names + i * 12)
        try:
            out.append(mem.string(p, 32) if p else "")
        except NinjaError:
            out.append("")
    return out
