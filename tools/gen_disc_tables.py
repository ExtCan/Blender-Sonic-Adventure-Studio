# SPDX-License-Identifier: GPL-3.0-or-later
"""Write sonic_adventure_studio/disc/sa1_tables.json from the SA1 decompilation.

    py -3 tools/gen_disc_tables.py <path to sonic-adventure-main> [<US .gdi>]

Records where each character's model, textures, action table and welds sit
in each release's files, and the names of the actions, so SAS can read them
from a disc without the decompilation, and the addresses play mode needs of
the game's program. The US disc, only read, gives the
models' node order, which names their bones. Development only: SAS ships the
JSON.
"""

import json
import os
import re
import sys
import types

REGIONS = {
    "jp": {"product": "HDR-0001", "dir": "SONICADV", "parent": None},
    "us": {"product": "MK-51000", "dir": "SONICADV", "parent": None},
    "eu": {"product": "MK-51000-50", "dir": "SONICAD", "parent": "us"},
}

# key, label, C prefix, PVM on the disc, image of its model, motion image, source of its action table
CHARACTERS = (
    ("SONIC", "Sonic", "sonic", "SONIC", "1st_read", "s_mot", "src/player/sonic.c"),
    ("TAILS", "Tails", "tails", "MILES", "1st_read", "s_mot", "src/player/tails.c"),
    ("KNUCKLES", "Knuckles", "knuckles", "KNUCKLES", "1st_read", "k_mot", "src/player/knuckles.c"),
    ("AMY", "Amy", "amy", "AMY", "1st_read", "a_mot", "src/player/amy.c"),
    ("BIG", "Big", "big", "BIG", "1st_read", "b_mot", "src/player/big.c"),
    ("E102", "E-102 Gamma", "e102", "E102", "1st_read", "e_mot", "src/player/e102.c"),
    ("EGGMAN", "Dr. Eggman", "eggman", "EGGMAN", "1st_read", None, "src/player/eggman.c"),
    ("TIKAL", "Tikal", "tikal", "TIKAL", "tikal_prog", None, "modules/tikal_prog/tikal.c"),
    ("SUPER_SONIC", "Super Sonic", "super_sonic", "SUPERSONIC", "b_chaos7", "s_mot", "src/player/sonic.c"),
)
#: whose actions and welds are part of someone else's tables: image, prefix, and what begins the names of the rows that are theirs
SHARED = {"SUPER_SONIC": ("1st_read", "sonic", "super_")}

IMAGES = {
    "1st_read": "1ST_READ.BIN",
    "s_mot": "S_MOT.PRS",
    "a_mot": "A_MOT.PRS",
    "b_mot": "B_MOT.PRS",
    "e_mot": "E_MOT.PRS",
    "k_mot": "K_MOT.PRS",
    "tikal_prog": "TIKAL_PROG.PRS",
    "b_chaos7": "B_CHAOS7.PRS",
}


def image_dir(root, region, image):
    for r in (region, REGIONS[region]["parent"]):
        if r:
            d = os.path.join(root, "config", r, image)
            if os.path.isdir(d):
                return d
    raise SystemExit(f"no config for {image} in {region}")


def symbols(root, region, image):
    out = {}
    with open(os.path.join(image_dir(root, region, image), "symbols.txt"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            addr, name = line.split()[:2]
            out.setdefault(name, int(addr, 16))
    return out


def base(root, region, image):
    if image == "1st_read":
        return 0x8C010000
    with open(os.path.join(image_dir(root, region, image), "splits.txt"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            parts = line.split()
            if len(parts) >= 3 and parts[1].startswith("0x"):  # not the file's fill byte
                return int(parts[1], 16)
    raise SystemExit(f"no sections for {image}")


# the game's own REGION_ order: by release date
REGION_VALUES = {"jp": 0, "eu": 1, "us": 2}


def preprocess(text, region):
    """The lines a matching build of a region compiles (REGION tests only)."""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), text, flags=re.S)
    values = {"REGION": REGION_VALUES[region], "REGION_JAPAN": 0, "REGION_EUROPE": 1, "REGION_USA": 2, "REGION_US": 2}
    out = []
    stack = []  # [taken now, some branch taken]
    for line in text.split("\n"):
        t = line.strip()
        if t.startswith(("#ifdef", "#ifndef")):
            on = t.startswith("#ifndef")
            stack.append([on, on])
        elif t.startswith("#if"):
            on = bool(eval(re.sub(r"\b[A-Z_]+\b", lambda m: str(values.get(m.group(), 0)), t[3:]), {}))  # pylint: disable=eval-used
            stack.append([on, on])
        elif t.startswith("#else"):
            stack[-1] = [not stack[-1][1], True]
        elif t.startswith("#endif"):
            stack.pop()
        elif all(x[0] for x in stack):
            out.append(line)
    return "\n".join(out)


def table_names(root, source, array, region):
    """The first member of each entry of a C array, by index (None for NULL)."""
    with open(os.path.join(root, source), encoding="utf-8") as f:
        text = preprocess(f.read(), region)
    m = re.search(r"\b%s\[[^\]]*\]\s*=\s*\{" % re.escape(array), text)
    if not m:
        raise SystemExit(f"{array} isn't in {source}")
    body = text[m.end():text.index("};", m.end())]
    names = []
    for entry in re.findall(r"\{([^{}]*)\}", body):
        first = entry.split(",", 1)[0].strip().lstrip("&")
        names.append(None if first in ("NULL", "0", "") else first)
    return names


def row_names(root, source):
    """{index: name} from the enum of the character's actions."""
    paths = [source, source[:-2] + ".h"]
    for path in paths:
        full = os.path.join(root, path)
        if not os.path.isfile(full):
            continue
        with open(full, encoding="utf-8") as f:
            text = preprocess(f.read(), "us")
        for body in re.findall(r"enum\s*\w*\s*\{([^}]*)\}", text):
            if not re.search(r"\bACTION_STAND\b", body):
                continue
            rows, value = {}, 0
            for item in body.split(","):
                m = re.match(r"\s*ACTION_(\w+)\s*(?:=\s*(\w+))?\s*$", item)
                if not m:
                    continue
                if m.group(2):
                    value = int(m.group(2), 0)
                if m.group(1) != "COUNT":
                    rows.setdefault(str(value), m.group(1).lower())
                value += 1
            return rows
    return {}


def sha_of(root, region, file):
    with open(os.path.join(root, "config", region, "SHA256SUMS"), encoding="utf-8") as f:
        for line in f:
            digest, _, path = line.strip().partition("  ")
            if path == "orig/" + file:
                return digest
    return None


def node_names(root, key, prefix, image, out):
    """Each node's name in the model's tree, by its place in the walk."""
    if len(sys.argv) < 3:
        return []
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sonic_adventure_studio"))
    from disc import gdi, ninja, prs
    info = out["regions"]["us"]
    path, start = info["images"][image]
    with gdi.Disc(sys.argv[2]) as disc:
        data = disc.read(path)
    mem = ninja.Memory()
    mem.add(image, start, data if path.endswith(".BIN") else prs.decompress(data))
    by_address = {}
    for name, addr in symbols(root, "us", image).items():
        by_address.setdefault(addr, name)
    names = []
    for node in ninja.read_tree(mem, info["symbols"][image][prefix + "_object"], models=False):
        name = by_address.get(node.address, "")
        names.append(name[len(prefix) + 1:] if name.startswith(prefix + "_") else "")
    return names


#: the event whose file has the functions events share, which each event is linked with, and those SAS calls
HELPERS = "ev0001"
HELPER_NAMES = """
event_move event_move_turn event_move_stop_all event_fade_create event_sound_init event_sound_play event_sound_start
event_sound_fade_volume event_sound_stop event_sound_stop_all
""".split()
#: what of the program an event's script can name, by how the names end
LINKED = ("_object", "_action", "_motion", "_texlist", "_create", "_step")


# the US program's code: its own, then the console's libraries
US_CODE = ((0x8C010000, 0x8C110A00), (0x8C5FBC00, 0x8C666000))


def play_table(root, region):
    """What play mode calls, serves and reads of the game's program."""
    if "sas" not in sys.modules:
        # the package without its __init__, which needs Blender
        package = types.ModuleType("sas")
        package.__path__ = [os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sonic_adventure_studio")]
        sys.modules["sas"] = package
    from sas.game import event, machine, session
    # what is code in one release is in the others
    code = {n for n, a in symbols(root, "us", "1st_read").items() if any(s <= a < e for s, e in US_CODE)}
    demos = ["demo_next", "demo_advance"]  # for the tests
    return machine.game_table(symbols(root, region, "1st_read"), code, session.NAMES + event.NAMES + demos)


def main():
    root = sys.argv[1]
    out = {"regions": {}, "characters": {}}
    tables = {}
    wanted = set()
    for key, _label, prefix, _pvm, _image, _motions, source in CHARACTERS:
        prefix = SHARED[key][1] if key in SHARED else prefix
        for region in REGIONS:
            tables[key, region] = table_names(root, source, prefix + "_actions", region)
            wanted.update(n for n in tables[key, region] if n)
        with open(os.path.join(root, source), encoding="utf-8") as f:
            # Tikal's table is an include of the build's: its source declares what it has
            wanted.update(re.findall(r"^extern NJS_ACTION (\w+);", f.read(), re.M))
    prefixes = tuple(c[2] + "_" for c in CHARACTERS)
    for region, info in REGIONS.items():
        images = {}
        syms = {}
        for image, file in IMAGES.items():
            path = file if image == "1st_read" else f"{info['dir']}/{file}"
            images[image] = [path, base(root, region, image)]
            table = symbols(root, region, image)
            keep = {}
            for name, addr in table.items():
                if name in wanted:
                    keep[name] = addr
                elif name.endswith("_action") and (image != "1st_read" or name.startswith(prefixes)):
                    keep[name] = addr
                elif name.endswith(("_object", "_texlist", "_actions", "_welds", "_head", "_head_blend", "_mouth_shapes")) and name.startswith(prefixes):
                    keep[name] = addr
            syms[image] = keep
        out["regions"][region] = {
            "product": info["product"],
            "dir": info["dir"],
            "sha256": sha_of(root, region, "1ST_READ.BIN"),
            "images": images,
            "symbols": syms,
            "game": play_table(root, region),
            "linked": {n: a for n, a in symbols(root, region, "1st_read").items()
                       if n.endswith(LINKED) and not n.startswith("_") and n not in syms["1st_read"]},
            "helpers": {"file": f"{info['dir']}/{HELPERS.upper()}.PRS", "base": base(root, region, HELPERS),
                        "names": {n: a for n, a in symbols(root, region, HELPERS).items() if n in HELPER_NAMES}},
        }
        missing = set(HELPER_NAMES) - set(out["regions"][region]["helpers"]["names"])
        if missing:
            raise SystemExit(f"{region}: no address for {', '.join(sorted(missing))}")
    for key, label, prefix, pvm, image, motions, source in CHARACTERS:
        rows = row_names(root, source)
        table_image, table_prefix = image, prefix
        if key in SHARED:
            table_image, table_prefix, start = SHARED[key]
            rows = {i: n[len(start):] for i, n in rows.items() if n.startswith(start)}
        elif key == "SONIC":
            rows = {i: n for i, n in rows.items() if not n.startswith("super_")}
        # Tikal's table is taken from the disc: her enum counts it
        counts = {r: len(tables[key, r]) or max(map(int, rows)) + 1 for r in REGIONS}
        out["characters"][key] = {
            "label": label,
            "prefix": prefix,
            "pvm": pvm,
            "image": image,
            "motions": motions,
            "count": counts,
            "rows": rows,
            "nodes": node_names(root, key, prefix, image, out),
            "table": [table_image, table_prefix],
        }
        if key in SHARED:
            out["characters"][key]["first"] = min(map(int, rows))
        for region in REGIONS:
            table = out["regions"][region]["symbols"][image]
            shared = out["regions"][region]["symbols"][table_image]
            missing = [s for s in ("object", "texlist") if f"{prefix}_{s}" not in table]
            missing += [s for s in ("actions", "welds") if f"{table_prefix}_{s}" not in shared]
            if missing:
                print(f"{region} {key}: no symbol for {', '.join(missing)}")
        print(f"{key}: {counts} actions, {len(rows)} rows named, {len(out['characters'][key]['nodes'])} nodes")
    dest = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "sonic_adventure_studio", "disc", "sa1_tables.json")
    with open(dest, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, separators=(",", ":"), sort_keys=True)
    print("wrote", dest, os.path.getsize(dest), "bytes")


if __name__ == "__main__":
    main()
