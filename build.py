# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the Sonic Adventure Studio extension zip into dist/.

    python build.py                 plain zip, works with any Python 3
    python build.py --blender PATH  use `blender --command extension build`
                                    (also validates the manifest)
"""

import argparse
import os
import subprocess
import sys
import tomllib
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "sonic_adventure_studio")
DIST = os.path.join(HERE, "dist")


def manifest():
    with open(os.path.join(SRC, "blender_manifest.toml"), "rb") as f:
        return tomllib.load(f)


def build_zip():
    m = manifest()
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, "%s-%s.zip" % (m["id"], m["version"]))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(SRC):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in sorted(files):
                if name.endswith((".pyc", ".pyo")):
                    continue
                path = os.path.join(root, name)
                z.write(path, os.path.relpath(path, SRC).replace(os.sep, "/"))
    return out


def build_blender(blender):
    os.makedirs(DIST, exist_ok=True)
    # factory settings: the user's own startup add-ons are not needed to build
    subprocess.run([blender, "--factory-startup", "--command", "extension", "build",
                    "--source-dir", SRC, "--output-dir", DIST], check=True)
    subprocess.run([blender, "--factory-startup", "--command", "extension", "validate", SRC], check=True)
    m = manifest()
    return os.path.join(DIST, "%s-%s.zip" % (m["id"], m["version"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--blender", help="path to blender, to build with Blender's own tool")
    args = ap.parse_args()
    out = build_blender(args.blender) if args.blender else build_zip()
    print(out)


if __name__ == "__main__":
    sys.exit(main())
