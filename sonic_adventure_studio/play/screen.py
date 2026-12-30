# SPDX-License-Identifier: GPL-3.0-or-later
"""Draws in the viewport what the game sends the video chip besides models: its HUD and its effects.

The game works these out for its own screen. What belongs to the world is put
back there, where its camera saw it, so that any view shows it in place.
"""

import gpu
import numpy as np
from gpu.types import Buffer, GPUBatch, GPUIndexBuf, GPUShaderCreateInfo, GPUStageInterfaceInfo, GPUTexture, GPUVertBuf, GPUVertFormat
from mathutils import Matrix

from ..disc import build
from ..game import video

SCREEN_W, SCREEN_H = 640.0, 480.0
#: how the chip mixes a texture with its corners' colors
DECAL, MODULATE, DECAL_ALPHA, MODULATE_ALPHA = range(4)

VERTEX = """
void main()
{
    gl_Position = matrix * vec4(pos, 1.0);
    shade = color;
    glow = offset;
    at = uv;
}
"""
# the chip's own steps: filter the texture, mix it with the corners' colors, and hand on premultiplied color
FRAGMENT = """
int wrap(int x, int size, bool hold)
{
    return hold ? clamp(x, 0, size - 1) : ((x % size) + size) % size;
}

vec4 texel(ivec2 p, ivec2 size)
{
    return texelFetch(image, ivec2(wrap(p.x, size.x, (mode & 4096) != 0), wrap(p.y, size.y, (mode & 8192) != 0)), 0);
}

vec3 to_linear(vec3 c)
{
    return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(vec3(0.04045), c));
}

void main()
{
    vec4 c = shade;
    if ((mode & 16) == 0) {
        c.a = 1.0;
    }
    if ((mode & 1) != 0) {
        ivec2 size = textureSize(image, 0);
        vec4 t;
        if ((mode & 64) != 0) {
            vec2 p = at * vec2(size) - 0.5;
            ivec2 q = ivec2(floor(p));
            vec2 f = p - vec2(q);
            t = mix(mix(texel(q, size), texel(q + ivec2(1, 0), size), f.x),
                    mix(texel(q + ivec2(0, 1), size), texel(q + ivec2(1, 1), size), f.x), f.y);
        } else {
            t = texel(ivec2(floor(at * vec2(size))), size);
        }
        if ((mode & 32) != 0) {
            t.a = 1.0;
        }
        int how = (mode >> 1) & 3;
        if (how == 0) {
            c = t;
        } else if (how == 1) {
            c = vec4(t.rgb * c.rgb, t.a);
        } else if (how == 2) {
            c = vec4(mix(c.rgb, t.rgb, t.a), c.a);
        } else {
            c *= t;
        }
        c.rgb += glow.rgb;
    }
    c = clamp(c, 0.0, 1.0);
    if ((mode & 256) != 0 && c.a < 0.5) {
        discard;
    }
    int source = (mode >> 9) & 3;
    vec3 add = source == 0 ? c.rgb * c.a : source == 1 ? c.rgb : vec3(0.0);
    // Blender's view mixes light, the chip mixed what the screen shows. What covers comes out as the chip's over
    // black and over a light grey and close between, and black over anything is exact. What glows is right over mid grey
    if ((mode & 2048) != 0) {
        result = vec4(add, 0.0);
    } else if ((mode & 128) != 0) {
        result = vec4(to_linear(add), 1.0);
    } else {
        vec3 lit = to_linear(add);
        result = vec4(lit, 1.0 - dot(min((to_linear(min(add + 0.6 * (1.0 - c.a), 1.0)) - lit) / 0.3185, 1.0), vec3(1.0 / 3.0)));
    }
}
"""

_shader = None


def shader():
    global _shader
    if _shader is None:
        between = GPUStageInterfaceInfo("sas_screen")
        between.smooth('VEC4', "shade")
        between.smooth('VEC4', "glow")
        between.smooth('VEC2', "at")
        info = GPUShaderCreateInfo()
        info.push_constant('MAT4', "matrix")
        info.push_constant('INT', "mode")
        info.sampler(0, 'FLOAT_2D', "image")
        info.vertex_in(0, 'VEC3', "pos")
        info.vertex_in(1, 'VEC2', "uv")
        info.vertex_in(2, 'VEC4', "color")
        info.vertex_in(3, 'VEC4', "offset")
        info.vertex_out(between)
        info.fragment_out(0, 'VEC4', "result")
        info.vertex_source(VERTEX)
        info.fragment_source(FRAGMENT)
        _shader = gpu.shader.create_from_info(info)
    return _shader


def blend_mode(batch):
    """The shader's mode for a batch, from the header the game sent."""
    control, word = int(batch["control"]), int(batch["blend"])
    source, destination = word >> video.SRC_SHIFT & 7, word >> video.DST_SHIFT & 7
    mode = (word >> 6 & 3) << 1
    mode |= 1 if batch["texture"] else 0
    mode |= 16 if word >> 20 & 1 else 0  # the corners' alpha counts
    mode |= 32 if word >> 19 & 1 else 0  # the texture's doesn't
    mode |= 64 if word >> 13 & 3 else 0  # smooth
    mode |= 4096 if word >> 16 & 1 else 0
    mode |= 8192 if word >> 15 & 1 else 0
    if batch["list"] == video.OPAQUE:
        mode |= 128 | 1 << 9
    elif batch["list"] == video.PUNCH_THROUGH:
        mode |= 128 | 256 | 1 << 9
    else:
        mode |= (1 if source == video.ONE else 2 if source == video.ZERO else 0) << 9
        if destination == video.ONE:
            mode |= 2048
        elif destination == video.ZERO:
            mode |= 128
    if not control & 4:
        pass  # no offset color: the native part gives zeros
    return mode


class Layer:
    """Batches ready to draw: each a run of corners, its texture and its mode."""

    __slots__ = ("vertices", "runs", "count")

    def __init__(self, places, uv, color, glow, runs):
        """places (n, 3) are the corners' own places, for the matrix they are drawn with. runs are
        [(first corner, how many, mode, texture)]."""
        self.runs, self.count = runs, len(places)
        self.vertices = None
        if not self.count:
            return
        form = GPUVertFormat()
        for name, size in (("pos", 3), ("uv", 2), ("color", 4), ("offset", 4)):
            form.attr_add(id=name, comp_type='F32', len=size, fetch_mode='FLOAT')
        self.vertices = GPUVertBuf(form, self.count)
        self.vertices.attr_fill("pos", np.ascontiguousarray(places, np.float32))
        self.vertices.attr_fill("uv", np.ascontiguousarray(uv, np.float32))
        self.vertices.attr_fill("color", np.ascontiguousarray(color, np.float32))
        self.vertices.attr_fill("offset", np.ascontiguousarray(glow, np.float32))

    @classmethod
    def of_batches(cls, places, corners, batches):
        """What the game sent: places are those of all corners."""
        runs, picks, at = [], [], 0
        for b in batches:
            first, count = int(b["first"]), int(b["count"])
            mode, texture = blend_mode(b), int(b["texture"])
            picks.append(np.arange(first, first + count))
            if runs and runs[-1][2:] == [mode, texture]:
                runs[-1][1] += count
            else:
                runs.append([at, count, mode, texture])
            at += count
        pick = np.concatenate(picks) if picks else np.zeros(0, np.int64)
        c = corners[pick]
        return cls(places[pick], c["uv"], c["color"] / 255.0, c["offset"] / 255.0, runs)

    def draw(self, matrix, texture_of, solid=False):
        """Draw it with a matrix. texture_of gives a run's texture as a GPUTexture, and solid has what can't be seen
        through hide what is behind it."""
        if not self.count:
            return
        s = shader()
        s.bind()
        gpu.state.blend_set('ALPHA_PREMULT')
        s.uniform_float("matrix", matrix)
        for first, count, mode, texture in self.runs:
            if solid:
                gpu.state.depth_mask_set(mode & 128 != 0)
            s.uniform_int("mode", mode)
            s.uniform_sampler("image", texture_of(texture))
            index = GPUIndexBuf(type='TRIS', seq=np.arange(first, first + count, dtype=np.int32).reshape(-1, 3))
            GPUBatch(type='TRIS', buf=self.vertices, elem=index).draw(s)
        gpu.state.blend_set('NONE')


def texture_from(pixels):
    """A GPUTexture of pixels (height, width, 4) from 0 to 1, the top row first."""
    return GPUTexture((pixels.shape[1], pixels.shape[0]), format='RGBA8',
                      data=Buffer('FLOAT', pixels.size, np.ascontiguousarray(pixels, np.float32).ravel()))


def white():
    """What is drawn without a texture."""
    if _white[0] is None:
        _white[0] = texture_from(np.ones((1, 1, 4), np.float32))
    return _white[0]


_white = [None]


class Screen:
    """The HUD and effects of a session, for the viewport."""

    def __init__(self, session, scale):
        self.session = session
        self.scale = scale
        self.textures = {}  # number -> [Texture, version, GPUTexture]
        self.picture = None
        self.taken = None  # the session.Draws it is of
        self.world = self.flat = None  # Layers, made when they are first drawn

    def take(self, draws):
        """Keep what the game has just drawn, but for what armatures show."""
        if draws is self.taken:
            return
        self.taken = draws
        s = self.session
        self.picture = p = s.video.picture()
        mark = p.batches["mark"].astype(np.int64) - video.MARK_GLASS
        if draws.known.any():
            # solid copies of a character look like it only with its own materials: objects show those
            of = np.nonzero((mark >= 0) & (mark < len(draws.models)))[0]
            clear = np.isin(p.batches["list"][of], (video.OPAQUE, video.PUNCH_THROUGH), invert=True)
            shows = np.concatenate([[0], np.cumsum(p.corners["color"][:, 3] > 0)])
            first = p.batches["first"][of[clear]].astype(np.int64)
            clear[clear] = shows[first + p.batches["count"][of[clear]]] > shows[first]
            seen_through = np.zeros(len(draws.models), bool)
            seen_through[mark[of[clear]]] = True
            sent = np.zeros(len(draws.models), bool)
            sent[mark[of]] = True
            draws.solid = draws.known & ~draws.own & sent & ~seen_through
            theirs = np.zeros(len(mark), bool)
            theirs[of] = (draws.own | draws.solid)[mark[of]]
            p.batches, p.on_screen = p.batches[~theirs], p.on_screen[~theirs]
        self.places = world_places(s, self.picture.corners["at"], self.scale)
        self.world = self.flat = None

    def _texture(self, number):
        have = self.textures.get(number)
        source = self.session.video.textures.get(number)
        if have is not None and (source is None or have[0] is source and have[1] == source.version):
            return have[2]
        if source is None:
            return white()
        made = texture_from(source.pixels() / 255.0)
        self.textures[number] = [source, source.version, made]
        return made

    def draw_world(self):
        """The effects, in a view's own space."""
        p = self.picture
        if p is None:
            return
        if self.world is None:
            self.world = Layer.of_batches(self.places, p.corners, p.batches[~p.on_screen])
        gpu.state.depth_test_set('LESS_EQUAL')
        self.world.draw(gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix(), self._texture, True)
        gpu.state.depth_mask_set(False)
        gpu.state.depth_test_set('NONE')

    def draw_flat(self, x, y, width, height):
        """The HUD, its screen filling the rectangle given in pixels from the region's bottom left."""
        p = self.picture
        if p is None:
            return
        if self.flat is None:
            places = p.corners["at"].copy()
            places[:, 2] = 0.0
            self.flat = Layer.of_batches(places, p.corners, p.batches[p.on_screen])
        place = Matrix(((width / SCREEN_W, 0.0, 0.0, x), (0.0, -height / SCREEN_H, 0.0, y + height), (0.0, 0.0, 1.0, 0.0),
                        (0.0, 0.0, 0.0, 1.0)))
        self.flat.draw(gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix() @ place, self._texture)


def world_places(session, at, scale):
    """Where in Blender's world screen places (n, 3), of x, y and 1 / depth, are."""
    if not len(at):
        return np.zeros((0, 3), np.float32)
    cam = session.camera()
    distance, center_x, center_y = session.screen()
    depth = 1.0 / np.maximum(at[:, 2].astype(np.float64), 1e-6)
    right, down = (at[:, 0] - center_x) * depth / distance, (at[:, 1] - center_y) * depth / distance
    out = cam.pos + right[:, None] * cam.axes[0] - down[:, None] * cam.axes[1] - depth[:, None] * cam.axes[2]
    return (out @ np.asarray(build.TO_BLENDER).T * scale).astype(np.float32)
