# SPDX-License-Identifier: GPL-3.0-or-later
"""Game assets from the user's own Sonic Adventure disc image (.gdi).

Everything here reads the disc and never writes to it: gdi opens the
tracks read-only, prs, pvr and ninja turn the game's files into data, and
characters builds Blender objects from that data.
"""
