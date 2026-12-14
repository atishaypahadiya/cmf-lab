"""Which device the Mac's sound goes to, and muting one that is not in use. AppleScript reaches only the current one."""

import ctypes
import struct
from typing import NamedTuple

from autofix import Failed

audio = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
core.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
core.CFRelease.argtypes = [ctypes.c_void_p]

SYSTEM, UTF8 = 1, 0x08000100


class Device(NamedTuple):
    id: int
    uid: str
    name: str


class Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def code(name):
    return int.from_bytes(name.encode(), "big")


def address(selector, scope="glob"):
    return ctypes.byref(Address(code(selector), code(scope), 0))


def read(device, selector, scope="glob"):
    """The raw property, or None if this device does not have it."""
    where, size = address(selector, scope), ctypes.c_uint32()
    if audio.AudioObjectGetPropertyDataSize(device, where, 0, None, ctypes.byref(size)):
        return None
    data = ctypes.create_string_buffer(size.value)
    if audio.AudioObjectGetPropertyData(device, where, 0, None, ctypes.byref(size), data):
        return None
    return data.raw[:size.value]


def number(*where):
    data = read(*where)
    return struct.unpack("<I", data)[0] if data else None


def text(*where):
    data = read(*where)
    if not data:
        return ""
    string, found = struct.unpack("<Q", data)[0], ctypes.create_string_buffer(512)
    core.CFStringGetCString(string, found, len(found), UTF8)
    core.CFRelease(string)
    return found.value.decode()


def write(device, selector, scope, value):
    error = audio.AudioObjectSetPropertyData(device, address(selector, scope), 0, None, 4,
                                             ctypes.byref(ctypes.c_uint32(value)))
    if error:
        raise Failed(f"macOS refused to change the sound (error {error})", command=["CoreAudio", selector, value])


def described(device):
    return Device(device, text(device, "uid "), text(device, "lnam"))


def outputs():
    every = [device for device, in struct.iter_unpack("<I", read(SYSTEM, "dev#") or b"")]
    return [described(device) for device in every if read(device, "stm#", "outp")]


def output():
    return described(number(SYSTEM, "dOut"))


def speakers():
    """The Mac's own, if it has any that can be muted."""
    return next((device for device in outputs()
                 if number(device.id, "tran") == code("bltn") and muted(device) is not None), None)


def find(uid):
    return next((device for device in outputs() if device.uid == uid), None)


def muted(device):
    state = number(device.id, "mute", "outp")
    return None if state is None else bool(state)


def use(device):
    write(SYSTEM, "dOut", "glob", device.id)


def mute(device, on):
    write(device.id, "mute", "outp", int(on))
