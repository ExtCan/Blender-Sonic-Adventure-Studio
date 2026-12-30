# SPDX-License-Identifier: GPL-3.0-or-later
"""The models and motions an event script names, from the disc.

A script names its motions by C symbol. A character's own are in SAS's
tables; an event's are in EVxxxx.PRS and the stage file loaded with it, at
the addresses the decompilation's config/ lists, so those need its folder.
"""

import json
import os
import re

import bpy

from ..core import sa1
from . import build, characters, gdi, library, ninja
from . import motions as motions_mod
from . import mouth

ACTION_TYPES = ('PLAY_ACTION', 'PLAY_MOTION')
MAX_EVENT_NODES = 512


def find_root(*candidates):
    """The decompilation's folder at or above any of the paths given."""
    for path in candidates:
        path = os.path.abspath(path) if path else ""
        while path:
            if os.path.isdir(os.path.join(path, "config")) and os.path.isdir(os.path.join(path, "events")):
                return path
            up = os.path.dirname(path)
            if up == path:
                break
            path = up
    return ""


def _config(root, region, image):
    for r in ((region, "us") if region == "eu" else (region,)):
        d = os.path.join(root, "config", r, image)
        if os.path.isfile(os.path.join(d, "symbols.txt")):
            return d
    return None


def _read_symbols(folder):
    names, comments = {}, []
    with open(os.path.join(folder, "symbols.txt"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                comments.append(line[1:].strip())
                continue
            parts = line.split()
            if len(parts) >= 2:
                names.setdefault(parts[1], int(parts[0], 16))
    return names, " ".join(comments)


def _base(folder):
    with open(os.path.join(folder, "splits.txt"), encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 3 and parts[1].startswith("0x"):
                return int(parts[1], 16)
    return None


class EventSource:
    """The memory an event runs in, and the addresses of its names."""

    def __init__(self, lib, root, event):
        self.lib = lib
        self.memory = ninja.Memory()
        lib.add_image(self.memory, "1st_read")
        self.names = {}
        for table in lib.info["symbols"].values():
            for name, addr in table.items():
                self.names.setdefault(name, addr)
        self.motion_images = {}
        for spec in library.tables()["characters"].values():
            for name in lib.info["symbols"].get(spec["motions"] or "", ()):
                self.motion_images[name] = spec["motions"]
        self.loaded = {"1st_read"}
        self.files = {}  # the stage's files the event's models are in -> address
        self.has_event = False
        folder = _config(root, lib.region, event) if root else None
        if folder is None:
            return
        names, comment = _read_symbols(folder)
        for stage in dict.fromkeys(re.findall(r"\b([A-Z0-9_]+)\.(?:PRS|BIN)\b", comment)):
            image = stage.lower()
            other = _config(root, lib.region, image)
            if image in (event, "1st_read") or other is None or not lib.has_game_file(stage + ".PRS"):
                continue
            base = _base(other)
            if base is not None:
                self.memory.add(image, base, lib.game_file(stage + ".PRS"))
                self.files[stage + ".PRS"] = base
        base = _base(folder)
        if base is not None and lib.has_game_file(event.upper() + ".PRS"):
            self.memory.add(event, base, lib.game_file(event.upper() + ".PRS"))
            self.has_event = True
        self.names.update(names)
        boot = _config(root, lib.region, "1st_read")
        if boot is not None:
            for name, addr in _read_symbols(boot)[0].items():
                self.names.setdefault(name, addr)

    def address(self, symbol):
        symbol = symbol.strip().lstrip("&").strip()
        m = re.fullmatch(r"(\w+)(?:\[(\d+)\])?", symbol)
        if not m or m.group(1) not in self.names:
            return None
        image = self.motion_images.get(m.group(1))
        if image and image not in self.loaded:
            self.lib.add_image(self.memory, image)
            self.loaded.add(image)
        return self.names[m.group(1)], int(m.group(2) or 0)

    def text(self, names, symbol, language):
        """The bytes of a text a script names, plain or as messages[text_language][n], or None."""
        from ..cutscene import c_lines
        m = re.fullmatch(r"(\w+)((?:\[\w+\])*)", c_lines.plain(symbol.strip()))
        at = names["at"].get(m.group(1)) if m else None
        if not at:
            return None
        try:
            for index in re.findall(r"\[(\w+)\]", m.group(2)):
                n = language if index in ("text_language", "voice_language") else names["is"].get(index)
                at = self.memory.u32(at + 4 * (int(index) if n is None else n))
            return self.memory.string(at, 1024).encode("latin-1") if at else None
        except (ninja.NinjaError, ValueError):
            return None

    def motion(self, command):
        """(object address, nodes, Motion) of a play command, or None."""
        found = self.address(command.symbol)
        if found is None:
            return None
        address, index = found
        try:
            if command.type == 'PLAY_ACTION':
                obj, motion = ninja.read_action(self.memory, address + index * 8)
            else:
                model = self.address(command.symbol2)
                if model is None:
                    return None
                obj, motion = model[0] + model[1] * 52, address + index * 12
            nodes = ninja.read_tree(self.memory, obj)
            if len(nodes) > MAX_EVENT_NODES:
                return None
            return obj & ninja.ADDRESS_MASK, nodes, ninja.read_motion(self.memory, motion, nodes)
        except ninja.NinjaError:
            return None


def _textures(source, cs, actor, symbol):
    """(PVM name, textures) for a texlist symbol: a character's own, or the
    cutscene's texture that fills it, or one whose names match."""
    lib = source.lib
    for spec in library.tables()["characters"].values():
        if symbol == spec["prefix"] + "_texlist":
            return spec["pvm"], lib.pvm(spec["pvm"])
    wanted = None
    found = source.address(symbol) if symbol else None
    if found is not None:
        try:
            wanted = [n.lower() for n in ninja.read_texlist(source.memory, found[0])]
        except ninja.NinjaError:
            wanted = None
    for t in cs.textures:
        try:
            pvm = lib.pvm(t.name.upper())
        except (gdi.DiscError, ValueError, KeyError):
            continue
        if t.texlist.lstrip("&") == symbol or wanted and [n.lower() for n, _ in pvm] == wanted:
            return t.name.upper(), pvm
    return "", []


def load_actor(context, cs, source, actor):
    """Build an actor's models and the motions its commands play. Returns
    (armature or None, motions made, motions not found)."""
    lib = source.lib
    scene = context.scene
    scale = scene.sas.unit_scale
    player = actor.kind in sa1.PLAYER_KINDS
    commands = [c for c in cs.commands if c.actor == actor.name and c.type in ACTION_TYPES and c.symbol]
    trees = {}      # object address -> [nodes, texlist symbol, motions]
    plays = []      # (command, object address, Motion, loop)
    missing = []
    named = {}      # symbol -> address
    for c in commands:
        found = source.motion(c)
        if found is None:
            missing.append(c.symbol)
            continue
        for symbol, size in ((c.symbol, 8 if c.type == 'PLAY_ACTION' else 12), (c.symbol2, 52), (c.texlist or actor.texlist, 8)):
            at = source.address(symbol) if symbol else None
            if at is not None:
                named[symbol.strip().lstrip("&").strip()] = at[0] + at[1] * size
        obj, nodes, motion = found
        entry = trees.setdefault(obj, [nodes, c.texlist.lstrip("&") or actor.texlist.lstrip("&"), []])
        entry[2].append(motion)
        plays.append((c, obj, motion))
    char = None
    if player:
        char = lib.character(actor.character)
    if char is None and not trees:
        return None, 0, missing

    name = "%s %s" % (cs.event_name(), actor.name)
    coll = characters.collection_for(scene, "SAS %s Models" % cs.event_name().upper())
    offset = characters.draw_height(actor.character) if player else 0.0
    stand = None
    variants, images_of = [], {}
    welds, node_names = [], []
    if char is not None:
        stand = next((a for a in char.actions if "stand" in a.rows), None)
        welds, node_names = char.welds, char.node_names
        own = trees.pop(char.root, None)
        motions = (own[2] if own else []) + ([stand.motion] if stand else [])
        variants.append(_variant(char.root, "", char.trees[char.root], motions))
        images_of[char.root] = build.make_images(*char.textures)
    for i, (address, (nodes, texlist, motions)) in enumerate(trees.items()):
        first = not variants
        variants.append(_variant(address, "" if first else "model%d" % (i + 1), nodes, motions))
        pvm, textures = _textures(source, cs, actor, texlist)
        if not textures and char is not None:
            pvm, textures = char.textures
        images_of[address] = build.make_images(pvm, textures) if textures else []

    arm = build.make_armature(context, name, variants, node_names, offset, scale, coll)
    arm["sas_scale"] = scale
    symbols = motions_mod.object_symbols(lib)
    symbols.update({a & ninja.ADDRESS_MASK: n for n, a in source.names.items() if n.endswith("_object")})
    motions_mod.remember(arm, variants, offset, symbols)
    if char is not None:
        arm["sas_actor_character"] = actor.character
    bodies = []
    for v in variants:
        obj = build.make_mesh("%s %s" % (name, v.label or "body"), v, images_of[v.address], welds, {}, arm, coll)
        if obj is not None:
            obj["sas_disc_actor"] = True
            obj.sas.collidable = False
        bodies.append(obj)
    if char is not None:
        for head in mouth.add(char.heads, variants, bodies, images_of[char.root], {}, arm, coll, name,
                              lib.mouth_scripts()):
            head["sas_disc_actor"] = True
    arm["sas_disc_actor"] = True
    # where the event's file has what the script names, for the game's own run in Blender
    arm["sas_event"] = cs.event_name()
    arm["sas_files"] = {file: address & ninja.ADDRESS_MASK for file, address in source.files.items()}
    arm["sas_addresses"] = {n: a & ninja.ADDRESS_MASK for n, a in named.items()}

    by_address = {v.address: v for v in variants}
    made = {}
    for c, obj, motion in plays:
        key = (motion.address, obj, bool(c.flags_repeat))
        act = made.get(key)
        if act is None:
            symbol = c.symbol.lstrip("&")
            label = symbol[:-7] if symbol.endswith("_action") else symbol
            act = build.make_action("%s %s" % (name, label) if player else label, motion,
                                    by_address[obj], variants, arm, offset, bool(c.flags_repeat))
            act["sas_symbol"] = symbol
            made[key] = act
        c.action = act
    if stand is not None:
        base = build.make_action("%s stand" % name, stand.motion, by_address[char.root], variants, arm, offset, True)
        base["sas_symbol"] = stand.symbol
        base["sas_rate"] = stand.speed
    else:
        base = made[(plays[0][2].address, plays[0][1], bool(plays[0][0].flags_repeat))]
    # what it shows while no motion plays (preview.build_motion_strips)
    arm["sas_base_action"] = base
    arm["sas_base_plays"] = stand is not None
    characters.pose_from(arm, base)
    from ..cutscene.motions import fill
    fill(arm, list(made.values()) + ([base] if stand is not None else []))
    return arm, len(made), missing


def _variant(address, label, nodes, motions):
    v = build.Variant()
    v.address, v.label, v.nodes = address, label, nodes
    v.scaled = build.scaled_nodes(nodes, motions)
    v.moved, v.turned = build.moving_nodes(nodes, motions)
    return v


def _remove(obj):
    data = obj.data
    bpy.data.objects.remove(obj)
    if data is not None and data.users == 0:
        (bpy.data.armatures if isinstance(data, bpy.types.Armature) else bpy.data.meshes).remove(data)


def replace_stand_in(actor, arm):
    """Put the armature where the actor's object is. What SAS made for the
    actor before goes; an object of the user's stays in the scene."""
    old = actor.object
    if old is not None:
        arm.location = old.location
        arm.rotation_mode = old.rotation_mode
        arm.rotation_euler = old.rotation_euler
        if old.get("sas_disc_actor"):
            for child in list(old.children):
                if child.type == 'MESH' and child.get("sas_disc_actor"):
                    _remove(child)
        if old.get("sas_disc_actor") or old.get("sas_stand_in"):
            old.user_remap(arm)  # commands may aim at the actor's object
            _remove(old)
    actor.object = arm


def look_up_names(cs, lib, root, source=None):
    """Note on the cutscene what the names in its C stand for, and fill in the texts they name."""
    from . import c_names
    if not root:
        return
    event = cs.event_name()
    source = source or EventSource(lib, root, event)
    script = cs.source_path if cs.source_path.lower().endswith(".c") else ""
    names = c_names.look_up(source, root, lib.region, event, c_names.words_of(cs), script)
    # what the game has to load for them
    names["event"] = event if source.has_event else ""
    names["files"] = {file: address & ninja.ADDRESS_MASK for file, address in source.files.items()}
    cs.disc_names = json.dumps(names, sort_keys=True)
    for c in cs.commands:
        if not c.text_symbol:
            continue
        if c.type == 'MESSAGE':
            c.fill_texts([source.text(names, c.text_symbol, i) for i in range(len(sa1.TEXT_LANGUAGES))])
        elif c.type == 'TALK_START':
            mouth = source.text(names, c.text_symbol, 1)
            if mouth is not None:
                c.fill_mouth(mouth.decode("latin-1"))


def load_event(context, cs, lib, root=""):
    """Models and motions for all of a cutscene's actors."""
    source = EventSource(lib, root, cs.event_name())
    look_up_names(cs, lib, root, source)
    report = {"actors": 0, "motions": 0, "missing": [], "event": source.has_event}
    for t in cs.textures:
        at = source.address(t.texlist) if t.texlist else None
        t.address = at[0] & ninja.ADDRESS_MASK if at is not None else 0
    for actor in cs.actors:
        at = source.address(actor.create_symbol) if actor.create_symbol else None
        actor.create_address = at[0] & ninja.ADDRESS_MASK if at is not None else 0
    for actor in cs.actors:
        arm, motions, missing = load_actor(context, cs, source, actor)
        report["missing"].extend(m for m in missing if m not in report["missing"])
        if arm is None:
            continue
        replace_stand_in(actor, arm)
        report["actors"] += 1
        report["motions"] += motions
    return report
