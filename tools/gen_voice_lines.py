# SPDX-License-Identifier: GPL-3.0-or-later
"""Notes where the text and the mouth letters of each voice are in the disc's events, for SAS's voice search.

    blender -b --factory-startup --python tools/gen_voice_lines.py -- <decompilation> <disc.gdi>

Writes sonic_adventure_studio/disc/voice_lines.json. It holds addresses only: SAS reads the words from the user's disc.
"""

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
CALL = re.compile(r"\b(event_voice_play|stream_request_voice|event_message_show|event_talk_start)\s*\(\s*([^;]*?)\)\s*;", re.S)
LANGUAGES = 5


def main():
    from sonic_adventure_studio.cutscene import c_lines
    from sonic_adventure_studio.disc import c_names, events, library
    root, disc = sys.argv[sys.argv.index("--") + 1:][:2]
    lib = library.open_library(disc)
    out, seen = {}, set()
    silent = {}  # voices without a text of their own
    for event in sorted(os.listdir(os.path.join(root, "events"))):
        path = os.path.join(root, "events", event, "script.c")
        if not os.path.isfile(path):
            continue
        source = events.EventSource(lib, root, event)
        if not source.has_event:
            continue
        with open(path, encoding="utf-8") as f:
            code = c_names.preprocess(c_names.strip_comments(f.read()), lib.region)
        calls = [(name, args.strip()) for name, args in CALL.findall(code)]
        words = {w for _n, args in calls for w in c_names.WORD.findall(args)}
        names = c_names.look_up(source, root, lib.region, event, words, path)

        def address(symbol, language):
            m = re.fullmatch(r"(\w+)((?:\[\w+\])*)", c_lines.plain(symbol.strip()))
            at = names["at"].get(m.group(1)) if m else None
            for index in re.findall(r"\[(\w+)\]", m.group(2)) if at else ():
                n = language if index == "text_language" else 1 if index == "voice_language" else names["is"].get(index)
                at = source.memory.u32(at + 4 * (int(index) if n is None else n))
            return at & 0x1FFFFFFF if at and source.memory.string(at, 1024) else 0

        rows = {}
        for i, (name, args) in enumerate(calls):
            if name not in ("event_voice_play", "stream_request_voice"):
                continue
            try:
                number = c_lines.constant(args, lambda n: names["is"].get(n))
            except c_lines.Unread:
                continue
            if number is None or number in seen:
                continue
            text = mouth = None
            for other, what in calls[i + 1:i + 6]:
                if other in ("event_voice_play", "stream_request_voice"):
                    break
                if other == "event_message_show" and text is None:
                    text = what
            near = [calls[k] for k in (i + 1, i - 1, i + 2) if 0 <= k < len(calls)]
            if i + 1 < len(calls) and calls[i + 1][0] in ("event_voice_play", "stream_request_voice"):
                near = [calls[i - 1]] if i else []
            for other, what in near:
                if other == "event_talk_start" and mouth is None:
                    mouth = what.rsplit(",", 1)[-1]
            at = [address(text, n) if text else 0 for n in range(LANGUAGES)]
            if not any(at):
                silent.setdefault(number, (event, address(mouth, 1) if mouth else 0))
                continue
            seen.add(number)
            rows[number] = (at[:1] if len(set(at)) == 1 else at) + [address(mouth, 1) if mouth else 0]
        if rows:
            out[event] = rows
    for number, (event, mouth) in silent.items():
        if number not in seen:
            out.setdefault(event, {})[number] = [0, mouth]
    dest = os.path.join(ROOT, "sonic_adventure_studio", "disc", "voice_lines.json")
    held = {}
    if os.path.isfile(dest):
        with open(dest, encoding="utf-8") as f:
            held = json.load(f)
    held[lib.region] = out
    with open(dest, "w", encoding="utf-8", newline="\n") as f:
        json.dump(held, f, separators=(",", ":"), sort_keys=True)
    print("LINES", lib.region, sum(map(len, out.values())), "voices in", len(out), "events,",
          sum(1 for r in out.values() for v in r.values() if any(v[:-1])), "with a text,",
          sum(1 for r in out.values() for v in r.values() if v[-1]), "with a mouth,", os.path.getsize(dest), "bytes")


main()
