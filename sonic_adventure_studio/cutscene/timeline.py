# SPDX-License-Identifier: GPL-3.0-or-later
"""Steps, frames and the SA1 event camera, shared by preview and export."""

import math

from mathutils import Vector

from ..core import sa1


def scene_fps(scene):
    return scene.render.fps / scene.render.fps_base


def step_to_frame(scene, cs, step):
    return cs.start_frame + step * scene_fps(scene) / sa1.EVENT_STEPS_PER_SECOND


def frame_to_step(scene, cs, frame):
    return int(round((frame - cs.start_frame) * sa1.EVENT_STEPS_PER_SECOND / scene_fps(scene)))


def frame_range(scene, cs):
    return cs.start_frame, int(math.ceil(step_to_frame(scene, cs, cs.length)))


def set_step(scene, cs, step):
    f = step_to_frame(scene, cs, step)
    whole = int(math.floor(f))
    scene.frame_set(whole, subframe=f - whole)


def sort_commands(cs):
    """Stable sort of a cutscene's commands by step."""
    cmds = cs.commands
    n = len(cmds)
    for i in range(1, n):
        j = i
        while j > 0 and cmds[j - 1].step > cmds[j].step:
            cmds.move(j, j - 1)
            j -= 1


# --------------------------------------------------------------------------
# SA1 easing (src/event/play.c: event_ease, event_ease_ang)
# --------------------------------------------------------------------------

def ease_t(ease, t):
    if ease == 'SMOOTH':
        return (1.0 - math.cos(math.pi * t)) * 0.5
    return t


def ease_value(ease, a, b, t):
    return a + (b - a) * ease_t(ease, t)


def ang_delta(a, b):
    """Shortest signed difference b - a between Ninja angles."""
    d = (int(round(b)) - int(round(a))) & 0xFFFF
    return d - 0x10000 if d >= 0x8000 else d


def ease_angle(ease, a, b, t):
    return a + ang_delta(a, b) * ease_t(ease, t)


class EventCamera:
    """Steps the SA1 event camera exactly as event_camera_step does for
    set_pos / set_ang / set_fov / look_at commands."""

    def __init__(self, pos=None, ang=(0, 0, 0), fov=0x31c7):
        self.pos = Vector(pos) if pos is not None else Vector((0.0, 0.0, 0.0))
        self.ang = [float(a) for a in ang]
        self.fov = float(fov)
        self.pos_from = self.pos.copy()
        self.pos_to = self.pos.copy()
        self.pos_ease, self.pos_steps, self.pos_step = 'LINEAR', 0, 0
        self.ang_from = list(self.ang)
        self.ang_to = list(self.ang)
        self.ang_ease, self.ang_steps, self.ang_step = 'LINEAR', 0, 0
        self.fov_from = self.fov_to = self.fov
        self.fov_ease, self.fov_steps, self.fov_step = 'LINEAR', 0, 0
        self.look = None  # None, ('POINT', Vector), ('ACTOR', name, offset)
        self.roll = 0

    def set_pos(self, ease, steps, pos):
        self.pos_from = self.pos.copy()
        self.pos_to = Vector(pos)
        self.pos_ease, self.pos_steps, self.pos_step = ease, steps, 0
        if steps <= 0:
            self.pos = self.pos_to.copy()

    def set_ang(self, ease, steps, ang):
        self.look = None
        self.ang_from = list(self.ang)
        self.ang_to = [float(a) for a in ang]
        self.ang_ease, self.ang_steps, self.ang_step = ease, steps, 0
        if steps <= 0:
            self.ang = list(self.ang_to)

    def set_fov(self, ease, steps, fov):
        self.fov_from = self.fov
        self.fov_to = float(fov)
        self.fov_ease, self.fov_steps, self.fov_step = ease, steps, 0
        if steps <= 0:
            self.fov = self.fov_to

    def look_at(self, ease, steps, target, roll=0):
        self.look = target
        self.roll = roll
        self.ang_from = list(self.ang)
        self.ang_ease, self.ang_steps, self.ang_step = ease, steps, 0

    def look_clear(self):
        self.look = None

    @staticmethod
    def aim(frm, to, roll=0):
        """event_camera_aim."""
        dx = frm.x - to.x
        dz = frm.z - to.z
        dist = math.sqrt(dx * dx + dz * dz)
        ang_y = math.atan2(dx, dz) * sa1.ANGLE_TURN / sa1.TAU
        ang_x = math.atan2(to.y - frm.y, dist) * sa1.ANGLE_TURN / sa1.TAU
        return [ang_x, ang_y, float(roll)]

    def step(self, look_point=None):
        if self.pos_step < self.pos_steps:
            self.pos_step += 1
            t = self.pos_step / self.pos_steps
            k = ease_t(self.pos_ease, t)
            self.pos = self.pos_from.lerp(self.pos_to, k)
        if self.look is not None and look_point is not None:
            self.ang_to = self.aim(self.pos, look_point, self.roll)
            if self.ang_step < self.ang_steps:
                self.ang_step += 1
                t = self.ang_step / self.ang_steps
                self.ang = [ease_angle(self.ang_ease, a, b, t) for a, b in zip(self.ang_from, self.ang_to)]
            else:
                self.ang = list(self.ang_to)
        elif self.ang_step < self.ang_steps:
            self.ang_step += 1
            t = self.ang_step / self.ang_steps
            self.ang = [ease_angle(self.ang_ease, a, b, t) for a, b in zip(self.ang_from, self.ang_to)]
        if self.fov_step < self.fov_steps:
            self.fov_step += 1
            t = self.fov_step / self.fov_steps
            self.fov = ease_value(self.fov_ease, self.fov_from, self.fov_to, t)


# --------------------------------------------------------------------------
# Fitting sampled motion to SA1 eased moves
# --------------------------------------------------------------------------

#: a move may stray by this share of its own size as well as the tolerance
RELATIVE_TOLERANCE = 0.02


def _segment_error(points, angles, lo, hi, ease, pos_tol, ang_tol):
    """Largest normalised error of one eased move from lo to hi, and where."""
    worst = 0.0
    worst_i = None
    n = hi - lo
    if n <= 1:
        return 0.0, None
    p0, p1 = points[lo], points[hi]
    a0, a1 = angles[lo] if angles else None, angles[hi] if angles else None
    pos_tol = max(pos_tol, RELATIVE_TOLERANCE * (p1 - p0).length)
    if angles:
        turn = max(abs(ang_delta(a0[c], a1[c])) for c in range(3)) * 360.0 / sa1.ANGLE_TURN
        ang_tol = max(ang_tol, RELATIVE_TOLERANCE * turn)
    for i in range(lo + 1, hi):
        t = (i - lo) / n
        k = ease_t(ease, t)
        err = 0.0
        if points is not None:
            err = (p0.lerp(p1, k) - points[i]).length / max(pos_tol, 1e-6)
        if angles:
            ae = 0.0
            for c in range(3):
                want = a0[c] + ang_delta(a0[c], a1[c]) * k
                ae = max(ae, abs(ang_delta(want, angles[i][c])))
            err = max(err, ae * 360.0 / sa1.ANGLE_TURN / max(ang_tol, 1e-6))
        if err > worst:
            worst = err
            worst_i = i
    return worst, worst_i


def _rest_ratio(points, angles, lo, hi):
    """How fast the motion is at the ends of lo..hi against its average
    (0 at rest). A smooth ease stops at both ends, so chaining smooth moves
    through a motion that doesn't stop would stutter."""
    n = hi - lo
    if n < 3:
        return 1.0
    worst = 0.0
    if points is not None:
        avg = (points[hi] - points[lo]).length / n
        if avg > 1e-6:
            v0 = (points[lo + 1] - points[lo]).length
            v1 = (points[hi] - points[hi - 1]).length
            worst = max(worst, v0 / avg, v1 / avg)
    if angles:
        for c in range(3):
            avg = abs(ang_delta(angles[lo][c], angles[hi][c])) / n
            if avg > 1.0:
                v0 = abs(ang_delta(angles[lo][c], angles[lo + 1][c]))
                v1 = abs(ang_delta(angles[hi - 1][c], angles[hi][c]))
                worst = max(worst, v0 / avg, v1 / avg)
    return worst


def fit_moves(points, angles, breaks, pos_tol=0.1, ang_tol=0.35, merge=False):
    """Split [breaks[0], breaks[-1]] into eased moves that stay within
    tolerance. Returns [(lo, hi, ease)]. Smooth (sine in-out) is only used
    where the motion starts and ends at rest."""
    out = []

    def best(lo, hi):
        el, il = _segment_error(points, angles, lo, hi, 'LINEAR', pos_tol, ang_tol)
        if _rest_ratio(points, angles, lo, hi) < 0.4:
            es, is_ = _segment_error(points, angles, lo, hi, 'SMOOTH', pos_tol, ang_tol)
            if es < el:
                return es, is_, 'SMOOTH'
        return el, il, 'LINEAR'

    def fit(lo, hi, depth=0):
        err, worst_i, ease = best(lo, hi)
        if err <= 1.0 or worst_i is None or depth > 40:
            out.append((lo, hi, ease))
            return
        fit(lo, worst_i, depth + 1)
        fit(worst_i, hi, depth + 1)

    for lo, hi in zip(breaks, breaks[1:]):
        if hi > lo:
            fit(lo, hi)
    if merge and len(out) > 1:
        merged = [out[0]]
        for seg in out[1:]:
            lo = merged[-1][0]
            hi = seg[1]
            err, _i, ease = best(lo, hi)
            if err <= 1.0:
                merged[-1] = (lo, hi, ease)
            else:
                merged.append(seg)
        out = merged
    return out


def fit_scalar(values, breaks, tol):
    """fit_moves for one number a step (angle of view)."""
    pts = [Vector((v, 0.0, 0.0)) for v in values]
    return fit_moves(pts, None, breaks, tol, merge=True)


def unwrap_angles(angles):
    """Make each component continuous over time (no 0xffff -> 0 jumps)."""
    out = []
    prev = None
    for a in angles:
        if prev is None:
            cur = [float(x) for x in a]
        else:
            cur = [p + ang_delta(p, x) for p, x in zip(prev, a)]
        out.append(cur)
        prev = cur
    return out
