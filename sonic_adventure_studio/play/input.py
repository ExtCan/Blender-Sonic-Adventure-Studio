# SPDX-License-Identifier: GPL-3.0-or-later
"""Keyboard and gamepad input for play mode, as the game's own pad.

Keyboard            Pad (XInput)      Dreamcast pad
  W A S D / arrows    left stick        stick
  Space               A                 A (jump)
  Shift / J           B                 B (action)
  K                   X                 X (action)
  L                   Y                 Y
  Q / E               triggers          L / R (turn the camera)
  Ctrl (held)         -                 stick pushed less than half
Play mode's own
  R                   Back              back to the last checkpoint
  Tab                 LB                record on / off
  P                   Start             pause
  Esc                 -                 leave play mode
"""

import ctypes
import math
import sys

from ..game import machine

# --------------------------------------------------------------------------
# XInput (Windows)
# --------------------------------------------------------------------------

XINPUT_A = 0x1000
XINPUT_B = 0x2000
XINPUT_X = 0x4000
XINPUT_Y = 0x8000
XINPUT_START = 0x0010
XINPUT_BACK = 0x0020
XINPUT_LB = 0x0100
XINPUT_RB = 0x0200


class _XInputGamepad(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class _XInputState(ctypes.Structure):
    _fields_ = [("dwPacketNumber", ctypes.c_uint), ("Gamepad", _XInputGamepad)]


class XInputPad:
    """Polls controller 0 through XInput. Does nothing off Windows."""

    def __init__(self):
        self.lib = None
        if sys.platform != "win32":
            return
        for name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
            try:
                self.lib = getattr(ctypes.windll, name)
                break
            except (OSError, AttributeError):
                continue
        self.state = _XInputState()
        self.connected = False

    def poll(self, deadzone=0.24):
        """(lx, ly, rx, ry, buttons, lt, rt) or None if no pad."""
        if self.lib is None:
            return None
        try:
            res = self.lib.XInputGetState(0, ctypes.byref(self.state))
        except OSError:
            return None
        if res != 0:
            self.connected = False
            return None
        self.connected = True
        g = self.state.Gamepad

        def stick(x, y):
            fx = max(-1.0, x / 32767.0)
            fy = max(-1.0, y / 32767.0)
            mag = math.hypot(fx, fy)
            if mag < deadzone:
                return 0.0, 0.0
            scale = min(1.0, (mag - deadzone) / (1.0 - deadzone)) / mag
            return fx * scale, fy * scale

        lx, ly = stick(g.sThumbLX, g.sThumbLY)
        rx, ry = stick(g.sThumbRX, g.sThumbRY)
        return lx, ly, rx, ry, g.wButtons, g.bLeftTrigger / 255.0, g.bRightTrigger / 255.0


# --------------------------------------------------------------------------
# Combined input
# --------------------------------------------------------------------------

KEYS_UP = {'W', 'UP_ARROW'}
KEYS_DOWN = {'S', 'DOWN_ARROW'}
KEYS_LEFT = {'A', 'LEFT_ARROW'}
KEYS_RIGHT = {'D', 'RIGHT_ARROW'}
KEYS_WALK = {'LEFT_CTRL', 'RIGHT_CTRL'}
KEYS_CAM_LEFT = {'Q'}
KEYS_CAM_RIGHT = {'E'}
BUTTONS = (
    ({'SPACE'}, XINPUT_A, machine.BUTTON_A),
    ({'LEFT_SHIFT', 'RIGHT_SHIFT', 'J'}, XINPUT_B, machine.BUTTON_B),
    ({'K'}, XINPUT_X, machine.BUTTON_X),
    ({'L'}, XINPUT_Y, machine.BUTTON_Y),
)
WALK = 0.45  # of the stick's reach

GAME_KEYS = KEYS_UP | KEYS_DOWN | KEYS_LEFT | KEYS_RIGHT | KEYS_WALK | KEYS_CAM_LEFT | KEYS_CAM_RIGHT \
    | {k for keys, _x, _b in BUTTONS for k in keys}


class InputState:
    """Turns Blender key events and pad polls into the pad of one step."""

    def __init__(self):
        self.held = set()
        self.tapped = set()  # pressed since the last step: a tap shorter than one still counts
        self.pad = XInputPad()
        self.last_buttons = 0

    def key_event(self, event):
        if event.type not in GAME_KEYS:
            return False
        if event.value == 'PRESS':
            self.held.add(event.type)
            self.tapped.add(event.type)
        elif event.value == 'RELEASE':
            self.held.discard(event.type)
        return True

    def sample(self, settings):
        """One step: (stick x, stick y, buttons, left and right trigger to 255, XInput buttons just pressed)."""
        h = self.held | self.tapped
        self.tapped = set()
        x = float(bool(h & KEYS_RIGHT)) - float(bool(h & KEYS_LEFT))
        y = float(bool(h & KEYS_UP)) - float(bool(h & KEYS_DOWN))
        far = max(1.0, math.hypot(x, y)) / (WALK if h & KEYS_WALK else 1.0)
        x, y = x / far, y / far
        buttons = 0
        for keys, _xinput, bit in BUTTONS:
            if h & keys:
                buttons |= bit
        left, right = 255 * bool(h & KEYS_CAM_LEFT), 255 * bool(h & KEYS_CAM_RIGHT)
        pressed = 0
        pad = self.pad.poll(settings.deadzone) if settings.use_gamepad else None
        if pad is not None:
            lx, ly, _rx, _ry, held, lt, rt = pad
            if math.hypot(lx, ly) > math.hypot(x, y):
                x, y = lx, ly
            for _keys, xinput, bit in BUTTONS:
                if held & xinput:
                    buttons |= bit
            left, right = max(left, int(lt * 255)), max(right, int(rt * 255))
            pressed = held & ~self.last_buttons
            self.last_buttons = held
        return x, y, buttons, left, right, pressed
