"""Low-latency touch and video over one connection, using the helper that ships with scrcpy."""

import contextlib
import io
import random
import shutil
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

from PIL import Image

from phone import Phone, PhoneError

# The app drops touches that arrive faster than it can redraw.
TAP_HOLD, TAP_GAP = 0.004, 0.004

DOWN, UP = 0, 1
KEY_EVENT, TOUCH_EVENT = 0, 2
SESSION_FLAG = 1 << 31
REMOTE_SERVER = "/data/local/tmp/cmf-lab-scrcpy-server.jar"

END_OF_OUTPUT = "--cmf-lab-done--"

# The decoder only releases a frame when the next one begins, and a still screen
# sends no next one. This empty H.264 marker ends the frame immediately.
END_OF_FRAME = b"\0\0\0\1\x09\xf0"


def touch_message(action, x, y, size):
    pressure = 0xFFFF if action == DOWN else 0
    return struct.pack(">BBQiiHHHII", TOUCH_EVENT, action, 1, x, y, *size, pressure, 0, 0)


def key_message(action, code):
    return struct.pack(">BBiii", KEY_EVENT, action, code, 0, 0)


def packets(stream):
    """Video sizes as (width, height) and H.264 packets as bytes."""
    while len(header := stream.read(12)) == 12:
        flags, width, height = struct.unpack(">III", header)
        if flags & SESSION_FLAG:
            yield width, height
        else:
            yield stream.read(height)


def _server_file():
    scrcpy = shutil.which("scrcpy")
    if not scrcpy or not shutil.which("ffmpeg"):
        raise PhoneError("Live mode needs scrcpy and ffmpeg: `brew install scrcpy ffmpeg`.")
    version = subprocess.run([scrcpy, "--version"], capture_output=True, text=True).stdout.split()[1]
    return Path(scrcpy).resolve().parent.parent / "share/scrcpy/scrcpy-server", version


class LiveLink:
    """Use as a context manager. It sends no touches by itself, so callers must check where they land."""

    def __init__(self, serial, watch=True):
        self.serial = serial
        self.watch = watch
        self.size = None
        self._image = None
        self._count = 0
        self._changed = threading.Condition()
        self._processes = []
        self._sockets = []
        self._port = None
        self._shell = None
        self._shell_lock = threading.Lock()
        self._windows = (0.0, "")
        self._windows_changed = threading.Condition()
        self.hold, self.gap = TAP_HOLD, TAP_GAP

    def _adb(self, *args):
        result = subprocess.run(["adb", "-s", self.serial, *args], capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise PhoneError(f"adb failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def __enter__(self):
        try:
            self._start()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        for sock in self._sockets:
            sock.close()
        for process in self._processes:
            process.kill()
            process.wait()
            if process.stdin:
                with contextlib.suppress(OSError):
                    process.stdin.close()
        if self._port:
            subprocess.run(["adb", "-s", self.serial, "forward", "--remove", f"tcp:{self._port}"], capture_output=True)
        subprocess.run(["adb", "-s", self.serial, "shell", f"rm -f {REMOTE_SERVER}"], capture_output=True)

    def _start(self):
        server, version = _server_file()
        self._adb("push", str(server), REMOTE_SERVER)
        scid = f"{random.getrandbits(31):08x}"
        self._port = self._adb("forward", "tcp:0", f"localabstract:scrcpy_{scid}")
        # Clipboard sync is off so nothing copied on the phone reaches this Mac.
        options = ("tunnel_forward=true audio=false cleanup=false clipboard_autosync=false power_on=false "
                   "send_device_meta=false video_bit_rate=24000000 max_fps=60 log_level=warn")
        self._processes.append(subprocess.Popen(
            ["adb", "-s", self.serial, "shell", f"CLASSPATH={REMOTE_SERVER} app_process / "
             f"com.genymobile.scrcpy.Server {version} scid={scid} {options}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

        self._shell = subprocess.Popen(["adb", "-s", self.serial, "shell"], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._processes.append(self._shell)

        video = self._connect_first()
        self._control = self._connect()
        self._control.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        stream = video.makefile("rb")
        stream.read(4)  # codec id
        threading.Thread(target=self._decode, args=(stream,), daemon=True).start()
        if self.watch:
            threading.Thread(target=self._watch_windows, daemon=True).start()
        self.next_frame(0, timeout=10)

    def _connect(self):
        sock = socket.create_connection(("127.0.0.1", int(self._port)), timeout=10)
        self._sockets.append(sock)
        sock.settimeout(None)
        return sock

    def _connect_first(self):
        # adb accepts connections before the server is listening, then drops
        # them. The server's greeting byte is the only proof it is there.
        for _ in range(100):
            sock = self._connect()
            if sock.recv(1):
                return sock
            time.sleep(0.05)
        raise PhoneError("The live helper did not start on the phone.")

    def _decode(self, stream):
        decoder = None
        for packet in packets(stream):
            if isinstance(packet, tuple):
                self.size = packet
                # One thread on each side: ffmpeg otherwise holds back a frame per extra thread.
                decoder = subprocess.Popen(
                    ["ffmpeg", "-loglevel", "error", "-threads", "1", "-probesize", "32", "-analyzeduration", "0",
                     "-flags", "low_delay", "-f", "h264", "-i", "pipe:0", "-fps_mode", "passthrough",
                     "-threads", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                self._processes.append(decoder)
                threading.Thread(target=self._collect, args=(decoder, packet), daemon=True).start()
            else:
                try:
                    decoder.stdin.write(packet + END_OF_FRAME)
                    decoder.stdin.flush()
                except (OSError, ValueError):
                    return

    def _collect(self, decoder, size):
        length = size[0] * size[1] * 3
        while len(data := decoder.stdout.read(length)) == length:
            with self._changed:
                self._image = Image.frombytes("RGB", size, data)
                self._count += 1
                self._changed.notify_all()

    def next_frame(self, after, timeout):
        """(number, image) of the newest frame later than `after`, or the current one once time runs out."""
        with self._changed:
            self._changed.wait_for(lambda: self._count > after, timeout)
            if self._image is None:
                raise PhoneError("No video arrived from the phone.")
            return self._count, self._image

    def shell(self, command):
        """Run a command in a shell that stays open, which saves starting one each time."""
        with self._shell_lock:
            # The subshell keeps an `exit` in the command from closing the shell itself,
            # and an empty input keeps the command from swallowing the next one.
            self._shell.stdin.write(f"( {command}\n) </dev/null 2>&1; code=$?; echo; echo {END_OF_OUTPUT} $code\n".encode())
            self._shell.stdin.flush()
            lines = []
            for line in self._shell.stdout:
                text = line.decode(errors="replace")
                if text.startswith(END_OF_OUTPUT):
                    output = "".join(lines)[:-1]
                    if text.split()[1] != "0":
                        raise PhoneError(output.strip() or f"Command failed on the phone: {command[:80]}")
                    return output
                lines.append(text)
        raise ConnectionError("The connection to the phone closed.")

    def _watch_windows(self):
        with contextlib.suppress(OSError, ValueError):
            while True:
                asked = time.monotonic()
                windows = self.shell("dumpsys input | grep touchableRegion")
                with self._windows_changed:
                    self._windows = (asked, windows)
                    self._windows_changed.notify_all()

    def windows(self, max_age):
        """Which windows receive touches, as reported by the phone at most `max_age` seconds ago."""
        with self._windows_changed:
            if self._windows_changed.wait_for(lambda: time.monotonic() - self._windows[0] <= max_age, timeout=2):
                return self._windows[1]
        raise PhoneError("Lost track of what is on screen.")

    def tap_all(self, points):
        for x, y in points:
            self._control.sendall(touch_message(DOWN, x, y, self.size))
            time.sleep(self.hold)
            self._control.sendall(touch_message(UP, x, y, self.size))
            time.sleep(self.gap)

    def key(self, action, code):
        self._control.sendall(key_message(action, code))

    def long_press(self, x, y, seconds):
        self._control.sendall(touch_message(DOWN, x, y, self.size))
        time.sleep(seconds)
        self._control.sendall(touch_message(UP, x, y, self.size))


class LivePhone(Phone):
    """A phone that keeps every check in `Phone` but runs them, and its touches, over a live link."""

    def __init__(self, **options):
        super().__init__(**options)
        self.link = LiveLink(self.serial, watch=False)
        self.link.__enter__()

    def close(self):
        self.link.__exit__()

    def shell(self, command):
        return self.link.shell(command)

    def _send_taps(self, points):
        self.link.tap_all(points)

    def small_screenshot(self):
        """The current screen as a half-size JPEG."""
        _, image = self.link.next_frame(0, timeout=5)
        file = io.BytesIO()
        image.resize((image.width // 2, image.height // 2), Image.LANCZOS).save(file, "JPEG", quality=85)
        return file.getvalue()
