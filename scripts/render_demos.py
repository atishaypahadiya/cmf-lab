#!/usr/bin/env python3
"""Make every picture in docs/assets again: the real interfaces, fed with made-up data.

    pip install -r scripts/requirements-demos.txt && playwright install chromium
    python3 scripts/render_demos.py film       film the apps on an attached phone, once
    python3 scripts/render_demos.py            render all of them
    python3 scripts/render_demos.py telemetry  render one

To add a project, write a function that yields its frames and put it in DEMOS.
"""

import argparse
import asyncio
import base64
import bisect
import contextlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

LAB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LAB / "scripts/demos"))

import cv2
import numpy as np
from playwright.async_api import async_playwright

ASSETS = LAB / "docs/assets"
FILMS = Path.home() / "Library/Caches/cmf-lab-demos"
MOVING, SHARP = 1920, 2560  # Width in real pixels of the GIFs and of the stills.
MOST_BYTES = 5_000_000
PORT = 8798

# The arrow that a headless browser does not draw.
POINTER = """
addEventListener('DOMContentLoaded', () => {
  const arrow = document.createElement('div')
  arrow.id = 'demo-pointer'
  arrow.style.cssText = 'position:fixed;z-index:9;pointer-events:none;left:-40px;top:0;width:20px;height:24px'
  arrow.innerHTML = '<svg viewBox="0 0 20 24" width="20" height="24"><path d="M2 2V19L6.5 15L9.5 22L12.5 20.7L9.5 14H15.5Z" fill="#fff" stroke="#000" stroke-width="1.5"/></svg>'
  document.body.append(arrow)
  addEventListener('pointermove', event => { arrow.style.left = `${event.clientX - 2}px`; arrow.style.top = `${event.clientY - 2}px` }, true)
})
"""
# Lets the renderer wait until everything it sent has been drawn from.
COUNTER = """
window.__heard = 0
const Plain = WebSocket
window.WebSocket = class extends Plain {
  constructor(...given) { super(...given); this.addEventListener('message', () => setTimeout(() => { window.__heard++ }, 0)) }
}
"""


def glide(part):
    part = min(1, max(0, part))
    return part * part * (3 - 2 * part)


def between(one, other, part):
    return [a + (b - a) * glide(part) for a, b in zip(one, other)]


class Camera:
    """Takes the frames of one demo, with the page's clock moved on by hand."""

    def __init__(self, browser, folder, pixels, fps):
        self._browser, self._folder, self._pixels, self._fps = browser, folder, pixels, fps
        self.frames, self.page = 0, None
        self.still = None

    async def open(self, url, width=1280, clock=True):
        """A 16:9 window, `width` wide as the page counts it."""
        self.scale = self._pixels / width
        context = await self._browser.new_context(viewport={"width": width, "height": width * 9 // 16},
                                                  device_scale_factor=self.scale, color_scheme="dark")
        self.page = await context.new_page()
        self.page.on("pageerror", lambda error: sys.exit(f"The page failed: {error}"))
        if clock:
            await self.page.clock.install(time=1797200405000)
            await self.page.clock.pause_at(1797200405000)
        await self.page.add_init_script(POINTER + COUNTER)
        await self.page.goto(url)

    async def heard(self, count):
        # Counted from outside, because the page's own timers stand still.
        for _ in range(500):
            await self.page.clock.run_for(1)
            if await self.page.evaluate("window.__heard") >= count:
                return
            await asyncio.sleep(0.004)
        sys.exit("The page stopped listening")

    async def snap(self, keep=False):
        path = self._folder / f"{self.frames:05}.png"
        await self.page.screenshot(path=path)
        if keep:
            self.still = path
        self.frames += 1

    async def step(self, keep=False):
        await self.page.clock.run_for(1000 // self._fps)
        await self.snap(keep)


# The demos. Each takes its frames, and marks one to keep as the still.

async def telemetry(camera, fps):
    import servers
    import telemetry as server
    sky = servers.Sky()
    runner = await servers.start(server.make_app(sky, from_phone=lambda request: False), PORT)
    try:
        await camera.open(f"http://localhost:{PORT}", width=1680)
        page, sent = camera.page, 0
        while not sky._pages:
            await asyncio.sleep(0.01)
        # Two minutes of history, so that the trends are full.
        for second in range(-122, 0):
            sky.send(second)
            sent += 1
            await camera.heard(sent)
            await page.clock.run_for(1000)
        target = await page.evaluate("""() => {
          const { x, y, width, height } = document.querySelector('#plot [data-id="GPS 13"]').getBoundingClientRect()
          return [x + width / 2, y + height / 2] }""")
        home, seconds = (1120, 800), 6.5
        for frame in range(round(seconds * fps)):
            now = frame / fps
            if frame % fps == 0:
                sky.send(now)
                sent += 1
                await camera.heard(sent)
            await page.mouse.move(*between(home, target, (now - 0.6) / 0.9) if now < 3.9 else between(target, home, (now - 3.9) / 0.9))
            if frame == round(2.0 * fps):
                await page.mouse.click(*target)
            if frame in (round(4.7 * fps), round(5.8 * fps)):
                await page.keyboard.press("h")
            if frame == round(4.3 * fps):
                await page.keyboard.press("Escape")
            await camera.step(keep=frame == round(3.2 * fps))
    finally:
        await runner.cleanup()


async def magscan(camera, fps):
    import scan
    import servers
    with tempfile.TemporaryDirectory() as folder:
        desk = scan.Desk(Path(folder))
        desk.play(scan.rest, 0, 1, 1.5)
        desk.scanner.command("tare")
        desk.play(scan.rest, 0, 1, 3)
        desk.play(scan.arrive, 0, 1, 2)
        desk.scanner.command("clear")
        page_server = scan.Page(desk)
        runner = await servers.start(page_server.app(), PORT)
        try:
            await camera.open(f"http://localhost:{PORT}")
            page, sent = camera.page, 0
            while not page_server.ready:
                await asyncio.sleep(0.01)

            async def tell(everything=False):
                nonlocal sent
                sent += await page_server.send(everything)
                await camera.heard(sent)

            async def look(yaw, pitch, zoom):
                await page.evaluate("([yaw, pitch, zoom]) => { Object.assign(view, { yaw, pitch, zoom }); dirty = true }", [yaw, pitch, zoom])
            await tell(everything=True)
            far, near = 1.1, 1.7
            start, sweeping, leaving, reading, turning, returning = (0.5, 0.35), 5.0, 0.6, 1.4, 4.0, 0.6
            await look(*start, far)
            await page.clock.run_for(1500)
            frames = round(sweeping * fps)
            for frame in range(frames):
                desk.play(scan.sweep, frame / frames, (frame + 1) / frames, scan.SWEEP / frames)
                await tell()
                await camera.step()
            frames = round(leaving * fps)
            for frame in range(frames):
                desk.play(scan.leave, frame / frames, (frame + 1) / frames, 2 / frames)
                await look(*start, far + (near - far) * glide(frame / frames))
                await tell()
                await camera.step()
            # The strongest cube, for the pointer to find.
            target = await page.evaluate("""() => {
              const best = [...cells.values()].reduce((a, b) => b[4] > a[4] ? b : a)
              return project(middle(best)).slice(0, 2) }""")
            away = (target[0] + 330, target[1] + 190)
            for frame in range(round(reading * fps)):
                now = frame / fps
                await page.mouse.move(*between(away, target, now / 0.7))
                await camera.step(keep=frame == round(reading * fps) - 1)
            await page.mouse.move(*away)
            await page.evaluate("document.getElementById('demo-pointer').remove()")
            frames = round(turning * fps)
            for frame in range(frames):
                part = frame / frames
                await look(start[0] + 2 * np.pi * glide(part), start[1] + 0.22 * np.sin(np.pi * part) ** 2,
                           near + (far - near) * glide(part * 2))
                await camera.step()
            # The phone goes back to where it began, so that the loop only clears the map.
            frames = round(returning * fps)
            for frame in range(frames):
                desk.play(scan.back, frame / frames, (frame + 1) / frames, 1 / frames)
                await tell()
                await camera.step()
        finally:
            await runner.cleanup()


class Footage:
    """Frames of a phone recording by their time, at the size the stage shows them."""

    def __init__(self, name, scale):
        film = FILMS / f"{name}.mp4"
        if not film.exists():
            sys.exit("No phone footage yet. Attach a phone and run `render_demos.py film`.")
        self.about, self._times, self._frames = json.loads(film.with_suffix(".json").read_text()), [], []
        video = cv2.VideoCapture(str(film))
        size = round(288 * scale), round(638 * scale)
        while True:
            good, frame = video.read()
            if not good:
                break
            self._times.append(video.get(cv2.CAP_PROP_POS_MSEC) / 1000)
            self._frames.append(cv2.imencode(".png", cv2.resize(frame, size, interpolation=cv2.INTER_AREA))[1])

    def at(self, time):
        """The newest frame by then, as an address for an image."""
        found = self._frames[max(0, bisect.bisect_right(self._times, time) - 1)]
        return "data:image/png;base64," + base64.b64encode(found).decode()

    def touch(self, time):
        for event in self.about["events"]:
            age = time - event["at"]
            if event["kind"] == "tap" and 0 <= age < 0.45:
                return {"x": event["x"] / 1080, "y": event["y"] / 2400, "size": 0.5 + 0.7 * age / 0.45, "seen": 1 - age / 0.45}
        return None


BLANK = "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", np.zeros((2, 2, 3), np.uint8))[1]).decode()


async def play(camera, fps, footage, timeline, seconds, lines, first_seen=0):
    """Show the recording beside a terminal. `timeline` pairs moments of the demo with moments of the recording."""
    shown, filmed = zip(*timeline)
    for frame in range(round(seconds * fps)):
        now = frame / fps
        time = float(np.interp(now, shown, filmed))
        seen = footage.at(time) if now >= first_seen else BLANK
        await camera.page.evaluate("show", {"lines": lines(now), "film": seen, "touch": footage.touch(time)})
        await camera.snap(keep=True)


async def agent(camera, fps):
    await camera.open((LAB / "scripts/demos/stage.html").as_uri(), clock=False)
    footage = Footage("agent", camera.scale)
    commands = [event for event in footage.about["events"] if event["kind"] == "command"]
    taps = [event["at"] for event in footage.about["events"] if event["kind"] == "tap"]
    opened = footage.about["cuts"][-1][1]
    launch = footage.about["cuts"][0][1]
    # When each command appears, then when its answer does.
    script = [1.3, 2.0, 2.7, 3.7, 4.9, 5.9, 8.1, 10.4, 11.6, 13.0, 14.4]
    answers = [0.35, 0.25, 0.6, 0.3, 0.45, 0.3, 0.45, 0.3, 0.3, 0.5, 1.5]
    timeline = [(0, launch), (4.0, launch), (script[5], taps[0] - 0.05), (script[7], taps[1] - 0.05), (script[8], taps[1] + 1.0),
                (script[8] + 0.3, opened + 0.05), (18, opened + 6)]

    def lines(now):
        found = [[["> Install VoiceTracer on my phone, try a recording, then open the receiver page and check it.", False]], []]
        for command, at, wait in zip(commands, script, answers):
            if now < at:
                break
            done = now >= at + wait
            found.append([["● " if done or now * 2 % 1 < 0.6 else "  ", not done], [command["shown"], False]])
            if done:
                found += [[["  " + line.strip(), True]] for line in command["printed"]]
        if now >= script[-1] + answers[-1] + 0.4:
            found += [[], [["● Both work. The recording started and stopped, and the page hears 30 satellites.", False]]]
        return found
    await play(camera, fps, footage, timeline, 18, lines, first_seen=4.0)


async def voicetracer(camera, fps):
    await camera.open((LAB / "scripts/demos/stage.html").as_uri(), clock=False)
    footage = Footage("voice", camera.scale)
    await camera.page.evaluate("document.body.className = 'phone-first'; document.getElementById('terminal').className = 'top'")
    start, stop = (event["at"] for event in footage.about["events"] if event["kind"] == "tap")
    hidden, shown = footage.about["cuts"][0]
    synced = next(event["at"] for event in footage.about["events"] if event["kind"] == "synced")
    moved = footage.about["log"].split(" ", 2)[2].strip()
    entry = footage.about["entry"].split("<details>")[0].strip().splitlines()
    timeline = [(0, start - 1), (1, start), (1.25, hidden - 0.02), (1.3, shown + 0.02), (4.3, shown + 3), (7.6, stop - 0.02),
                (8.6, stop + 1), (9.6, synced), (14.5, synced + 0.5)]

    def lines(now):
        found = [[["$ tail -f ~/Library/Logs/voice-journal.log", False]]]
        if now >= 9.4:
            found.append([[f"2026-12-13 14:20:21 {moved}", True]])
        if now >= 10.2:
            found.append([["2026-12-13 14:20:29 1 filed", True]])
        if now >= 10.9:
            found += [[], [[f"$ head -{len(entry)} ~/VoiceJournal/{footage.about['path']}", False]]]
        if now >= 11.2:
            found += [[[line, line.startswith(("---", *"abcdefghijklmnopqrstuvwxyz"))]] for line in entry]
        return found
    await play(camera, fps, footage, timeline, 14.5, lines)
    # A still has room for both ends of the story: the recording, and the entry it became.
    camera.still = camera.still.with_name("both.png")
    await camera.page.evaluate("show", {"lines": lines(14), "film": footage.at(stop - 5), "touch": None})
    await camera.page.screenshot(path=camera.still)


DEMOS = {
    "agent-control": (agent, 12.5, "Agent Control"),
    "telemetry": (telemetry, 20, "CmfTelemetry"),
    "voicetracer": (voicetracer, 20, "VoiceTracer"),
    "magscan": (magscan, 15, "CmfMag"),
}


def make_gif(frames, fps, colours, path):
    palette = frames / "palette.png"
    source = ["-framerate", str(fps), "-i", str(frames / "%05d.png")]
    for command in ([*source, "-vf", f"palettegen=max_colors={colours}:stats_mode=full:reserve_transparent=0", palette],
                    [*source, "-i", palette, "-lavfi", "paletteuse=dither=none:diff_mode=rectangle", "-loop", "0", path]):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, command)], check=True)


async def render(browser, name):
    act, fps, _ = DEMOS[name]
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        for part, pixels in (("gif", MOVING), ("still", SHARP)):
            (folder / part).mkdir()
            camera = Camera(browser, folder / part, pixels, fps)
            await act(camera, fps)
            if part == "gif":
                for colours in (64, 32, 16):
                    make_gif(folder / part, fps, colours, ASSETS / f"demo-{name}.gif")
                    if (size := (ASSETS / f"demo-{name}.gif").stat().st_size) <= MOST_BYTES:
                        break
                else:
                    sys.exit(f"demo-{name}.gif is {size / 1e6:.1f} MB. Take fewer frames.")
                print(f"demo-{name}.gif: {size / 1e6:.2f} MB, {camera.frames} frames, {colours} colours", flush=True)
            else:
                still = cv2.imread(str(camera.still))
                cv2.imwrite(str(ASSETS / f"still-{name}.png"), still, (cv2.IMWRITE_PNG_COMPRESSION, 9))


async def hero(browser):
    """The four stills in a square with a hairline between them, each under its name."""
    cells = "".join(f'<figure><figcaption>{title}</figcaption><img src="{(ASSETS / f"still-{name}.png").as_uri()}"></figure>'
                    for name, (_, _, title) in DEMOS.items())
    with tempfile.TemporaryDirectory() as folder:
        sheet = Path(folder) / "hero.html"
        sheet.write_text(f"""<!doctype html><meta charset="utf-8"><style>
            body {{ margin: 0; width: 1281px; display: grid; grid-template-columns: 640px 640px; gap: 1px; background: #222 }}
            figure {{ margin: 0; background: #000 }} img {{ display: block; width: 640px; height: 360px }}
            figcaption {{ padding: 14px 16px 2px; font: 12px/16px Menlo, monospace; color: #8c8c8c }}</style>{cells}""")
        page = await browser.new_page(viewport={"width": 1281, "height": 785}, device_scale_factor=2)
        await page.goto(sheet.as_uri())
        await page.screenshot(path=ASSETS / "hero-showcase.png")


async def render_all(names):
    async with async_playwright() as playwright:
        # The full browser, because the cut-down headless one picks other fonts.
        browser = await playwright.chromium.launch(channel="chromium")
        for name in names:
            await render(browser, name)
        if all((ASSETS / f"still-{name}.png").exists() for name in DEMOS):
            await hero(browser)
        await browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", metavar="name", help=f"film, or any of {', '.join(DEMOS)}")
    names = parser.parse_args().names
    if unknown := set(names) - {"film", *DEMOS}:
        parser.error(f"no demo called {', '.join(unknown)}")
    if "film" in names:
        import filming
        for film in filming.FILMS.values():
            film(filming.Phone(), FILMS)
        return
    ASSETS.mkdir(parents=True, exist_ok=True)
    asyncio.run(render_all(names or DEMOS))


if __name__ == "__main__":
    main()
