# SPDX-License-Identifier: GPL-3.0-or-later
"""Is it the game? Plays Sega's own recorded demos with the disc's program.

    py -3 tests/demos_test.py <US .gdi> [demo number]

A demo is only the pad's readings. A player that moves at all unlike the
game's misses a jump and dies, so playing one to its end takes the same
steps the console took. The disc has one for each of the six characters.
"""

import os
import subprocess
import sys
import time
import types

# the package without its __init__, which needs Blender
package = types.ModuleType("sas")
package.__path__ = [os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sonic_adventure_studio")]
sys.modules["sas"] = package
from sas.disc import library  # noqa: E402
from sas.game import machine  # noqa: E402

# the demo's place in the game's list (the others are events), and how it ends: its frames and rings
DEMOS = ((1, "Sonic", 1154, 62), (3, "Tails", 2328, 27), (5, "Knuckles", 890, 26), (7, "Amy", 1827, 24), (9, "Gamma", 1374, 82),
         (11, "Big", 2251, 5))
LATE = 8  # the console is late for its first frames after loading: they step three times


def play(path, demo):
    number, name, frames, want_rings = demo
    lib = library.open_library(path)
    m = machine.Machine(lib.file("1ST_READ.BIN"), lib.info["game"], lib.play_file, read_voice=lib.voice)
    m.set_pad(0)
    m.boot()
    m.put("I", m["demo_next"], number)
    m.run("demo_advance")
    m.run("stage_begin")
    t = time.time()
    seen = died = False
    for frame in range(3000):
        if frame >= LATE:
            m.run("timer_start")
        m.run("game_mode_step")
        mode = m.get("b", m["stage_mode"])
        seen = seen or mode == 15
        died = died or mode == 6
        if seen and mode not in (15, 5, 6):
            break
    rings = m.get("h", m["rings"])
    good = not died and (frame, rings) == (frames, want_rings)
    print("%s %s: %s after %d frames, %d rings, %.1f s" % ("ok  " if good else "FAIL", name, "died" if died else "played to its end",
                                                           frame, rings, time.time() - t))
    return good


def main():
    if len(sys.argv) > 2:
        return 0 if play(sys.argv[1], DEMOS[int(sys.argv[2])]) else 1
    runs = [subprocess.Popen([sys.executable, __file__, sys.argv[1], str(i)]) for i in range(len(DEMOS))]
    bad = sum(r.wait() != 0 for r in runs)
    print("%d of %d demos play as recorded" % (len(runs) - bad, len(runs)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
