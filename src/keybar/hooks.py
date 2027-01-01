"""Minimal input-hook constants/helpers for keybar (decoupled from removed axis recorder)."""

import ctypes
import inspect

ORIGINAL_ATTR = '_appruntime_keybar_original'

INPUT_METHODS = {
    'send_key': ('key', None),
    'send_key_down': ('kd', None),
    'send_key_up': ('ku', None),
    'click': ('click', None),
    'middle_click': ('click', 'middle'),
    'right_click': ('click', 'right'),
    'mouse_down': ('md', None),
    'mouse_up': ('mu', None),
}

MOUSE_FLAGS = {
    0x0002: ('md', 'left'), 0x0004: ('mu', 'left'),
    0x0008: ('md', 'right'), 0x0010: ('mu', 'right'),
    0x0020: ('md', 'middle'), 0x0040: ('mu', 'middle'),
}
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
VK_NAMES = {
    0x20: 'space', 0x10: 'shift', 0xA0: 'lshift', 0xA1: 'rshift',
    0x11: 'ctrl', 0x12: 'alt', 0x1B: 'esc', 0x09: 'tab', 0x0D: 'enter',
}


def _param_pos(function, name):
    try:
        params = list(inspect.signature(function).parameters.values())[1:]
    except (TypeError, ValueError):
        return None, None
    for i, param in enumerate(params):
        if param.name == name:
            default = None if param.default is inspect.Parameter.empty else param.default
            return i, default
    return None, None


def _arg(args, kwargs, name, pos, default):
    if name in kwargs:
        return kwargs[name]
    if pos is not None and pos < len(args):
        return args[pos]
    return default


def _executor_paused(task):
    executor = getattr(task, 'executor', None)
    if getattr(executor, 'paused', False) is True and not getattr(executor, 'debug_mode', False):
        return True
    return getattr(task, 'paused', False) is True


def _as_int(value):
    return int(value.value) if hasattr(value, 'value') else int(value)


def _input_bytes(args):
    if len(args) < 3:
        return None
    try:
        count, pointer, size = _as_int(args[0]), args[1], _as_int(args[2])
    except (TypeError, ValueError):
        return None
    if not 0 < count <= 64 or size <= 0:
        return None
    obj = getattr(pointer, '_obj', None)
    if obj is not None:
        address = ctypes.addressof(obj)
    elif isinstance(pointer, ctypes._Pointer):
        address = ctypes.cast(pointer, ctypes.c_void_p).value
    elif isinstance(pointer, (ctypes.Structure, ctypes.Array)):
        address = ctypes.addressof(pointer)
    else:
        return None
    if not address:
        return None
    return ctypes.string_at(address, count * size), size


def decode_send_input(raw, size):
    union_offset = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 4
    events = []
    for start in range(0, len(raw) - size + 1, size):
        chunk = raw[start:start + size]
        kind = int.from_bytes(chunk[0:4], 'little')
        body = chunk[union_offset:]
        if kind == 0 and len(body) >= 16:
            flags = int.from_bytes(body[12:16], 'little')
            for bit, event in MOUSE_FLAGS.items():
                if flags & bit:
                    events.append(event)
            if flags & 0x0800:
                events.append(('wheel', 'wheel'))
        elif kind == 1 and len(body) >= 8:
            vk = int.from_bytes(body[0:2], 'little')
            scan = int.from_bytes(body[2:4], 'little')
            flags = int.from_bytes(body[4:8], 'little')
            action = 'ku' if flags & KEYEVENTF_KEYUP else 'kd'
            if vk == 0 and flags & KEYEVENTF_SCANCODE:
                mapped = 0
                try:
                    mapped = ctypes.windll.user32.MapVirtualKeyW(scan, 1)
                except Exception:
                    mapped = 0
                if 0x30 <= mapped <= 0x39 or 0x41 <= mapped <= 0x5A:
                    key = chr(mapped).lower()
                else:
                    key = VK_NAMES.get(mapped, f'sc{scan:02x}')
            elif 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
                key = chr(vk).lower()
            else:
                key = VK_NAMES.get(vk, f'vk{vk:02x}')
            events.append((action, key))
    return events
