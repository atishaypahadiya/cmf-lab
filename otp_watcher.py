#!/usr/bin/env python3
"""Copy login codes from the phone's notifications to the Mac clipboard, then clear them a minute later.

Run it by hand only. Codes and messages stay in memory: nothing here may print them, save them,
or make them available to mcp_server.py.
"""

import contextlib
import re
import signal
import subprocess
import sys
import threading
import time

from phone import Phone, PhoneError, parse_notifications

INTERVAL = 1
CLEAR_AFTER = 60
STALE_AFTER = 60
MAX_DISTANCE = 80

# The full dump is about 1 MB, nearly all of it settings and history, so cut it down on the phone.
LIST_NOTIFICATIONS = "dumpsys notification --noredact | sed -n '/^  Notification List:/,/^  [A-Z][^=]*:$/p'"

NUMBER = re.compile(r"(?<![\w/.,₹$*#+-])(?:[A-Z]{1,3}-)?(\d{3}[ -]\d{3}|\d{4,8})(?![\w/]|[ .,:-]\d)")
NOT_A_CODE = re.compile(r"(?:₹|\$|\b(?:rs|inr|usd|a/c|acc?t|account|card|ending(?: in| with)?|bal|balance|txn|transaction"
                        r"|ref|reference|order|no|call|id))\W*$", re.I)
CLEAR_SIGN = re.compile(r"\b(?:otp|one[- ]time|verification|verify|pass ?code|2fa|two[- ]factor"
                        r"|(?:login|sign[- ]?in|security|access|confirmation|auth|authentication) code)\b", re.I)
WEAK_SIGN = re.compile(r"\bcode(?: is\b|:)|\bis your (?:\w+ ){0,3}code\b", re.I)
OFFER = re.compile(r"\b(?:promo|coupon|discount|voucher|referral|gift|offer)\b|% off", re.I)

ALERT = """on run argv
display notification "Login code copied. It clears in a minute." with title (item 1 of argv)
end run"""


def find_code(text):
    signs = list(CLEAR_SIGN.finditer(text)) or ([] if OFFER.search(text) else list(WEAK_SIGN.finditer(text)))
    found = []
    for number in NUMBER.finditer(text):
        if NOT_A_CODE.search(text[:number.start()]):
            continue
        distance = min((max(sign.start() - number.end(), number.start() - sign.end()) for sign in signs),
                       default=MAX_DISTANCE + 1)
        if distance <= MAX_DISTANCE:
            found.append((distance, re.sub(r"\D", "", number[1])))
    return min(found)[1] if found else None


class MacClipboard:
    # Codes go through stdin because any process can read another's arguments.
    def read(self):
        return subprocess.run(["pbpaste"], capture_output=True, timeout=5).stdout.decode(errors="replace")

    def write(self, text):
        subprocess.run(["pbcopy"], input=text.encode(), timeout=5, check=True)


def mac_alert(sender):
    # macOS saves notifications to disk, so this gets the sender and never the code.
    subprocess.run(["osascript", "-", sender], input=ALERT.encode(), capture_output=True, timeout=10)


class Watcher:
    def __init__(self, clipboard, alert, clear_after=CLEAR_AFTER):
        self._clipboard = clipboard
        self._alert = alert
        self._clear_after = clear_after
        self._seen = None
        self._copied = None
        self._timer = None
        self._lock = threading.Lock()

    def check(self, notes):
        """Copy any code that was not in the previous list. The first list only sets the starting point."""
        showing = {}
        for note in notes:
            code = find_code("\n".join((note["title"], note["text"], note["big_text"])))
            if code:
                showing.setdefault(code, note)
        new = [] if self._seen is None else [code for code in showing if code not in self._seen]
        self._seen = set(showing)
        for code in new:
            self._copy(code)
            title = showing[code]["title"]
            self._alert(title if title and code not in re.sub(r"\D", "", title) else showing[code]["package"])

    def forget(self):
        """Treat the next list as the starting point again."""
        self._seen = None

    def _copy(self, code):
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._clipboard.write(code)
            self._copied = code
            self._timer = threading.Timer(self._clear_after, self.clear, [code])
            self._timer.daemon = True
            self._timer.start()

    def clear(self, code=None):
        """Empty the clipboard if it still holds our code. A `code` that has been replaced is left alone."""
        with self._lock:
            if self._copied is None or code not in (None, self._copied):
                return
            if self._clipboard.read() == self._copied:
                self._clipboard.write("")
            self._copied = None


def run(watcher, connect, interval=INTERVAL):
    """Poll until interrupted. `connect` returns a function that reads the current notifications."""
    read = lost = None
    checked = time.time()
    try:
        while True:
            try:
                read = read or connect()
                notes = read()
            except PhoneError:
                # The error can quote part of the dump, messages included, so it is never shown.
                if not lost:
                    print("Phone not reachable. Retrying.", flush=True)
                read, lost = None, True
            else:
                if lost:
                    print("Phone is back.", flush=True)
                lost = False
                # Wall time, because the monotonic clock stops while the Mac sleeps. Codes from back then are no use now.
                if time.time() - checked > STALE_AFTER:
                    watcher.forget()
                checked = time.time()
                watcher.check(notes)
            time.sleep(interval)
    finally:
        watcher.clear()


def connect_phone():
    phone = Phone()
    return lambda: parse_notifications(phone.shell(LIST_NOTIFICATIONS))


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    print("Watching for login codes. Ctrl-C stops and clears.", flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        run(Watcher(MacClipboard(), mac_alert), connect_phone)


if __name__ == "__main__":
    main()
