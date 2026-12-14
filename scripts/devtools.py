#!/usr/bin/env python3
"""Ask the page your phone's Chrome has open from this Mac, over adb. It reaches only pages on the phone's localhost.

    devtools.py 8789/phone "document.title"
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lab
from phone import Phone, PhoneError

PORT = 9333


def ours(tabs, page):
    """The newest tab showing http://localhost:<page>. Every other tab is somebody's private browsing."""
    port, _, path = page.partition("/")
    for tab in tabs:
        at = urlsplit(tab.get("url", ""))
        if tab.get("type") == "page" and lab.own_address(at.netloc, port) and at.path == f"/{path}":
            return tab
    raise PhoneError(f"Chrome on the phone has no tab open at localhost:{page}")


async def ask(phone, page, script=None, close=False):
    phone._run("-s", phone.serial, "forward", f"tcp:{PORT}", "localabstract:chrome_devtools_remote")
    try:
        async with ClientSession() as session:
            async with session.get(f"http://localhost:{PORT}/json") as reply:
                tab = ours(await reply.json(content_type=None), page)
            if close:
                await (await session.get(f"http://localhost:{PORT}/json/close/{tab['id']}")).read()
                return None
            async with session.ws_connect(f"ws://localhost:{PORT}/devtools/page/{tab['id']}") as socket:
                await socket.send_json({"id": 1, "method": "Runtime.evaluate",
                                        "params": {"expression": script, "returnByValue": True, "awaitPromise": True}})
                while (answer := json.loads((await socket.receive()).data)).get("id") != 1:
                    pass
                if failed := answer["result"].get("exceptionDetails"):
                    raise PhoneError(failed.get("exception", {}).get("description") or failed["text"])
                return answer["result"]["result"].get("value")
    except ClientError as error:
        raise PhoneError(f"Chrome on the phone is not answering ({error}). Open Chrome and turn USB debugging on.")
    finally:
        phone._run("-s", phone.serial, "forward", "--remove", f"tcp:{PORT}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("page", help="port and path, such as 8789/phone")
    parser.add_argument("script", help="JavaScript whose value to print")
    options = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(ask(Phone(), options.page, options.script)), ensure_ascii=False))
    except PhoneError as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
