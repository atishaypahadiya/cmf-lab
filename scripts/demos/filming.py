"""Films the real apps on an attached phone, with made-up sensors and nothing personal on the screen."""

import asyncio
import contextlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
LAB = HERE.parent.parent
sys.path[:0] = [str(LAB), str(LAB / "scripts"), str(LAB / "voice-journal")]

import devtools
import journal_ingest
import journal_sync
import servers
from phone import Phone

PACKAGE = "com.cmflab.voicedemo"
PAGE = "8789/phone"
TILE = f"{PACKAGE}/{PACKAGE}.RecordTile"
INBOX = f"/sdcard/Android/data/{PACKAGE}/files/inbox"
NAME = "20261213T222005Z"
SAID = ("Um, so the magnet map finally works. I want to sweep the workbench twice, uh, once flat and once two centimetres "
        "higher. I need to print a small stand for the phone before Friday.")
# How long a tap takes to show.
REACTION = 0.12
REMOTE_FILM = "/sdcard/Movies/cmf-lab-demo.mp4"
# Told apart from the real app's tile by this, so that a demo can never start a real recording.
TILE_LABEL = "Demo recorder"


def run(*command):
    return subprocess.run(list(map(str, command)), capture_output=True, check=True).stdout


def build_app(folder):
    """VoiceTracer itself, under another name and with made-up senses, so that it never meets the real journal."""
    app = folder / "app"
    shutil.copytree(LAB / "voice-journal/app", app, ignore=shutil.ignore_patterns("build", "test"))
    sources = app / "src/com/cmflab/voicetracer"
    for stand_in in (HERE / "app").glob("*.java"):
        shutil.copy(stand_in, sources)
    for path in [*sources.glob("*.java"), app / "AndroidManifest.xml"]:
        text = path.read_text().replace("com.cmflab.voicetracer", PACKAGE).replace("import android.media.MediaRecorder;\n", "")
        # A fixed moment, so that neither the time nor the time zone of whoever films it shows.
        text = text.replace("LocalDateTime.now()", "LocalDateTime.of(2026, 12, 13, 14, 20)")
        text = text.replace("System.currentTimeMillis()", "1797200405000L")
        text = text.replace('.RecordTile" android:exported="true" android:label="VoiceTracer"',
                            f'.RecordTile" android:exported="true" android:label="{TILE_LABEL}"')
        path.write_text(text.replace("ZoneId.systemDefault()", 'ZoneId.of("America/Los_Angeles")'))
    sources.rename(app / "src/com/cmflab/voicedemo")

    raw, spoken = app / "res/raw", folder / "voice.aiff"
    raw.mkdir()
    run("say", "-v", "Samantha", "-r", "165", "-o", spoken, SAID)
    run("ffmpeg", "-y", "-i", spoken, "-ac", "1", "-ar", "44100", "-c:a", "aac", "-b:a", "64k", raw / "voice.m4a")
    sound = np.frombuffer(run("ffmpeg", "-i", spoken, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"), np.int16)
    levels = np.array([abs(part.astype(int)).max() for part in np.array_split(sound, round(len(sound) / 320))])
    # A voice across a room is never as loud as a file made to fill the scale.
    levels = (32767 * 0.6 * (levels / levels.max()) ** 2.4).astype(int)
    (raw / "levels.txt").write_text("\n".join(map(str, levels)))

    spec = importlib.util.spec_from_file_location("telemetry_build", LAB / "telemetry/android/build.py")
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    return tools.build(app), len(sound) / 8000


@contextlib.contextmanager
def nothing_personal(phone):
    """Hide everything on the screen that says whose phone this is, and put it all back afterwards."""
    def bar(command):
        phone.shell(f"am broadcast -a com.android.systemui.demo {command}")
    kept = {("global", "heads_up_notifications_enabled"): "0", ("global", "sysui_demo_allowed"): "1"}
    before = {key: phone.shell(f"settings get {key[0]} {key[1]}").strip() for key in kept}
    try:
        for (table, name), value in kept.items():
            phone.shell(f"settings put {table} {name} '{value}'")
        bar("-e command enter")
        bar("-e command clock -e hhmm 1420")
        bar("-e command battery -e level 100 -e plugged false")
        bar("-e command network -e wifi show -e level 4 -e mobile hide")
        phone.shell("cmd statusbar send-disable-flag notification-icons")
        yield
    finally:
        phone.shell("cmd statusbar send-disable-flag none")
        bar("-e command exit")
        for (table, name), value in before.items():
            phone.shell(f"settings delete {table} {name}" if value == "null" else f"settings put {table} {name} '{value}'")


class Film:
    """A recording of the phone's screen, and what was done to it when."""

    def __init__(self, phone):
        self._phone, self.events, self._started, self.cuts, self.moved = phone, [], None, [], None

    def __enter__(self):
        self._phone.shell(f"rm -f {REMOTE_FILM}")
        self._recorder = subprocess.Popen(["adb", "-s", self._phone.serial, "shell",
                                           f"screenrecord --bit-rate 30000000 {REMOTE_FILM}"])
        time.sleep(2.5)
        self._started = time.monotonic()
        return self

    def __exit__(self, *_):
        time.sleep(0.8)
        self._phone.shell("pkill -INT screenrecord")
        self._recorder.wait(timeout=20)
        # It writes the index after it is told to stop.
        time.sleep(1)

    def mark(self, kind, **details):
        self.events.append({"at": self.now(), "kind": kind, **details})

    def now(self):
        return time.monotonic() - self._started

    def cut(self, start, end):
        """Black out what shows between these moments, as counted by now()."""
        self.cuts.append((start, end))

    def _late(self, film):
        """How far behind now() the recording's own clock is, told by the first thing to move."""
        video, before = cv2.VideoCapture(str(film)), None
        while True:
            good, frame = video.read()
            if not good:
                raise SystemExit("Nothing happened in the recording")
            small = cv2.resize(frame, (108, 240), interpolation=cv2.INTER_AREA).astype(int)
            if before is not None and abs(small - before).max() > 12:
                return video.get(cv2.CAP_PROP_POS_MSEC) / 1000 - self.moved - REACTION
            before = small

    def tap(self, x, y):
        self.moved = self.moved or self.now()
        self.mark("tap", x=x, y=y)
        self._phone.tap(x, y)

    def tap_tile(self, x, y):
        # Phone refuses every tap on this panel, since notifications share it. This one was just found by its label.
        self.moved = self.moved or self.now()
        self.mark("tap", x=x, y=y)
        self._phone._send_taps([(x, y)])

    def save(self, folder, name, **more):
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as raw:
            run("adb", "-s", self._phone.serial, "pull", REMOTE_FILM, Path(raw) / "raw.mp4")
            self._phone.shell(f"rm -f {REMOTE_FILM}")
            # Blacked out rather than dropped, which would shift the clock of everything after it.
            late = self._late(Path(raw) / "raw.mp4")
            for event in self.events:
                event.update({name: round(event[name] + late, 3) for name in ("at", "until") if name in event})
            cuts = [(round(start + late, 3), round(end + late, 3)) for start, end in self.cuts]
            hidden = "+".join(f"between(t,{start},{end})" for start, end in cuts) or "0"
            run("ffmpeg", "-v", "error", "-y", "-i", Path(raw) / "raw.mp4", "-fps_mode", "vfr",
                "-vf", f"drawbox=color=black:t=fill:enable='{hidden}'",
                "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv444p", folder / f"{name}.mp4")
        (folder / f"{name}.json").write_text(json.dumps({"events": self.events, "cuts": cuts, **more}, indent=1, ensure_ascii=False))


def find(phone, label):
    for node in phone._read_nodes():
        if label in (node["text"], node["desc"]):
            return node["x"], node["y"]
    raise SystemExit(f"Nothing on the phone's screen is called {label}")


def install(phone, folder):
    apk, seconds = build_app(folder)
    run("adb", "-s", phone.serial, "install", "-r", "-g", apk)
    phone.shell(f"rm -rf {INBOX}")
    return apk, seconds


def file_entry(phone, folder):
    """Let the real sync collect the recording and the real journal file it, into a folder that is thrown away."""
    config = journal_ingest.load_config()
    config.root = folder / "VoiceJournal"
    journal_sync.INBOX = INBOX

    class Adb(journal_sync.Phone):
        pass
    said = []
    with contextlib.redirect_stdout(type("Lines", (), {"write": lambda _, text: said.append(text), "flush": lambda _: None})()):
        journal_sync.collect(Adb(phone.serial), config.staging)
        journal_ingest.ingest(config)
    (note,) = config.root.glob("[0-9]*/*/W*/*.md")
    return {"log": "".join(said), "path": str(note.relative_to(config.root)), "entry": note.read_text()}


def film_voice(phone, out):
    with tempfile.TemporaryDirectory() as folder:
        _, seconds = install(phone, Path(folder))
        try:
            with nothing_personal(phone):
                phone.shell(f"am start -W -n {PACKAGE}/.MainActivity")
                time.sleep(2)
                phone.shell(f"cmd statusbar add-tile {TILE}; cmd statusbar expand-settings")
                time.sleep(1.5)
                # The first page names the Wi-Fi network, so it is turned over before the film starts.
                phone.shell("input swipe 900 1000 150 1000 250")
                time.sleep(1.5)
                tile = find(phone, f"{TILE_LABEL}, Off")
                with Film(phone) as film:
                    time.sleep(0.8)
                    tapped = film.now()
                    film.tap_tile(*tile)
                    # As the panel closes, the notifications behind it show through.
                    film.cut(tapped + 0.25, tapped + 2)
                    began = time.monotonic()
                    time.sleep(3)
                    button = find(phone, "Stop")
                    time.sleep(max(0, seconds + 0.6 - (time.monotonic() - began)))
                    film.tap(*button)
                    time.sleep(2.5)
                    film.mark("sync")
                    filed = file_entry(phone, Path(folder))
                    film.mark("synced")
                    time.sleep(1.5)
                film.save(out, "voice", **filed)
        finally:
            phone.shell(f"cmd statusbar collapse; cmd statusbar remove-tile {TILE}")
            subprocess.run(["adb", "-s", phone.serial, "uninstall", PACKAGE], capture_output=True)


def film_agent(phone, out):
    """What a coding agent does on a phone. Every command runs for real, and what it prints is kept with the film."""
    serial, port = phone.serial, PAGE.partition("/")[0]
    anyone = "adb-DEMO0001-a1b2c3._adb-tls-connect._tcp"
    with tempfile.TemporaryDirectory() as folder, servers.live_sky(int(port)):
        apk, _ = install(phone, Path(folder))
        try:
            with nothing_personal(phone):
                phone.shell("am start -W -n com.cmflab.telemetry/.MainActivity")
                time.sleep(2)
                with Film(phone) as film:
                    def step(shown, command=None, keep=lambda lines: lines, tap=None, moves=False):
                        began = film.now()
                        if moves:
                            film.moved = began
                        if tap:
                            film.mark("tap", x=tap[0], y=tap[1])
                        result = subprocess.run(command or shown, shell=True, cwd=LAB, capture_output=True, text=True)
                        printed = result.stdout + result.stderr
                        if result.returncode:
                            raise SystemExit(f"{shown} failed: {printed}")
                        for own, public in ((serial, anyone), (PACKAGE, "com.cmflab.voicetracer"), (str(LAB), "~/cmf-lab")):
                            printed = printed.replace(own, public)
                        film.mark("command", shown=shown, printed=keep([line for line in printed.splitlines() if line.strip()]))
                        film.events[-1].update(at=began, until=film.now())

                    def only(*words):
                        return lambda lines: [line for line in lines if any(word in line for word in words)]
                    adb = f"adb -s '{serial}'"
                    step("adb devices", keep=lambda lines: [line for line in lines if anyone in line or "List" in line])
                    step(f"adb reverse tcp:{port} tcp:{port}", f"{adb} reverse tcp:{port} tcp:{port}")
                    step("adb install -r VoiceTracer.apk", f"{adb} install -r -g {apk}", keep=only("Success"))
                    step("adb shell am start -n com.cmflab.voicetracer/.MainActivity",
                         f"{adb} shell am start -W -n {PACKAGE}/.MainActivity", keep=only("Starting"), moves=True)
                    # Whatever was in front before is the owner's business.
                    film.cut(-60, film.now() + 0.4)
                    time.sleep(1.5)
                    step("python3 phone.py ui", keep=only("QUEUED", "Record"))
                    x, y = find(phone, "Record")
                    step(f"python3 phone.py tap {x} {y}", tap=(x, y))
                    time.sleep(2.5)
                    step("python3 phone.py ui", keep=only("00:00:", "LOCK", "Stop"))
                    step(f"python3 phone.py tap {x} {y}", tap=(x, y))
                    time.sleep(1)
                    left = film.now()
                    step("python3 telemetry/telemetry.py phone")
                    time.sleep(3)
                    # Chrome may show its last page, or the number of tabs, until this one fills the screen.
                    phone.tap(540, 1000)
                    # Chrome then explains for some seconds how to leave.
                    time.sleep(11)
                    film.cut(left + 0.1, film.now() - 1)
                    step(f"python3 scripts/devtools.py {PAGE} \"document.querySelector('#count').textContent\"")
                    time.sleep(2)
                    step("python3 -m pytest -q telemetry", keep=only("passed"))
                    time.sleep(2)
                film.save(out, "agent")
        finally:
            with contextlib.suppress(Exception):
                asyncio.run(devtools.ask(phone, PAGE, close=True))
            with contextlib.suppress(subprocess.CalledProcessError):
                run("adb", "-s", serial, "reverse", "--remove", f"tcp:{port}")
            phone.key("home")
            subprocess.run(["adb", "-s", serial, "uninstall", PACKAGE], capture_output=True)


FILMS = {"voice": film_voice, "agent": film_agent}
KEPT = Path.home() / "Library/Caches/cmf-lab-demos"

if __name__ == "__main__":
    for wanted in sys.argv[1:] or FILMS:
        FILMS[wanted](Phone(), KEPT)
