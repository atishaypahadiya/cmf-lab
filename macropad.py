#!/usr/bin/env python3
"""Turn the phone into a macro pad for this Mac, served to its browser over adb."""

import argparse
import contextlib
import ctypes
import hmac
import html
import json
import os
import secrets
import shlex
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import Quartz
from AppKit import NSEvent

from phone import Phone, PhoneError

PORT = 8787
TOKEN_FILE = Path(__file__).resolve().parent / ".pad_token"
PAGE = Path(__file__).resolve().parent / "macropad.html"
BROWSER = "com.android.chrome"
RECONNECT_SECONDS = 5

MEDIA_KEY_EVENT, MEDIA_KEY_SUBTYPE, PLAY_KEY = 14, 8, 16
LOGIN_FRAMEWORK = "/System/Library/PrivateFrameworks/login.framework/Versions/Current/login"


def command(*args):
    def run():
        subprocess.run(args, check=True, capture_output=True, timeout=10)
    return run


def needs(allowed, ask, action):
    """Without permission macOS ignores key presses and hands back an empty desktop, with no error for either."""
    def run():
        if not allowed():
            ask()
            raise PermissionError("Allow Python in System Settings > Privacy & Security, then try again.")
        action()
    return run


def play_pause():
    for state in (0xA, 0xB):  # down, then up
        event = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            MEDIA_KEY_EVENT, (0, 0), state << 8, 0, 0, None, MEDIA_KEY_SUBTYPE, PLAY_KEY << 16 | state << 8, -1)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event.CGEvent())


def lock():
    # Private, but it is the only call that locks at once whatever the "require password" delay is set to.
    ctypes.CDLL(LOGIN_FRAMEWORK).SACLockScreenImmediate()


ACTIONS = {
    "mute": ("Toggle mute", command(
        "osascript", "-e", "set volume output muted not (output muted of (get volume settings))")),
    "play": ("Play or pause", needs(
        Quartz.CGPreflightPostEventAccess, Quartz.CGRequestPostEventAccess, play_pause)),
    "screenshot": ("Screenshot to clipboard", needs(
        Quartz.CGPreflightScreenCaptureAccess, Quartz.CGRequestScreenCaptureAccess, command("screencapture", "-c"))),
    "lock": ("Lock Mac", lock),
    "code": ("VS Code", command("open", "-a", "Visual Studio Code")),
    "terminal": ("Terminal", command("open", "-a", "Terminal")),
}


def status():
    battery = psutil.sensors_battery()
    return {"cpu": round(psutil.cpu_percent()), "ram": round(psutil.virtual_memory().percent),
            "battery": battery and round(battery.percent)}


def load_token(path=TOKEN_FILE):
    """The same token every time, so a pad left open on the phone still works after the Mac restarts."""
    with contextlib.suppress(FileExistsError):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(secrets.token_urlsafe(16))
    return path.read_text()


def make_server(port, token, actions):
    buttons = "".join(f'<button data-action="{name}">{html.escape(label)}</button>'
                      for name, (label, _) in actions.items())
    page = PAGE.read_text().replace("<!--buttons-->", buttons).encode()

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code, body=b"", kind="text/plain"):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _allowed(self):
            # Any app or web page on the phone or the Mac can reach this port, and anyone on the phone's Wi-Fi,
            # because adb opens its end to the network. So each request needs the token.
            given = self.headers.get("X-Pad-Token", "")
            return hmac.compare_digest(given.encode(), token.encode())

        def do_GET(self):
            if self.path == "/":
                self._reply(200, page, "text/html; charset=utf-8")
            elif self.path != "/status":
                self._reply(404)
            elif not self._allowed():
                self._reply(403)
            else:
                self._reply(200, json.dumps(status()).encode(), "application/json")

        def do_POST(self):
            name = self.path.removeprefix("/press/")
            if not self._allowed():
                return self._reply(403)
            if name not in actions:
                return self._reply(404)
            try:
                actions[name][1]()
            except Exception as error:
                print(f"{name} failed: {error}", file=sys.stderr, flush=True)
                return self._reply(500)
            self._reply(204)

        def log_message(self, *_):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def connect_phone(port):
    phone = Phone()
    phone._run("-s", phone.serial, "reverse", f"tcp:{port}", f"tcp:{port}")
    return phone


def close_tunnel(port):
    phone = Phone()
    phone._run("-s", phone.serial, "reverse", "--remove", f"tcp:{port}")


def open_pad(phone, url, tab="cmf-lab"):
    # The application id makes Chrome reuse that tab instead of adding one on every start.
    phone.shell(f"am start -a android.intent.action.VIEW -d {shlex.quote(url)} -p {BROWSER} "
                f"--es com.android.browser.application_id {tab}")


def keep_connected(connect, opened, stop):
    """Open the pad once the phone is there, then keep restoring the tunnel."""
    # Wireless adb drops when the phone changes network or sleeps for long, and takes the tunnel with it.
    phone = waiting = None
    while True:
        try:
            found = connect()
            if not phone:
                opened(found)
                phone = found
        except PhoneError:
            if not phone and not waiting:
                print("Waiting for the phone. Check that wireless debugging is on.", flush=True)
                waiting = True
        if stop.wait(RECONNECT_SECONDS):
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true", help="only answer the pad; cmf_keeper.py looks after the phone")
    mode.add_argument("--open", action="store_true", help="show the pad on the phone, if it is already being served")
    args = parser.parse_args()
    url = f"http://localhost:{PORT}/#{load_token()}"
    if args.open:
        try:
            return open_pad(connect_phone(PORT), url)
        except PhoneError as error:
            sys.exit(f"error: {error}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    psutil.cpu_percent()  # The first reading is always 0: each one measures since the last.
    server = make_server(PORT, load_token(), ACTIONS)
    if args.serve:
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def opened(phone):
        open_pad(phone, url)
        print("The pad is open on the phone. Ctrl-C stops it.", flush=True)

    try:
        with contextlib.suppress(KeyboardInterrupt):
            keep_connected(lambda: connect_phone(PORT), opened, threading.Event())
    finally:
        server.shutdown()
        with contextlib.suppress(PhoneError):
            close_tunnel(PORT)


if __name__ == "__main__":
    main()
