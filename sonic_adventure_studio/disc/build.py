# SPDX-License-Identifier: GPL-3.0-or-later
"""Ninja models and motions as Blender armatures, meshes, materials and actions.

An armature carries every model its actions use: a character's body, and
the ones the game swaps in (a spin's ball, Tails flying, Knuckles gliding).
Each action scales the root bones of those it doesn't use to 0, so the swap
plays anywhere the action does: play mode, baked keys, NLA strips.

SA's (x, y, z) is Blender's (x, -z, y). Bones keep their node's axes, with
rest poses that leave out node scales (a bone can't hold one): the actions
key those.
"""

import json
import zlib

import bpy
import numpy as np
from mathutils import Matrix

from . import ninja

SUM = "sas_sum"  # on an action from the disc: what its keys added up to when it was made

TO_BLENDER = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])
LINEAR = 1  # keyframe interpolation, as foreach_set takes it


class Variant:
    """One model tree on the armature."""

    __slots__ = ("address", "label", "nodes", "bones", "rest", "scaled", "moved", "turned")


PARTS = "sas_parts"  # on a mesh: the points of each of its nodes


def _blender_quats(q):
    """SA quaternions turned to Blender's axes."""
    return np.stack([q[..., 0], q[..., 1], -q[..., 3], q[..., 2]], axis=-1)


def _unscaled_rest(nodes):
    out = []
    for n in nodes:
        m = ninja.local_matrix(n.pos, n.ang, (1.0, 1.0, 1.0), bool(n.flags & ninja.EVAL_ZXY_ANG))
        out.append(m if n.parent is None else out[n.parent.index] @ m)
    return out


# --------------------------------------------------------------------------
# Textures and materials
# --------------------------------------------------------------------------

def make_images(pvm_name, textures):
    out = []
    for i, (name, rgba) in enumerate(textures):
        if rgba is None:
            out.append(None)
            continue
        key = "%s/%s" % (pvm_name, name or i)
        h, w = rgba.shape[:2]
        img = next((im for im in bpy.data.images
                    if im.get("sas_texture") == key and tuple(im.size) == (w, h)), None)
        if img is None:
            img = bpy.data.images.new(name or "%s %d" % (pvm_name, i), w, h, alpha=True)
            img.alpha_mode = 'STRAIGHT'
            img.pixels.foreach_set((rgba[::-1].astype(np.float32) / 255.0).ravel())
            img.update()
            img.pack()
            img["sas_texture"] = key
        out.append((img, rgba))
    return out


def _env_uv(nodes, links):
    """SA1's environment mapping: the view space normal's x and y."""
    geo = nodes.new("ShaderNodeNewGeometry")
    geo.location = (-1100, 0)
    turn = nodes.new("ShaderNodeVectorTransform")
    turn.vector_type = 'NORMAL'
    turn.convert_from, turn.convert_to = 'WORLD', 'CAMERA'
    turn.location = (-900, 0)
    half = nodes.new("ShaderNodeMapping")
    half.location = (-700, 0)
    half.inputs["Scale"].default_value = (0.5, 0.5, 0.5)
    half.inputs["Location"].default_value = (0.5, 0.5, 0.0)
    links.new(geo.outputs["Normal"], turn.inputs["Vector"])
    links.new(turn.outputs["Vector"], half.inputs["Vector"])
    return half.outputs["Vector"]


def _add_light(m, color, strength):
    """Have a material add its color to what is behind it, as glass and glows in the game do."""
    nodes, links = m.node_tree.nodes, m.node_tree.links
    out = next(n for n in nodes if n.type == 'OUTPUT_MATERIAL')
    glow, clear, both = (nodes.new("ShaderNode" + n) for n in ("Emission", "BsdfTransparent", "AddShader"))
    glow.location, clear.location, both.location = (0, -350), (0, -500), (200, -400)
    links.new(color, glow.inputs["Color"])
    links.new(strength, glow.inputs["Strength"])
    links.new(glow.outputs[0], both.inputs[0])
    links.new(clear.outputs[0], both.inputs[1])
    links.new(both.outputs[0], out.inputs["Surface"])


def make_material(name, mat, images):
    m = bpy.data.materials.new(name)
    m.use_backface_culling = not mat.flags & ninja.FLAG_DOUBLE_SIDE
    if m.node_tree is None:
        m.use_nodes = True
    nodes, links = m.node_tree.nodes, m.node_tree.links
    bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if bsdf is None:
        nodes.clear()
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        out = nodes.new("ShaderNodeOutputMaterial")
        out.location = (300, 0)
        links.new(bsdf.outputs[0], out.inputs[0])
    bsdf.inputs["Roughness"].default_value = 0.6
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.2
    use_alpha = bool(mat.flags & ninja.FLAG_USE_ALPHA)
    entry = None
    if mat.flags & ninja.FLAG_USE_TEXTURE and mat.texture < len(images):
        entry = images[mat.texture]
    if entry is not None:
        img, rgba = entry
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = img
        tex.location = (-400, 100)
        flags = mat.flags
        if flags & (ninja.FLAG_FLIP_U | ninja.FLAG_FLIP_V):
            tex.extension = 'MIRROR'
        elif flags & ninja.FLAG_CLAMP_U and flags & ninja.FLAG_CLAMP_V:
            tex.extension = 'EXTEND'
        if flags & ninja.FLAG_USE_ENV:
            links.new(_env_uv(nodes, links), tex.inputs["Vector"])
            nodes.active = bsdf  # solid view has no such mapping: it shows the average color
        else:
            nodes.active = tex  # what solid view shows with its color set to texture
        links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        if use_alpha:
            alpha = tex.outputs["Alpha"]
            if mat.diffuse[3] < 0.999:
                times = nodes.new("ShaderNodeMath")
                times.operation = 'MULTIPLY'
                times.inputs[1].default_value = mat.diffuse[3]
                times.location = (-150, -100)
                links.new(alpha, times.inputs[0])
                alpha = times.outputs[0]
            links.new(alpha, bsdf.inputs["Alpha"])
            if mat.flags >> ninja.BLEND_TO_SHIFT & 7 == ninja.BLEND_ONE:
                _add_light(m, tex.outputs["Color"], alpha)
        # solid view shows the material's own color: the texture's average
        weight = rgba[..., 3:4].astype(np.float64)
        mean = (rgba[..., :3] * weight).sum((0, 1)) / max(weight.sum(), 1.0) / 255.0
        linear = np.where(mean <= 0.04045, mean / 12.92, ((mean + 0.055) / 1.055) ** 2.4)
        m.diffuse_color = (*linear.tolist(), 1.0)
    else:
        color = (*mat.diffuse[:3], 1.0)
        bsdf.inputs["Base Color"].default_value = color
        if use_alpha:
            bsdf.inputs["Alpha"].default_value = mat.diffuse[3]
        m.diffuse_color = color
    if use_alpha and hasattr(m, "surface_render_method"):
        m.surface_render_method = 'BLENDED' if mat.flags >> ninja.BLEND_TO_SHIFT & 7 == ninja.BLEND_ONE else 'DITHERED'
    return m


# --------------------------------------------------------------------------
# Armature
# --------------------------------------------------------------------------

def _bone_name(label, name, index, used):
    base = name or "node_%02d" % index
    if label:
        base = "%s.%s" % (label, base)
    base = base[:58]
    out, n = base, 1
    while out in used:
        out = "%s.%03d" % (base, n)
        n += 1
    used.add(out)
    return out


def bone_names(variants, node_names):
    """The name of each variant's bones, by their nodes."""
    used = set()
    out = []
    for v in variants:
        named = node_names if len(node_names) == len(v.nodes) else [""] * len(v.nodes)
        out.append([_bone_name(v.label, named[n.index], n.index, used) for n in v.nodes])
    return out


def make_armature(context, name, variants, node_names, offset, scale, collection):
    """The armature of every variant's nodes, its first variant's origin
    offset up from the object's origin (SA units)."""
    arm = bpy.data.armatures.new(name)
    arm.display_type = 'STICK'
    obj = bpy.data.objects.new(name, arm)
    collection.objects.link(obj)
    view_layer = context.view_layer
    before = view_layer.objects.active
    if before is not None and before.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    view_layer.update()
    view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    lift = np.array([0.0, offset, 0.0])
    for v, names in zip(variants, bone_names(variants, node_names)):
        rest = _unscaled_rest(v.nodes)
        v.bones = []
        for n, w, bone in zip(v.nodes, rest, names):
            eb = arm.edit_bones.new(bone)
            children = [c for c in v.nodes if c.parent is n]
            reach = max((float(np.linalg.norm(c.pos)) for c in children), default=0.0)
            eb.head = (0.0, 0.0, 0.0)
            eb.tail = (0.0, max(reach, 0.4) * scale, 0.0)
            m = np.eye(4)
            m[:3, :3] = TO_BLENDER @ w[:3, :3] @ TO_BLENDER.T
            m[:3, 3] = TO_BLENDER @ (w[:3, 3] + lift) * scale
            eb.matrix = Matrix(m.tolist())
            if n.parent is not None:
                eb.parent = arm.edit_bones[v.bones[n.parent.index]]
            v.bones.append(eb.name)
    bpy.ops.object.mode_set(mode='OBJECT')
    view_layer.objects.active = before if before is not None and before.name in view_layer.objects else obj
    for v in variants:
        v.rest = [np.array(arm.bones[b].matrix_local, np.float64) for b in v.bones]
        group = arm.collections.new(v.label or "Body")
        for b in v.bones:
            group.assign(arm.bones[b])
        group.is_visible = not v.label
    for pb in obj.pose.bones:
        pb.rotation_mode = 'QUATERNION'
    return obj


def _faces_mesh(name, points, normals, models, images, materials, label_of):
    """A mesh of models' faces: models are (index of its first point, Model). materials keeps what is made."""
    faces, uvs, slots, colors = [], [], [], []
    slot_of = {}
    mesh_materials = []
    any_color = False
    for start, model in models:
        for idx, uv, col, mat_index in model.faces:
            faces.append([start + i for i in idx])
            uvs.extend((u, 1.0 - v) for u, v in uv) if uv else uvs.extend([(0.0, 0.0)] * len(idx))
            colors.extend(col if col else [(1.0, 1.0, 1.0, 1.0)] * len(idx))
            any_color = any_color or col is not None
            mat = model.materials[mat_index] if mat_index < len(model.materials) else None
            key = None
            if mat is not None:
                textured = bool(mat.flags & ninja.FLAG_USE_TEXTURE)
                key = (mat.texture if textured else -1, mat.flags, None if textured else mat.diffuse)
            slot = slot_of.get(key)
            if slot is None:
                slot = slot_of[key] = len(mesh_materials)
                bm = materials.get(key)
                if bm is None and mat is None:
                    # a meshset without a material draws in plain white
                    bm = materials[key] = bpy.data.materials.new("%s plain" % label_of)
                elif bm is None:
                    entry = images[mat.texture] if textured and mat.texture < len(images) else None
                    label = entry[0].name if entry else "color"
                    bm = materials[key] = make_material("%s %s" % (label_of, label), mat, images)
                mesh_materials.append(bm)
            slots.append(slot)

    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(p) for p in points], [], faces)
    for bm in mesh_materials:
        mesh.materials.append(bm)
    mesh.polygons.foreach_set("material_index", slots)
    mesh.polygons.foreach_set("use_smooth", [True] * len(faces))
    layer = mesh.uv_layers.new(name="UVMap")
    layer.uv.foreach_set("vector", np.asarray(uvs, np.float32).ravel())
    if any_color:
        attr = mesh.color_attributes.new("Color", 'BYTE_COLOR', 'CORNER')
        attr.data.foreach_set("color_srgb", np.asarray(colors, np.float32).ravel())
    mesh.normals_split_custom_set_from_vertices([
        tuple(v / max(float(np.linalg.norm(v)), 1e-9)) for v in (np.asarray(x) for x in normals)])
    mesh.update()

    return mesh


def make_prop_mesh(name, model, images, materials, texlist, scale):
    """One model as a mesh, turned to Blender's axes. materials is shared by the props of a session."""
    points = model.points @ TO_BLENDER.T * scale
    normals = model.normals if model.normals is not None else np.tile([0.0, 1.0, 0.0], (len(points), 1))
    own = materials.setdefault(texlist, {})
    return _faces_mesh(name, points, normals @ TO_BLENDER.T, [(0, model)], images, own, "SAS")


def make_mesh(name, variant, images, welds, materials, armature, collection):
    """The variant's nodes as one mesh, each point on its node's bone and
    the joints' shared points moved as the game's welds move them."""
    nodes = variant.nodes
    base = {}
    points, normals, weights = [], [], []
    for n in nodes:
        if n.model is None or n.flags & ninja.EVAL_HIDE:
            continue
        base[n.address & ninja.ADDRESS_MASK] = (len(points), n)
        # bones carry the axes change, the unit scale and the lift
        rest = variant.rest[n.index]
        scale = variant_scale(armature)
        p = (n.model.points @ TO_BLENDER.T * scale) @ rest[:3, :3].T + rest[:3, 3]
        nr = n.model.normals if n.model.normals is not None else np.tile([0.0, 1.0, 0.0], (len(p), 1))
        nr = (nr @ TO_BLENDER.T) @ rest[:3, :3].T
        points.extend(p)
        normals.extend(nr)
        weights.extend({n.index: 1.0} for _ in range(len(p)))
    if not points:
        return None
    for root, a, b, kind, pairs in welds:
        if root & ninja.ADDRESS_MASK != variant.address:
            continue
        ea, eb = base.get(a & ninja.ADDRESS_MASK), base.get(b & ninja.ADDRESS_MASK)
        if ea is None or eb is None:
            continue
        for x, y in pairs:
            if x >= len(ea[1].model.points) or y >= len(eb[1].model.points):
                continue
            i, j = ea[0] + x, eb[0] + y
            if kind == ninja.WELD_TO_A:
                points[j], normals[j], weights[j] = points[i], normals[i], weights[i]
            elif kind == ninja.WELD_TO_B:
                points[i], normals[i], weights[i] = points[j], normals[j], weights[j]
            else:
                mid = (np.asarray(points[i]) + points[j]) * 0.5
                nrm = np.asarray(normals[i]) + normals[j]
                both = {}
                for w in (weights[i], weights[j]):
                    for k, f in w.items():
                        both[k] = both.get(k, 0.0) + f * 0.5
                points[i] = points[j] = mid
                normals[i] = normals[j] = nrm
                weights[i] = weights[j] = both

    mesh = _faces_mesh(name, points, normals, [(start, n.model) for start, n in base.values()], images,
                       materials, armature.name)
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    obj.parent = armature
    groups = {}
    for i, w in enumerate(weights):
        for node, f in w.items():
            groups.setdefault((node, round(f, 4)), []).append(i)
    for (node, f), members in groups.items():
        bone = variant.bones[node]
        vg = obj.vertex_groups.get(bone) or obj.vertex_groups.new(name=bone)
        vg.add(members, f, 'REPLACE')
    mod = obj.modifiers.new("Armature", 'ARMATURE')
    mod.object = armature
    # which points are whose, and which of them a joint shares
    parts = {}
    for start, n in base.values():
        end = start + len(n.model.points)
        parts[n.index] = [start, end, [i - start for i in range(start, end) if weights[i] != {n.index: 1.0}],
                          n.model_address]
    obj[PARTS] = json.dumps({"tree": variant.address, "parts": parts}, separators=(",", ":"))
    return obj


def variant_scale(armature):
    return armature.get("sas_scale", 1.0)


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------

def channelbag(action, slot_name):
    """Somewhere to put an action's F-Curves, before and after slots."""
    if hasattr(action, "slots") and hasattr(action, "layers"):
        slot = action.slots.new('OBJECT', slot_name)
        layer = action.layers[0] if len(action.layers) else action.layers.new("Layer")
        strip = layer.strips[0] if len(layer.strips) else layer.strips.new(type='KEYFRAME')
        return strip.channelbag(slot, ensure=True)
    return action


def action_on(owner, kind, name):
    """A new action on an ID, and where its F-Curves go."""
    action = bpy.data.actions.new(name)
    ad = owner.animation_data_create()
    if hasattr(action, "slots") and hasattr(action, "layers"):
        slot = action.slots.new(kind, owner.name)
        bag = action.layers.new("Layer").strips.new(type='KEYFRAME').channelbag(slot, ensure=True)
        ad.action = action
        ad.action_slot = slot
        return action, bag
    ad.action = action
    return action, action


def key_curve(bag, path, index, frames, values):
    fc = bag.fcurves.new(path, index=index)
    fc.keyframe_points.add(len(frames))
    co = np.empty(len(frames) * 2, np.float32)
    co[0::2] = frames
    co[1::2] = values
    fc.keyframe_points.foreach_set("co", co)
    fc.keyframe_points.foreach_set("interpolation", np.full(len(frames), LINEAR, np.int32))
    fc.update()


def _keys(bag, path, frames, values):
    for i in range(values.shape[1]):
        column = values[:, i]
        if np.ptp(column) < 1e-6:
            key_curve(bag, path, i, frames[:1], column[:1])
        else:
            key_curve(bag, path, i, frames, column)


def curves_of(action):
    """All of an action's F-Curves, before and after slots."""
    if hasattr(action, "layers"):
        for layer in action.layers:
            for strip in layer.strips:
                for bag in strip.channelbags:
                    yield from bag.fcurves
    else:
        yield from action.fcurves


def add_up(action):
    """A number that changes with an action's keys."""
    total = 0
    for fc in curves_of(action):
        n = len(fc.keyframe_points)
        co = np.empty(n * 2, np.float32)
        fc.keyframe_points.foreach_get("co", co)
        kinds = np.empty(n, np.int32)
        fc.keyframe_points.foreach_get("interpolation", kinds)
        head = ("%s %d %d" % (fc.data_path, fc.array_index, len(fc.modifiers))).encode()
        total = zlib.crc32(co.tobytes() + kinds.tobytes(), zlib.crc32(head, total))
    return "%08x" % total


def make_action(name, motion, variant, variants, armature, offset, loop):
    """The motion as an action on the variant's bones, a key a frame.

    A loop holds its first pose once more at its end: the game blends from
    the last frame back to the first."""
    scale = variant_scale(armature)
    count = int(motion.frames)
    frames = np.arange(count, dtype=np.float64)
    action = bpy.data.actions.new(name)
    action.use_fake_user = True
    bag = channelbag(action, armature.name)
    out_frames = np.arange(count + 1, dtype=np.float64) if loop else frames
    for n in variant.nodes:
        track = motion.tracks[n.index]
        pos = ninja.sample(track, 'pos', n.pos, frames)
        if n.parent is None:
            pos = pos + np.array([0.0, offset, 0.0])
        q = _blender_quats(ninja.quats(ninja.sample(track, 'ang', n.ang, frames), bool(n.flags & ninja.EVAL_ZXY_ANG)))
        rest = variant.rest[n.index]
        if n.parent is not None:
            rest = np.linalg.inv(variant.rest[n.parent.index]) @ rest
        t = pos @ TO_BLENDER.T * scale
        loc = (t - rest[:3, 3]) @ rest[:3, :3]
        rq = np.array(Matrix(rest[:3, :3].tolist()).to_quaternion(), np.float64)
        rot = ninja.quat_mul(np.broadcast_to(rq * [1, -1, -1, -1], q.shape), q)
        # q and -q are one turn: stay on the side of the frame before
        turns = np.sum(rot[1:] * rot[:-1], axis=1) < 0
        rot[1:] *= np.where(np.cumsum(turns) % 2, -1.0, 1.0)[:, None]
        if rot[0][0] < 0:
            rot = -rot
        if loop:
            loc = np.vstack([loc, loc[:1]])
            last = rot[:1] if np.dot(rot[0], rot[-1]) >= 0 else -rot[:1]
            rot = np.vstack([rot, last])
        path = 'pose.bones["%s"].' % bpy.utils.escape_identifier(variant.bones[n.index])
        if n.index in variant.moved:
            _keys(bag, path + "location", out_frames, loc)
        if n.index in variant.turned:
            _keys(bag, path + "rotation_quaternion", out_frames, rot)
        if n.index in variant.scaled or n.parent is None and len(variants) > 1:
            s = ninja.sample(track, 'scl', n.scl, frames)[:, [0, 2, 1]]
            if loop:
                s = np.vstack([s, s[:1]])
            _keys(bag, path + "scale", out_frames, s)
    for other in variants:
        if other is not variant:
            path = 'pose.bones["%s"].scale' % bpy.utils.escape_identifier(other.bones[0])
            _keys(bag, path, out_frames[:1], np.zeros((1, 3)))
    action.use_frame_range = True
    action.frame_start = 0
    action.frame_end = max(out_frames[-1], 1)
    action.use_cyclic = bool(loop)
    action["sas_frames"] = count
    action[SUM] = add_up(action)
    return action


def moving_nodes(nodes, motions):
    """(moved, turned): the nodes a motion puts or turns anywhere but where
    the model has them. No action needs keys for the others."""
    moved, turned = {0}, {0}
    for m in motions:
        for n in nodes:
            keys = m.tracks[n.index].get('pos')
            if keys is not None and np.abs(keys[1] - np.asarray(n.pos)).max() > 1e-4:
                moved.add(n.index)
            keys = m.tracks[n.index].get('ang')
            if keys is not None and np.abs(keys[1] - np.asarray(n.ang)).max() > 0:
                turned.add(n.index)
    return moved, turned


def scaled_nodes(nodes, motions):
    """The nodes with a scale of their own, or that a motion scales."""
    out = {n.index for n in nodes if any(abs(s - 1.0) > 1e-5 for s in n.scl)}
    for m in motions:
        out.update(i for i, t in enumerate(m.tracks) if 'scl' in t)
    return out
