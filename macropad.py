#!/usr/bin/env python3
"""Turn the phone into a macro pad for this Mac, served to its browser over adb.

`phone` opens the pad on the phone when cmf_keeper.py is already serving it. Do that after each restart.
"""

import argparse
import contextlib
import ctypes
import html
import json
import os
import secrets
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import Quartz
from AppKit import NSEvent

import lab
from phone import Phone, PhoneError

PORT = 8787
TOKEN_FILE = Path(__file__).resolve().parent / ".pad_token"
PAGE = Path(__file__).resolve().parent / "macropad.html"
BROWSER = "com.android.chrome"
RECONNECT_SECONDS = 5
CHALLENGE_SECONDS = 5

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


def make_server(port, token, actions):
    buttons = "".join(f'<button data-action="{name}">{html.escape(label)}</button>'
                      for name, (label, _) in actions.items())
    page = lab.page(PAGE).replace("<!--buttons-->", buttons).encode()

    challenges, changing = {}, threading.Lock()

    def new_challenge():
        now, challenge = time.monotonic(), secrets.token_hex(16)
        with changing:
            for old in [old for old, expires in challenges.items() if expires <= now]:
                del challenges[old]
            challenges[challenge] = now + CHALLENGE_SECONDS
        return challenge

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
            # because adb opens its end to the network. So each request has to prove it knows the token.
            challenge = self.headers.get("X-Pad-Challenge", "")
            with changing:
                expires = challenges.pop(challenge, 0)
            return time.monotonic() < expires and lab.proves(
                token, f"{challenge} {self.command} {self.path}", self.headers.get("X-Pad-Proof", ""))

        def do_GET(self):
            if self.path == "/":
                self._reply(200, page, "text/html; charset=utf-8")
            elif self.path == "/challenge":
                self._reply(200, new_challenge().encode())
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


def start_server(port=PORT, file=TOKEN_FILE, actions=ACTIONS):
    """A server with a secret of its own, which it leaves in a private file for `phone` to find."""
    secret = secrets.token_urlsafe(16)
    # Before the file is touched, so a second server that cannot have the port leaves the first one's secret alone.
    server = make_server(port, secret, actions)
    file.unlink(missing_ok=True)
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as private:
        private.write(secret)
    return server, secret


def connect_phone(port):
    phone = Phone()
    phone._run("-s", phone.serial, "reverse", f"tcp:{port}", f"tcp:{port}")
    return phone


def close_tunnel(port):
    phone = Phone()
    phone._run("-s", phone.serial, "reverse", "--remove", f"tcp:{port}")


def open_pad(phone, port, secret, path="/", tab="cmf-lab"):
    """Open a page on the phone. Call connect_phone first: it fails if another app would get the secret instead."""
    url = f"http://{lab.fresh_address(port)}{path}#{secret}"
    # The application id makes Chrome reuse that tab instead of adding one on every start.
    phone.shell(f"am start -a android.intent.action.VIEW -d {shlex.quote(url)} -p {BROWSER} "
                f"--es com.android.browser.application_id {tab}")


def show(port=PORT, file=TOKEN_FILE):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).close()
        secret = file.read_text()
    except OSError:
        raise PhoneError("The pad is not running. Start it with `cmf_keeper.py start`, or run `macropad.py` by itself.")
    open_pad(connect_phone(port), port, secret)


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
    mode.add_argument("command", nargs="?", choices=["phone"], help="show the pad on the phone, if it is already being served")
    mode.add_argument("--serve", action="store_true", help="only answer the pad; cmf_keeper.py looks after the phone")
    args = parser.parse_args()
    if args.command:
        try:
            return show()
        except PhoneError as error:
            sys.exit(f"error: {error}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    psutil.cpu_percent()  # The first reading is always 0: each one measures since the last.
    server, secret = start_server()
    if args.serve:
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def opened(phone):
        open_pad(phone, PORT, secret)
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
