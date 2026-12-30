# SPDX-License-Identifier: GPL-3.0-or-later
"""The faces a character's talking head can make: their names, and pictures of them to pick from.

The pictures are drawn from the head's own mesh, shape keys and textures, a
face at a time while Blender is idle, so that no panel waits for them.
"""

import time

import bpy
import numpy as np
from bpy.utils import previews

from . import mouth

SIZE = 112      # of a picture, in pixels each way
FINER = 2       # drawn this much larger, then averaged
TURN, LIFT = 0.36, 0.08  # how the camera looks at the face, in radians: from its side and from above
LIGHT = np.array([-0.62, -0.38, 0.68])

#: how much nearer to look at some: whiskers and ears that move with the face make it seem larger
NEARER = {"TAILS": 0.72, "AMY": 0.8, "BIG": 0.42}

#: what each face is, by looking at them. All heads but Big's have these
NAMES = {
    0: ("Neutral", "No expression, the eyes open"),
    1: ("Lids Low", "The eyelids a little down"),
    2: ("Squint", "The eyes nearly closed"),
    3: ("Eyes Shut", "The eyes closed"),
    4: ("Talk 1", "The mouth a little open"),
    5: ("Talk 2", "The mouth nearly closed"),
    6: ("Talk 3", "The mouth small"),
    7: ("Talk 4", "The mouth half open"),
    8: ("Talk 5", "The mouth wide open"),
    9: ("Shout", "The mouth as wide as it goes, the eyes wide"),
    10: ("Grimace", "The mouth stretched wide"),
    11: ("Sad", "The brows up in the middle"),
    12: ("Sad Talk", "Sad, with the mouth open"),
    13: ("Annoyed", "The brows down"),
    14: ("Angry Shout", "Angry, with the mouth wide open"),
    15: ("Angry", "The brows down hard, the mouth closed"),
    16: ("Laugh", "The mouth open in a laugh"),
    17: ("Smile", "Smiling with the mouth open"),
    18: ("Grin", "The mouth open to one side"),
    19: ("Smirk", "A smile to one side"),
    20: ("Smirk 2", "A smaller smile to one side"),
}
BIGS = {
    0: ("Neutral", "The ears up, the mouth closed"),
    1: ("Ears 1", "The ears a little down"),
    2: ("Ears 2", "The ears half down"),
    3: ("Ears 3", "The ears down"),
    4: ("Talk 1", "The mouth a little open"),
    5: ("Talk 2", "The mouth half open"),
    6: ("Talk 3", "The mouth open"),
    7: ("Talk 4", "The mouth open wide"),
}

_previews = None
_pictures = {}  # what a head is known by -> {shape: its icon}
_waiting = []   # [(what it is known by, what draws it)]


def names_of(armature):
    return BIGS if armature is not None and armature.get("sas_character") == "BIG" else NAMES


def name_of(armature, shape):
    return names_of(armature).get(shape, ("Face %d" % shape, ""))[0]


def head_of(armature):
    """The mesh of an armature's talking head, or None."""
    heads = [o for o in mouth.talkers(armature) if o.get(mouth.TALK) == 'HEAD']
    return next((o for o in heads if "fly" not in o.name), heads[0] if heads else None)


def _body_of(head):
    """The mesh that wears a talking head, or None."""
    bodies = [o for o in mouth.talkers(head.parent) if o.get(mouth.TALK) == 'BODY']
    name = head.name.rsplit(" talking", 1)[0]
    return next((o for o in bodies if o.name == name), bodies[0] if bodies else None)


def shapes_of(head):
    """The numbers of its faces: 0 is the one it has without any shape key."""
    blocks = head.data.shape_keys.key_blocks
    return [0] + [n for n in range(1, 64) if mouth.shape_name(n) in blocks]


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------

class _Mesh:
    """A head's triangles as arrays."""

    def __init__(self, head):
        mesh = head.data
        mesh.calc_loop_triangles()
        n = len(mesh.loop_triangles)
        self.corners = np.empty(n * 3, np.int32)
        mesh.loop_triangles.foreach_get("vertices", self.corners)
        self.corners = self.corners.reshape(-1, 3)
        loops = np.empty(n * 3, np.int32)
        mesh.loop_triangles.foreach_get("loops", loops)
        self.slots = np.empty(n, np.int32)
        mesh.loop_triangles.foreach_get("material_index", self.slots)
        uv = np.zeros(len(mesh.loops) * 2, np.float32)
        if mesh.uv_layers:
            mesh.uv_layers[0].data.foreach_get("uv", uv)
        self.uv = uv.reshape(-1, 2)[loops].reshape(-1, 3, 2)
        self.looks = [_look(m) for m in mesh.materials] or [_look(None)]
        self.count = len(mesh.vertices)

    def places(self, obj, name=None):
        blocks = obj.data.shape_keys.key_blocks
        out = np.empty(self.count * 3, np.float32)
        (blocks[name] if name else blocks[0]).data.foreach_get("co", out)
        return out.reshape(-1, 3).astype(np.float64)


def _look(mat):
    """(texture's pixels or None, plain color, whether its texture's alpha counts, whether the texture lies as the normals
    face, as the disc has eyes that look at the camera) of a material. Colors are as the screen shows them."""
    if mat is None:
        return None, np.array([0.8, 0.8, 0.8]), False, False
    c = np.array(mat.diffuse_color[:3])
    plain = np.where(c <= 0.0031308, c * 12.92, 1.055 * np.maximum(c, 1e-6) ** (1 / 2.4) - 0.055)
    tex = next((n for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image is not None), None) if mat.node_tree else None
    if tex is None:
        return None, plain, False, False
    img = tex.image
    w, h = img.size
    pixels = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(pixels)
    return pixels.reshape(h, w, 4), plain, bool(tex.outputs["Alpha"].links), bool(tex.inputs["Vector"].links)


def _normals(points, corners):
    """The normal of each point, the same for points at one place: a head's parts meet without a seam."""
    a, b, c = (points[corners[:, i]] for i in range(3))
    flat = np.cross(b - a, c - a)
    _u, same = np.unique(np.round(points, 5), axis=0, return_inverse=True)
    same = same.ravel()
    total = np.zeros((same.max() + 1, 3))
    for i in range(3):
        np.add.at(total, same[corners[:, i]], flat)
    size = np.linalg.norm(total, axis=1, keepdims=True)
    return (total / np.maximum(size, 1e-12))[same]


class _Canvas:
    def __init__(self, side):
        self.color = np.zeros((side, side, 4))
        self.depth = np.full((side, side), -np.inf)

    def copy(self):
        out = _Canvas.__new__(_Canvas)
        out.color, out.depth = self.color.copy(), self.depth.copy()
        return out

    def draw(self, mesh, which, seen, light, facing):
        """The triangles which. seen are the points on the canvas, their third part how near; light the points' own, and
        facing their normals as places on a texture."""
        side = len(self.depth)
        for t in which:
            p = seen[mesh.corners[t]]
            low = np.maximum(np.ceil(p[:, :2].min(0) - 0.5), 0).astype(int)
            high = np.minimum(np.floor(p[:, :2].max(0) - 0.5), side - 1).astype(int)
            if (high < low).any():
                continue
            (ax, ay), (bx, by), (cx, cy) = p[:, :2]
            area = (bx - ax) * (cy - ay) - (cx - ax) * (by - ay)
            if abs(area) < 1e-9:
                continue
            x = np.arange(low[0], high[0] + 1) + 0.5
            y = np.arange(low[1], high[1] + 1)[:, None] + 0.5
            v = ((x - ax) * (cy - ay) - (cx - ax) * (y - ay)) / area
            w = ((bx - ax) * (y - ay) - (x - ax) * (by - ay)) / area
            u = 1.0 - v - w
            near = u * p[0, 2] + v * p[1, 2] + w * p[2, 2]
            part = (slice(low[1], high[1] + 1), slice(low[0], high[0] + 1))
            on = (u >= -1e-6) & (v >= -1e-6) & (w >= -1e-6) & (near > self.depth[part])
            if not on.any():
                continue
            pixels, plain, clear, mirrors = mesh.looks[min(mesh.slots[t], len(mesh.looks) - 1)]
            shade = light[mesh.corners[t]]
            lit = (u * shade[0] + v * shade[1] + w * shade[2])[on][:, None]
            if pixels is None:
                rgb = np.broadcast_to(plain, (int(on.sum()), 3))
            else:
                uv = facing[mesh.corners[t]] if mirrors else mesh.uv[t]
                at = u[on][:, None] * uv[0] + v[on][:, None] * uv[1] + w[on][:, None] * uv[2]
                h, wide = pixels.shape[:2]
                texel = pixels[np.floor(at[:, 1] * h).astype(int) % h, np.floor(at[:, 0] * wide).astype(int) % wide]
                rgb = texel[:, :3]
                if clear:
                    keep = texel[:, 3] > 0.5
                    if not keep.all():
                        rgb, lit = rgb[keep], lit[keep]
                        ys, xs = np.nonzero(on)
                        on = np.zeros_like(on)
                        on[ys[keep], xs[keep]] = True
            self.depth[part][on] = near[on]
            self.color[part][on] = np.concatenate([np.minimum(rgb * lit, 1.0), np.ones((len(rgb), 1))], 1)

    def small(self):
        side = len(self.depth) // FINER
        return self.color.reshape(side, FINER, side, FINER, 4).mean((1, 3))


def draw(head, size=SIZE):
    """All of a head's faces, one after another: (shape, picture (size, size, 4) from 0 to 1, the bottom row first)."""
    mesh = _Mesh(head)
    shapes = shapes_of(head)
    points = {s: mesh.places(head, mouth.shape_name(s) if s else None) for s in shapes}
    base = points[0]
    moved = np.zeros(mesh.count, bool)
    for s in shapes[1:]:
        moved |= np.abs(points[s] - base).max(1) > 1e-7
    # the disc's characters face -X
    right = np.array([np.sin(TURN), -np.cos(TURN), 0.0])
    ahead = -np.array([np.cos(TURN), np.sin(TURN), 0.0])  # from the face to the camera
    toward = ahead * np.cos(LIFT) + np.array([0.0, 0.0, np.sin(LIFT)])
    up = np.cross(toward, right)
    axes = np.stack([right, up, toward])
    # around the eyelids and the mouth: what moves most, as some faces move the ears and the hair a little too
    face = np.zeros(mesh.count, bool)
    for s in (3, 4):
        if s in points:
            far = np.linalg.norm(points[s] - base, axis=1)
            face |= far > max(far.max() * 0.25, 1e-7)
    flat = (base[face] if face.any() else base) @ axes[:2].T
    chin = flat[:, 1].min()
    middle = (flat.min(0) + flat.max(0)) / 2.0 + (0.0, 0.12 * np.ptp(flat[:, 1]))
    reach = max(float(np.ptp(flat, 0).max()) * 0.95 * NEARER.get(head.parent.get("sas_character"), 1.0), 1e-6)
    side = size * FINER
    to = LIGHT / np.linalg.norm(LIGHT)

    def look(p, mesh=mesh):
        seen = p @ axes.T
        seen[:, :2] = ((seen[:, :2] - middle) / reach + 1.0) * side / 2.0
        n = _normals(p, mesh.corners)
        n *= np.where(n @ toward < -0.2, -1.0, 1.0)[:, None]
        return seen, 0.62 + 0.45 * np.maximum(n @ to, 0.0), n @ axes[:2].T * 0.5 + 0.5
    stays = ~moved[mesh.corners].any(1)
    # those that meet what moves have other normals with it: draw them each time
    under = _Canvas(side)
    under.draw(mesh, np.nonzero(stays)[0], *look(base))
    body = _body_of(head)
    if body is not None:
        # what the body keeps of its own head: the irises, and what lies around the face above its chin
        rest = _Mesh(body)
        own = rest.places(body, mouth.TALKING)
        corners = own[rest.corners]
        low, high = base.min(0), base.max(0)
        room = (high - low) * 0.1
        near = ((corners > low - room) & (corners < high + room)).all((1, 2)) & (corners @ axes[1] > chin).all(1)
        under.draw(rest, np.nonzero(near & (np.ptp(corners, 1).max(1) > 1e-7))[0], *look(own, rest))
    for s in shapes:
        canvas = under.copy()
        canvas.draw(mesh, np.nonzero(~stays)[0], *look(points[s]))
        yield s, canvas.small()


# --------------------------------------------------------------------------
# Icons
# --------------------------------------------------------------------------

def _known_by(head):
    return head.data.name, len(head.data.vertices), len(head.data.shape_keys.key_blocks)


def _keep(key, shape, picture):
    p = _previews.new("%s %d" % (key, shape))
    p.image_size = picture.shape[1], picture.shape[0]
    p.image_pixels_float.foreach_set(picture.astype(np.float32).ravel())
    _pictures[key][shape] = p.icon_id


def icons(head, now=False):
    """{shape: icon} of a head's faces: those that are drawn so far, unless now."""
    global _previews
    if _previews is None:
        _previews = previews.new()
    key = _known_by(head)
    if key not in _pictures:
        _pictures[key] = {}
        _waiting.append((key, draw(head)))
        if not bpy.app.background and not bpy.app.timers.is_registered(_go_on):
            bpy.app.timers.register(_go_on, first_interval=0.01)
    while now and any(k == key for k, _d in _waiting):
        _go_on()
    return _pictures[key]


def _go_on():
    until = time.perf_counter() + 0.06
    while _waiting and time.perf_counter() < until:
        key, drawing = _waiting[0]
        try:
            _keep(key, *next(drawing))
        except StopIteration:
            _waiting.pop(0)
        except (ReferenceError, AttributeError, KeyError, RuntimeError):
            _waiting.pop(0)  # the head was deleted before it was drawn
            _pictures.pop(key, None)
    for window in bpy.context.window_manager.windows if bpy.context.window_manager else ():
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                for region in area.regions:
                    if region.type == 'UI':  # not the view itself, which may take long to draw
                        region.tag_redraw()
    return 0.01 if _waiting else None


def register():
    pass


def unregister():
    global _previews
    _waiting.clear()
    _pictures.clear()
    if not bpy.app.background and bpy.app.timers.is_registered(_go_on):
        bpy.app.timers.unregister(_go_on)
    if _previews is not None:
        previews.remove(_previews)
        _previews = None
