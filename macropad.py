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
import re
import secrets
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import Quartz
from AppKit import NSPasteboard, NSPasteboardTypePNG, NSPasteboardTypeTIFF

import autofix
import lab
import sound
from autofix import Failed, MissingPermission, Unavailable, run
from phone import Phone, PhoneError

PORT = 8787
TOKEN_FILE = Path(__file__).resolve().parent / ".pad_token"
MUTED_OUTPUT = Path(__file__).resolve().parent / ".muted_output"
PAGE = Path(__file__).resolve().parent / "macropad.html"
BROWSER = "com.android.chrome"
RECONNECT_SECONDS = 5
CHALLENGE_SECONDS = 5

SETTLE_SECONDS, OPEN_SECONDS, FLAG_SECONDS = 3, 10, 30

IMAGES = [NSPasteboardTypePNG, NSPasteboardTypeTIFF]
NOW_PLAYING = Path(__file__).resolve().parent / "now_playing.js"
LOGIN_FRAMEWORK = "/System/Library/PrivateFrameworks/login.framework/Versions/Current/login"


def settle(read, wanted, seconds=None):
    """The state once it is as wanted, or as it still is when time is up."""
    deadline = time.monotonic() + (SETTLE_SECONDS if seconds is None else seconds)
    while not wanted(state := read()) and time.monotonic() < deadline:
        time.sleep(0.1)
    return state


def mute_state():
    return {"muted": {"true": True, "false": False}.get(run("osascript", "-e", "output muted of (get volume settings)"))}


def heard():
    current = sound.output()
    return {"output": current.name, "muted": sound.muted(current)}


def mute_monitor():
    """Most monitors have no mute control, so send the sound to the Mac's own speakers, muted."""
    monitor, speakers = sound.output(), sound.speakers()
    before = heard()
    if not speakers:
        raise Unavailable(f"{monitor.name} has no mute control, and this Mac has no speakers to use instead", before=before)
    was_muted = sound.muted(speakers)
    # Muted before the sound gets there, or it would be heard out loud for a moment.
    sound.mute(speakers, True)
    if not settle(lambda: sound.muted(speakers), bool):
        raise Failed(f"{speakers.name} did not mute", before=before, after=heard())
    # On disk, because the pad may restart before the sound goes back.
    MUTED_OUTPUT.write_text(json.dumps({"uid": monitor.uid, "was_muted": was_muted}))
    sound.use(speakers)
    wanted = {"output": speakers.name, "muted": True}
    after = settle(heard, lambda now: now == wanted)
    if after != wanted:
        sound.mute(speakers, was_muted)
        MUTED_OUTPUT.unlink()
        raise Failed(f"The sound stayed on {after['output']}", before=before, after=after)
    return {"before": before, "after": after}


def unmute_monitor(note):
    speakers, monitor, before = sound.output(), sound.find(note["uid"]), heard()
    if monitor:
        sound.use(monitor)
    target = monitor or speakers
    if settle(sound.output, lambda now: now == target) != target:
        raise Failed(f"The sound did not go back to {target.name}", before=before, after=heard())
    sound.mute(speakers, note["was_muted"] and bool(monitor))
    MUTED_OUTPUT.unlink()
    after = settle(heard, lambda now: not now["muted"])
    if after["muted"]:
        raise Failed(f"{target.name} is still muted", before=before, after=after)
    return {"before": before, "after": after}


def toggle_mute():
    if MUTED_OUTPUT.exists():
        if sound.output() == sound.speakers() and heard()["muted"]:
            return unmute_monitor(json.loads(MUTED_OUTPUT.read_text()))
        # Someone changed the sound since, so going back would undo their choice.
        MUTED_OUTPUT.unlink()
    before = mute_state()
    if before["muted"] is None:
        return mute_monitor()
    wanted = not before["muted"]
    run("osascript", "-e", f"set volume output muted {str(wanted).lower()}")
    after = settle(mute_state, lambda now: now["muted"] == wanted)
    if after["muted"] != wanted:
        raise Failed("The mute state did not change", before=before, after=after)
    return {"before": before, "after": after}


def now_playing(*command):
    return json.loads(run("osascript", "-l", "JavaScript", str(NOW_PLAYING), *command))


def play_pause():
    before = now_playing()
    if not before["app"]:
        raise Unavailable("Nothing is open to play or pause", before=before)
    now_playing("toggle")
    after = settle(now_playing, lambda now: now["playing"] != before["playing"])
    if after["playing"] == before["playing"]:
        raise Failed(f"{before['app']} did not {'pause' if before['playing'] else 'play'}", before=before, after=after)
    return {"before": before, "after": after}


def clipboard():
    """Never what is on it: that could be anything."""
    board = NSPasteboard.generalPasteboard()
    return {"changes": board.changeCount(), "image": bool(board.availableTypeFromArray_(IMAGES))}


def may_record_screen():
    # macOS remembers the first answer for as long as a program runs, so ask from a new one after a no.
    return Quartz.CGPreflightScreenCaptureAccess() or subprocess.run(
        [sys.executable, "-c", "import Quartz, sys; sys.exit(not Quartz.CGPreflightScreenCaptureAccess())"]).returncode == 0


def screenshot():
    before = clipboard()
    try:
        run("screencapture", "-c")
        failure = None
    except Failed as error:
        failure = error
    after = settle(clipboard, lambda now: now["changes"] != before["changes"]) if not failure else clipboard()
    # Older versions of macOS hand back an empty desktop instead of failing, so ask even if it seemed to work.
    if not may_record_screen():
        Quartz.CGRequestScreenCaptureAccess()
        raise MissingPermission("Screen & System Audio Recording", **(failure.evidence if failure else {}))
    if failure:
        raise failure
    if after["changes"] == before["changes"] or not after["image"]:
        raise Failed("No picture reached the clipboard", before=before, after=after)
    return {"before": before, "after": after}


def locked():
    return bool((Quartz.CGSessionCopyCurrentDictionary() or {}).get("CGSSessionScreenIsLocked"))


def lock_screen():
    # Private, but it is the only call that locks at once whatever the "require password" delay is set to.
    ctypes.CDLL(LOGIN_FRAMEWORK).SACLockScreenImmediate()


def lock():
    before = {"locked": locked()}
    lock_screen()
    after = {"locked": settle(locked, bool)}
    if not after["locked"]:
        raise Failed("The Mac did not lock", before=before, after=after)
    return {"before": before, "after": after}


def front():
    found = re.search(r'bundleID"?="([^"]+)"', run("lsappinfo", "info", "-only", "bundleid", run("lsappinfo", "front")))
    return found and found[1]


def opener(bundle):
    def open_app():
        before = {"front": front()}
        run("open", "-b", bundle)
        after = {"front": settle(front, lambda now: now == bundle, OPEN_SECONDS if SETTLE_SECONDS else 0)}
        if after["front"] != bundle:
            if locked():
                raise Unavailable("The Mac is locked", before=before, after=after)
            raise Failed(f"{bundle} did not come to the front", before=before, after=after)
        return {"before": before, "after": after}
    return open_app


ACTIONS = {
    "mute": ("Toggle mute", toggle_mute),
    "play": ("Play or pause", play_pause),
    "screenshot": ("Screenshot to clipboard", screenshot),
    "lock": ("Lock Mac", lock),
    "code": ("VS Code", opener("com.microsoft.VSCode")),
    "terminal": ("Terminal", opener("com.apple.Terminal")),
}


def status():
    battery = psutil.sensors_battery()
    return {"cpu": round(psutil.cpu_percent()), "ram": round(psutil.virtual_memory().percent),
            "battery": battery and round(battery.percent)}


def make_server(port, token, actions, report=autofix.report):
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

    # One at a time, or two quick taps would each see the other's change and call it a failure.
    acting, log, last = threading.Lock(), deque(maxlen=20), None

    def note(line):
        log.append(f"{time.strftime('%H:%M:%S')} {line}")
        print(line, file=sys.stderr, flush=True)

    def tell(name, **what):
        return report("macropad", name, handler=f"macropad.{actions[name][1].__qualname__}", tests="test_macropad.py",
                      log=log, secrets=[token], **what)

    def press(name):
        nonlocal last
        with acting:
            last = None
            try:
                evidence = actions[name][1]()
            except Exception as error:
                note(f"{name} failed: {error}")
                return 500, tell(name, error=error)
            note(f"{name} worked")
            last = (name, evidence, time.monotonic())
            return 204, ""

    def flag():
        nonlocal last
        with acting:
            if not last or time.monotonic() - last[2] > FLAG_SECONDS:
                return 410, "Too late to flag that one"
            (name, evidence, _), last = last, None
            note(f"{name} flagged")
            return 200, tell(name, evidence=evidence, flagged=True)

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
            if self.path != "/flag" and name not in actions:
                return self._reply(404)
            code, message = flag() if self.path == "/flag" else press(name)
            self._reply(code, message.encode(), "text/plain; charset=utf-8")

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
