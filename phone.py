#!/usr/bin/env python3
"""Inspect and control an Android phone over adb."""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

LAST_UI = Path(__file__).resolve().parent / ".last_ui.json"
BLOCKLIST = Path(__file__).resolve().parent / "blocked_apps.json"
FIND_LAUNCHER = "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME"
REMOTE_DUMP = "/sdcard/ui.xml"
TLS_SUFFIX = "._adb-tls-connect._tcp"

KEYS = {"home": 3, "back": 4, "power": 26, "enter": 66, "recents": 187}

# Named by finger direction, so "up" scrolls down. Endpoints stay clear of the
# screen edges, where Android reads a swipe as back, home or the shade. For a
# 1080x2400 screen, and scaled to any other.
SWIPES = {
    "up": (540, 1700, 540, 700),
    "down": (540, 700, 540, 1700),
    "left": (880, 1200, 200, 1200),
    "right": (200, 1200, 880, 1200),
}
SWIPE_MS = 300
SWIPE_SCREEN = 1080, 2400

LONG_PRESS_MS = 600

BLOCK_PATTERNS = ["upi", "bank", "pay", "wallet"]

# Regexes that recognise restricted apps among the installed packages.
DISCOVERY = {
    "banking_payment": r"americanexpress|amex|paypal|venmo|cashapp|squareup\.cash|revolut|transferwise|monzo|klarna|coinbase"
                       r"|binance|robinhood|tradingview|zerodha|groww|paisa|phonepe|wallet|paytm|bhim|dreamplug"
                       r"|myjio|upi|bank|pay\b",
    "shopping": r"amazon|ebay|etsy|walmart|aliexpress|temu|shein|flipkart|myntra|\.hm\.|meesho|ajio|nykaa"
                r"|zepto|grofers|instacart|android\.vending$",
    "food_delivery": r"ubercab\.eats|doordash|grubhub|deliveroo|justeat|swiggy|zomato|dominos",
    "travel_tickets": r"airbnb|booking|expedia|lyft|uber|grab|olacabs|rapido|porter|goibibo|makemytrip|skyscanner"
                      r"|airindia|irctc|bt\.bms",
    "identity": r"authenticator|okta|id\.me|digiyatra|digilocker|password|bitwarden|lastpass",
    "messaging": r"whatsapp|telegram|securesms|discord|truecaller|apps\.messaging$|android\.dialer$"
                 r"|android\.gm$|tachyon$|signal|messenger|\.orca$|wechat|tencent\.mm$|viber|slack",
    "social": r"instagram|facebook|twitter|linkedin|reddit|tiktok|snapchat|threads|pinterest",
}


class PhoneError(Exception):
    """A failure the user can act on."""


class RestrictedError(PhoneError):
    """A refusal caused by the blocklist."""


def pick_serial(devices_output):
    rows = [line.split("\t") for line in devices_output.splitlines() if "\t" in line]
    active = [serial for serial, state in rows if state.strip() == "device"]
    candidates = [s for s in active if s.endswith(TLS_SUFFIX)] or active

    # mDNS re-registers the same phone as "name (2)" after a reconnect.
    phones = {}
    for serial in candidates:
        phones.setdefault(re.sub(r" \(\d+\)", "", serial), serial)

    if not phones:
        seen = ", ".join(f"{serial} ({state.strip()})" for serial, state in rows) or "none"
        raise PhoneError(f"No active device. adb sees: {seen}. Reconnect with `adb connect`.")
    if len(phones) > 1:
        raise PhoneError(f"Several phones attached: {', '.join(phones.values())}. Set PHONE_SERIAL to one.")
    return next(iter(phones.values()))


def parse_ui(xml):
    nodes = []
    for element in ET.fromstring(xml).iter("node"):
        get = element.get
        text, desc = get("text", ""), get("content-desc", "")
        clickable, scrollable = get("clickable") == "true", get("scrollable") == "true"
        left, top, right, bottom = map(int, re.findall(r"-?\d+", get("bounds")))
        if not (text or desc or clickable or scrollable) or right <= left or bottom <= top:
            continue
        nodes.append({
            "index": len(nodes),
            "x": (left + right) // 2,
            "y": (top + bottom) // 2,
            "bounds": (left, top, right, bottom),
            "text": text,
            "desc": desc,
            "id": get("resource-id", "").rpartition("/")[2],
            "class": get("class", "").rpartition(".")[2],
            "clickable": clickable,
            "scrollable": scrollable,
        })
    return nodes


def format_node(node):
    labels = [json.dumps(node["text"], ensure_ascii=False)] if node["text"] else []
    if node["desc"] and node["desc"] != node["text"]:
        labels.append(f"desc={json.dumps(node['desc'], ensure_ascii=False)}")
    parts = [
        f"[{node['index']}]".rjust(5),
        f"({node['x']},{node['y']})".ljust(11),
        " ".join(labels) or node["class"],
        f"#{node['id']}" if node["id"] else "",
        "click" if node["clickable"] else "",
        "scroll" if node["scrollable"] else "",
    ]
    return " ".join(part for part in parts if part)


def input_text_commands(text):
    if not text or not re.fullmatch(r"[ -~]+", text):
        raise PhoneError("`input text` only sends printable ASCII on one line; use `key enter` for a new line.")
    # `input` turns every "%s" into a space and has no escape for a literal one,
    # so split between the "%" and the "s" and send the halves separately.
    chunks = re.split(r"(?<=%)(?=s)", text)
    return [f"input text {shlex.quote(chunk.replace(' ', '%s'))}" for chunk in chunks]


def parse_focus(dump):
    window = re.search(r"mCurrentFocus=Window\{\S+ u\d+ ([^}]+)\}", dump)
    window = window and window[1]
    app = re.search(r"mFocusedApp=ActivityRecord\{\S+ u\d+ (\S+)", dump)
    return {"window": window, "app": window if window and "/" in window else app and app[1]}


def parse_notifications(dump):
    section = re.search(r"^  Notification List:\n(.*?)(?=^  [A-Z][^=\n]*:$|\Z)", dump, re.M | re.S)
    if not section:
        return []

    def extra(record, name):
        # Values can span lines, so read up to the next key or the closing brace.
        match = re.search(
            rf"^ +android\.{name}=\w+ \((.*?)\)\n(?= +[\w.]+=| +\}})", record, re.M | re.S)
        return match[1] if match else ""

    records = re.split(r"^    NotificationRecord\(", section[1], flags=re.M)[1:]
    return [{
        "package": re.search(r"pkg=(\S+)", record)[1],
        "title": extra(record, "title"),
        "text": extra(record, "text"),
        "big_text": extra(record, "bigText"),
    } for record in records]


def block_reason(package, blocklist):
    name = package.lower()
    for category, entries in blocklist["packages"].items():
        for entry in map(str.lower, entries):
            if name == entry or name.startswith(entry + "."):
                return f"listed under {category}"
    pattern = next((p for p in blocklist["patterns"] if p.lower() in name), None)
    return f'matches pattern "{pattern}"' if pattern else None


def touch_target(dump, x, y):
    """Name of the window that would receive a touch, from `dumpsys input` (listed topmost first)."""
    windows = re.findall(r"name=(?:[0-9a-f]+ )?(.*?), id=\d+.*? inputConfig=(.*?), .*?touchableRegion=(.*?), owner", dump)
    for name, config, region in windows:
        if re.search(r"\b(SPY|NOT_VISIBLE|NOT_TOUCHABLE)\b", config):
            continue
        for rect in re.findall(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", region):
            left, top, right, bottom = map(int, rect)
            if left <= x < right and top <= y < bottom:
                return name
    return None


def owners(dump, wanted):
    """Processes that own the windows whose name passes, from `dumpsys input`."""
    windows = re.findall(r"name=(?:[0-9a-f]+ )?(.*?), id=\d+.*?touchableRegion=.*?, ownerPid=(\d+)", dump)
    return {pid for name, pid in windows if wanted(name)}


def parse_launcher_titles(dump):
    """(title, package) for every icon on the home screen and in the app drawer."""
    placed = re.findall(r"targetComponent=ComponentInfo\{([^/}]+)/.*? title=(.+?) isPrivateApp=", dump)
    drawer = re.findall(r'^\s*title="(.+?)" .*?componentName=([\w.]+)', dump, re.M)
    return {(title, package) for package, title in placed if title != "null"} | set(drawer)


def _contains(outer, inner):
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def labels_at(nodes, x, y):
    """Labels a tap at (x, y) could activate, or None if it hits a button with no label."""
    hit = [n for n in nodes if _contains(n["bounds"], (x, y, x, y))]
    buttons = [n["bounds"] for n in hit if n["clickable"]]
    if buttons:
        # A card in recents carries its app name on a child, away from the tap point.
        button = min(buttons, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        hit += [n for n in nodes if _contains(button, n["bounds"])]
    labels = {label for n in hit for label in (n["text"], n["desc"]) if label}
    return None if buttons and not labels else labels


def names_app(label, title):
    """True if the label is the app's title, alone or followed by a badge such as ", 3 notifications"."""
    return label == title or label.startswith(title) and not label[len(title)].isalnum()


def open_command(package):
    # monkey turns auto-rotate on when it exits, so put it back if it was off.
    return (f"rotation=$(settings get system accelerometer_rotation); "
            f"monkey -p {package} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1; launched=$?; "
            f'[ $launched = 0 ] || echo "{package} is not installed or has no launcher icon" >&2; '
            f'[ "$rotation" = 0 ] && settings put system accelerometer_rotation 0; exit $launched')


class Phone:
    def __init__(self, serial=None, last_ui=LAST_UI, blocklist=None, force_restricted=False):
        self.serial = serial or os.environ.get("PHONE_SERIAL") or pick_serial(self._run("devices").decode())
        self.last_ui = last_ui
        self.blocklist = blocklist or BLOCKLIST
        self.force_restricted = force_restricted
        self._launcher = self._size = None

    @staticmethod
    def _run(*args):
        try:
            result = subprocess.run(["adb", *args], capture_output=True, timeout=30)
        except FileNotFoundError:
            raise PhoneError("adb is not on PATH. Install it with `brew install android-platform-tools`.")
        except subprocess.TimeoutExpired:
            raise PhoneError("adb timed out. Check the phone is awake and on the same Wi-Fi.")
        if result.returncode:
            detail = (result.stderr or result.stdout).decode(errors="replace").strip()
            raise PhoneError(f"adb failed: {detail or f'exit code {result.returncode}'}")
        return result.stdout

    def shell(self, command):
        return self._run("-s", self.serial, "shell", command).decode(errors="replace")

    def focus(self):
        return parse_focus(self.shell("dumpsys window"))

    def launcher(self):
        """The home screen's package/activity. Phones differ, and taps there need checking icon by icon."""
        if not self._launcher:
            found = re.search(r"^([\w.]+/[\w.$]+)\s*$", self.shell(FIND_LAUNCHER), re.M)
            if not found:
                raise PhoneError("Refused: cannot tell which app is the home screen.")
            self._launcher = found[1]
        return self._launcher

    def size(self):
        """Screen width and height in the pixels that touches use."""
        if not self._size:
            sizes = re.findall(r"size: (\d+)x(\d+)", self.shell("wm size"))
            # An override, if there is one, is listed after the panel's own size.
            self._size = tuple(map(int, sizes[-1])) if sizes else SWIPE_SCREEN
        return self._size

    def _block_reason(self, package):
        try:
            return block_reason(package, json.loads(self.blocklist.read_text()))
        except (OSError, ValueError, KeyError, AttributeError, TypeError) as error:
            raise PhoneError(f"Refused: cannot read {self.blocklist.name} ({error}). Run `scan-blocked`.")

    def _guard(self, package):
        # Every unknown here refuses: a wrong "allowed" could spend money or send a message.
        if self.force_restricted:
            return
        if not package:
            raise PhoneError("Refused: cannot tell which app is in front. Try again in a moment.")
        reason = self._block_reason(package)
        if reason:
            raise RestrictedError(f"Refused: {package} is restricted ({reason}).")

    def _look(self):
        """What is in front, refusing a restricted app or anything lying over it: (dump, window, package)."""
        # One command for every question: each separate trip to the phone costs more than the tap itself.
        screen = self.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'; dumpsys input | grep touchableRegion")
        focus = parse_focus(screen)
        window, package = focus["window"], (focus["app"] or "").partition("/")[0]
        self._guard(package)
        # The notification shade takes the focus while Android still calls the app beneath it the focused one.
        if not window or "/" not in window:
            theirs = owners(screen, lambda name: name == window)
            if not theirs or not theirs <= owners(screen, lambda name: name.startswith(f"{package}/")):
                raise PhoneError(f"Refused: {window or 'an unknown window'} is over {package}. Try `key back` first.")
        return screen, window, package

    def _guard_foreground(self):
        """Refuse if a restricted app is in front; otherwise return the package that is."""
        return None if self.force_restricted else self._look()[2]

    def _guard_points(self, points):
        if self.force_restricted:
            return
        screen, window, foreground = self._look()
        for x, y in points:
            # An overlay can take touches while another app keeps the focus.
            target = touch_target(screen, x, y)
            if target and "/" in target:
                self._guard(target.partition("/")[0])
            elif target not in (window, "InputMethod"):
                raise PhoneError(
                    f"Refused: a tap at ({x},{y}) would go to {target or 'an unknown window'}, not {foreground}.")
        if foreground == self.launcher().partition("/")[0]:
            if len(points) > 1:
                raise PhoneError("Refused: tap home screen icons one at a time.")
            self._guard_icon(*points[0])

    def _guard_icon(self, x, y):
        titles = parse_launcher_titles(self.shell(f"dumpsys activity {self.launcher()} --all"))
        labels = labels_at(self._read_nodes(), x, y)
        if not titles or labels is None:
            raise PhoneError(f"Refused: cannot tell what a tap at ({x},{y}) on the home screen would open.")
        for title, package in titles:
            if any(names_app(label, title) for label in labels):
                self._guard(package)

    def scan_blocked(self):
        """Add installed restricted apps to the blocklist; never removes entries."""
        if self.blocklist.exists():
            blocklist = json.loads(self.blocklist.read_text())
        else:
            blocklist = {"patterns": BLOCK_PATTERNS, "packages": {}}
        listed = {entry for entries in blocklist["packages"].values() for entry in entries}
        added = []
        for package in sorted(re.findall(r"^package:(\S+)", self.shell("pm list packages"), re.M)):
            category = next((c for c, regex in DISCOVERY.items() if re.search(regex, package, re.I)), None)
            if category and package not in listed:
                blocklist["packages"].setdefault(category, []).append(package)
                added.append(package)
        self.blocklist.write_text(json.dumps(blocklist, indent=2) + "\n")
        return added

    def _read_nodes(self):
        # uiautomator can exit 0 without writing, so remove the old dump first or
        # a failure would read as the previous screen. Removing it afterwards
        # keeps screen contents out of shared storage.
        command = (f"rm -f {REMOTE_DUMP}; uiautomator dump {REMOTE_DUMP} 2>&1; "
                   f"cat {REMOTE_DUMP} 2>/dev/null; rm -f {REMOTE_DUMP}")
        for _ in range(2):
            status, marker, xml = self.shell(command).partition("<?xml")
            if marker:
                break
        else:
            raise PhoneError(f"uiautomator could not read the screen: {status.strip()}")
        return parse_ui(marker + xml)

    def ui(self):
        nodes = self._read_nodes()
        self.last_ui.write_text(json.dumps({"window": self.focus()["window"], "nodes": nodes}))
        return nodes

    def screenshot(self):
        png = self._run("-s", self.serial, "exec-out", "screencap", "-p")
        if not png.startswith(b"\x89PNG"):
            raise PhoneError(f"screencap did not return a PNG: {png[:200]!r}")
        return png

    def screen(self, path="screen.png"):
        Path(path).write_bytes(self.screenshot())
        return path

    def tap(self, x, y):
        self.tap_burst([(x, y)])

    def tap_burst(self, points):
        """Tap several points in order. All are checked first, and one refusal stops them all."""
        points = [(int(x), int(y)) for x, y in points]
        self._guard_points(points)
        self._send_taps(points)

    def _send_taps(self, points):
        self.shell("; ".join(f"input tap {x} {y}" for x, y in points))

    def long_press(self, x, y):
        self._guard_points([(int(x), int(y))])
        self.shell(f"input swipe {int(x)} {int(y)} {int(x)} {int(y)} {LONG_PRESS_MS}")

    def tap_id(self, index):
        if not self.last_ui.exists():
            raise PhoneError("No saved dump. Run `ui` first.")
        saved = json.loads(self.last_ui.read_text())
        node = next((n for n in saved["nodes"] if n["index"] == index), None)
        if node is None:
            raise PhoneError(f"No index {index} in the last dump ({len(saved['nodes'])} nodes).")
        window = self.focus()["window"]
        if window != saved["window"]:
            raise PhoneError(f"Screen changed since the last dump ({saved['window']} -> {window}). Run `ui` again.")
        self.tap(node["x"], node["y"])
        return node

    def type(self, text):
        self._guard_foreground()
        for command in input_text_commands(text):
            self.shell(command)

    def key(self, name):
        # Enter can send a message or press a focused button; the rest only navigate away.
        if name == "enter" and self._guard_foreground() == self.launcher().partition("/")[0]:
            raise PhoneError("Refused: enter on the home screen opens the top search result. Use `open` instead.")
        self.shell(f"input keyevent {KEYS[name]}")

    def swipe(self, direction):
        self._guard_foreground()
        points = (round(at * mine / usual) for at, mine, usual in zip(SWIPES[direction], self.size() * 2, SWIPE_SCREEN * 2))
        self.shell("input swipe {} {} {} {} {}".format(*points, SWIPE_MS))

    def open(self, package):
        if not re.fullmatch(r"\w+(\.\w+)+", package, re.ASCII):
            raise PhoneError(f"Not a package name: {package}")
        self._guard(package)
        self.shell(open_command(package))

    def notifications(self):
        return parse_notifications(self.shell("dumpsys notification --noredact"))


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    guarded = argparse.ArgumentParser(add_help=False)
    guarded.add_argument("--force-restricted", action="store_true",
                         help="allow this one command on an app in blocked_apps.json")

    commands.add_parser("ui", help="list useful on-screen nodes")
    commands.add_parser("screen", help="save a screenshot").add_argument("path", nargs="?", default="screen.png")
    for name, summary in (("tap", "tap coordinates"), ("long-press", "long-press coordinates")):
        command = commands.add_parser(name, help=summary, parents=[guarded])
        command.add_argument("x", type=int)
        command.add_argument("y", type=int)
    commands.add_parser("tap-id", help="tap a node from the last ui dump",
                        parents=[guarded]).add_argument("index", type=int)
    commands.add_parser("type", help="type text into the focused field", parents=[guarded]).add_argument("text")
    commands.add_parser("key", help="press a key", parents=[guarded]).add_argument("name", choices=KEYS)
    commands.add_parser("swipe", help="swipe in a finger direction",
                        parents=[guarded]).add_argument("direction", choices=SWIPES)
    commands.add_parser("app", help="print the focused package/activity")
    commands.add_parser("open", help="launch an app", parents=[guarded]).add_argument("package")
    commands.add_parser("notifs", help="list active notifications")
    commands.add_parser("scan-blocked", help="add installed restricted apps to blocked_apps.json")
    return parser


def run(args, phone):
    match args.command:
        case "ui":
            print("\n".join(map(format_node, phone.ui())) or "No useful nodes on screen.")
        case "screen":
            print(phone.screen(args.path))
        case "tap":
            phone.tap(args.x, args.y)
        case "long-press":
            phone.long_press(args.x, args.y)
        case "tap-id":
            print("Tapped", format_node(phone.tap_id(args.index)).strip())
        case "type":
            phone.type(args.text)
        case "key":
            phone.key(args.name)
        case "swipe":
            phone.swipe(args.direction)
        case "app":
            focus = phone.focus()
            print(focus["app"] or "No focused app.")
            if focus["window"] and focus["window"] != focus["app"]:
                print(f"Covered by: {focus['window']}")
        case "open":
            phone.open(args.package)
        case "notifs":
            items = phone.notifications()
            if not items:
                print("No active notifications.")
            for item in items:
                print(item["package"], item["title"], item["text"].replace("\n", " "), sep=" | ")
        case "scan-blocked":
            print("\n".join(phone.scan_blocked()) or "Nothing new to block.")


def main():
    args = build_parser().parse_args()
    try:
        run(args, Phone(force_restricted=getattr(args, "force_restricted", False)))
    except RestrictedError as error:
        # Only a person at the command line hears about the override, never an agent using the MCP server.
        sys.exit(f"error: {error} --force-restricted overrides this once.")
    except PhoneError as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
