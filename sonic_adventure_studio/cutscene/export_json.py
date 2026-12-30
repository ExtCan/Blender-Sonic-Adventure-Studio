# SPDX-License-Identifier: GPL-3.0-or-later
"""Save and load cutscenes as JSON.

The file holds the cutscene as SAS edits it (actors, commands, settings),
with objects, actions, sounds and texts named rather than embedded, plus the
compiled step-by-step ops when the caller passes them, for other tools.
"""

import json

import bpy

from .props import update_old

FORMAT = "sas-cutscene"
VERSION = 1

_ID_TYPES = {
    'Object': "objects",
    'Action': "actions",
    'Sound': "sounds",
    'Text': "texts",
}


def _id_collection(prop):
    ft = getattr(prop, "fixed_type", None)
    name = ft.identifier if ft is not None else ""
    return _ID_TYPES.get(name)


def group_to_dict(group):
    out = {}
    for prop in group.bl_rna.properties:
        key = prop.identifier
        if key == "rna_type" or prop.is_skip_save:  # the latter only show what another one holds
            continue
        value = getattr(group, key)
        if prop.type == 'POINTER':
            if _id_collection(prop):
                out[key] = value.name if value is not None else None
            elif value is not None:
                out[key] = group_to_dict(value)
        elif prop.type == 'COLLECTION':
            out[key] = [group_to_dict(item) for item in value]
        elif prop.type in ('FLOAT', 'INT', 'BOOLEAN') and getattr(prop, "is_array", False):
            out[key] = list(value)
        elif prop.type == 'ENUM' and prop.is_enum_flag:
            out[key] = sorted(value)
        else:
            out[key] = value
    return out


def dict_to_group(group, data, missing):
    for prop in group.bl_rna.properties:
        key = prop.identifier
        if key not in data or prop.is_readonly and prop.type != 'COLLECTION' and prop.type != 'POINTER':
            continue
        value = data[key]
        try:
            if prop.type == 'POINTER':
                coll = _id_collection(prop)
                if coll:
                    ident = getattr(bpy.data, coll).get(value) if value else None
                    if value and ident is None:
                        missing.add("%s %s" % (coll[:-1], value))
                    setattr(group, key, ident)
                elif isinstance(value, dict):
                    dict_to_group(getattr(group, key), value, missing)
            elif prop.type == 'COLLECTION':
                coll = getattr(group, key)
                coll.clear()
                for item in value or ():
                    dict_to_group(coll.add(), item, missing)
            elif prop.type == 'ENUM' and prop.is_enum_flag:
                setattr(group, key, set(value))
            else:
                setattr(group, key, value)
        except (TypeError, ValueError, AttributeError):
            missing.add("value %s" % key)


def save(path, cs, compiled=None):
    data = {
        "format": FORMAT,
        "version": VERSION,
        "game": "SA1",
        "cutscene": group_to_dict(cs),
    }
    if compiled is not None:
        data["compiled"] = {
            "event": compiled.event,
            "length": compiled.length,
            "ops": [op.to_dict() for op in compiled.sorted_ops()],
            "paths": {k: [[a, b, c, list(p)] for a, b, c, p in v] for k, v in compiled.paths.items()},
            "messages": [list(m) for m in compiled.messages],
            "warnings": list(compiled.warnings),
        }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)


def load(path, scene):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("format") != FORMAT:
        raise ValueError("not an SAS cutscene file")
    if data.get("game", "SA1") != "SA1":
        raise ValueError("this cutscene is for %s; SAS reads SA1 cutscenes" % data.get("game"))
    cs = scene.sas.cutscenes.add()
    missing = set()
    dict_to_group(cs, data["cutscene"], missing)
    update_old([scene])
    return cs, sorted(missing)
