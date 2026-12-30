# SPDX-License-Identifier: GPL-3.0-or-later
"""Puts the disc's characters in the scene."""

import bpy

from ..core import compat, sa1
from . import build, motions, mouth, ninja

COLLECTION = "SA1 Characters"

# the game's PLAYER_ANIM_ modes (src/player/player.h)
ANIM_LOOP, ANIM_LOOP_SPEED, ANIM_LOOP_PACE = 3, 9, 10
LOOPS = (ANIM_LOOP, ANIM_LOOP_SPEED, ANIM_LOOP_PACE)

VARIANT_LABELS = {1: "ball"}


def find(key, scene=None):
    """The armature of a character loaded before, preferring this scene's."""
    best = None
    for obj in bpy.data.objects:
        if obj.type == 'ARMATURE' and obj.get("sas_character") == key and obj.children:
            if scene is not None and obj.name in scene.objects:
                return obj
            best = best or obj
    return best if scene is None else None


def collection_for(scene, name=COLLECTION):
    coll = next((c for c in scene.collection.children_recursive if c.name.split(".")[0] == name), None)
    if coll is None:
        coll = bpy.data.collections.new(name)
        scene.collection.children.link(coll)
    return coll


def draw_height(key):
    """How far above its feet the game draws a character's model."""
    consts = sa1.character_constants(key)
    return consts["height"] * 0.5 if key == 'EGGMAN' else consts["center_y"]


def label_variants(char):
    """The body first, then the models its actions swap in."""
    out = []
    used = set()
    for address, nodes in char.trees.items():
        v = build.Variant()
        v.address, v.nodes = address, nodes
        own = [a for a in char.actions if a.object == address]
        if address == char.root:
            v.label = ""
        else:
            label = VARIANT_LABELS.get(len(nodes)) or (own[0].rows[0] if own else "model")
            while label in used:
                label += "_b"
            used.add(label)
            v.label = label
        v.scaled = build.scaled_nodes(nodes, [a.motion for a in own])
        v.moved, v.turned = build.moving_nodes(nodes, [a.motion for a in own])
        out.append(v)
    out.sort(key=lambda v: v.address != char.root)
    return out


def load(context, library, key, scale=1.0):
    """Build a character from the disc at the scene's origin, its feet on
    the origin as play mode and players in events need."""
    char = library.character(key)
    scene = context.scene
    coll = collection_for(scene)
    offset = draw_height(key)
    images = build.make_images(*char.textures)
    variants = label_variants(char)
    arm = build.make_armature(context, char.label, variants, char.node_names, offset, scale, coll)
    arm["sas_character"] = key
    arm["sas_scale"] = scale
    arm["sas_forward"] = '-X'
    motions.remember(arm, variants, offset, motions.object_symbols(library))
    materials, bodies = {}, []
    for v in variants:
        obj = build.make_mesh("%s %s" % (char.label, v.label or "body"), v, images, char.welds, materials, arm, coll)
        if obj is not None and getattr(obj, "sas", None):
            obj.sas.collidable = False
        bodies.append(obj)
    mouth.add(char.heads, variants, bodies, images, materials, arm, coll, char.label, library.mouth_scripts())
    by_address = {v.address: v for v in variants}
    stand, made = None, []
    for a in char.actions:
        act = build.make_action(a.name, a.motion, by_address[a.object], variants, arm, offset, a.mode in LOOPS)
        act["sas_symbol"] = a.symbol
        act["sas_model"] = "%08x" % a.object
        act["sas_character"] = key
        act["sas_rows"] = " ".join(a.rows)
        act["sas_mode"] = a.mode
        act["sas_rate"] = a.speed
        act["sas_file"] = library.file_of(key, a.motion.address)
        made.append(act)
        if "stand" in a.rows:
            stand = act
    if stand is not None:
        assign_action(arm, stand)
        arm["sas_base_action"] = stand
        arm["sas_base_plays"] = True
    from ..cutscene.motions import fill
    fill(arm, made)
    return arm, char


def assign_action(obj, action, pose=True):
    ad = obj.animation_data or obj.animation_data_create()
    ad.action = action
    if hasattr(ad, "action_slot") and len(action.slots):
        ad.action_slot = action.slots[0]
    if pose:
        pose_from(obj, action)


def pose_from(obj, action):
    compat.apply_action_pose(obj, action, compat.action_frame_range(action)[0])
