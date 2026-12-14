"""The real dashboards, served to the demos with made-up data in place of the phone."""

import asyncio
import contextlib
import json
import sys
import threading
from pathlib import Path

from aiohttp import web

LAB = Path(__file__).resolve().parent.parent.parent
sys.path[:0] = [str(LAB), str(LAB / "telemetry")]

import core
import feeds
import telemetry


class Sky:
    """Takes the place of the link to the phone. Packets go through the same checks and catalogue as real ones."""

    def __init__(self):
        self._pages = set()

    def message(self, seconds):
        return telemetry.describe(core.parse_packet(json.dumps(feeds.packet(seconds))), feeds.jitter(seconds))

    @contextlib.asynccontextmanager
    async def subscribe(self):
        page = asyncio.Queue()
        self._pages.add(page)
        try:
            yield page
        finally:
            self._pages.discard(page)

    def send(self, seconds):
        for page in self._pages:
            page.put_nowait(self.message(seconds))

    async def close(self):
        pass


async def start(app, port):
    runner = web.AppRunner(app, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner


@contextlib.contextmanager
def live_sky(port):
    """The telemetry server in real time, for a phone to open."""
    loop, sky = asyncio.new_event_loop(), Sky()

    async def serve():
        # Through adb's tunnel the phone looks like any other visitor, and this data is nobody's.
        await start(telemetry.make_app(sky, from_phone=lambda request: False), port)
        for second in range(3600):
            sky.send(second)
            await asyncio.sleep(1)

    def run():
        with contextlib.suppress(asyncio.CancelledError):
            loop.run_until_complete(serve())
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    yield
    loop.call_soon_threadsafe(lambda: [task.cancel() for task in asyncio.all_tasks(loop)])
