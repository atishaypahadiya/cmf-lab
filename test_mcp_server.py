import base64
import io
import json
import tempfile
import unittest
from pathlib import Path

import mcp_server
import phone
from phone import PhoneError


class FakePhone:
    def __init__(self):
        self.calls = []

    def ui(self):
        return [{"index": 0, "x": 5, "y": 6, "text": "Wi-Fi", "desc": "", "id": "title", "class": "TextView",
                 "clickable": True, "scrollable": False}]

    def tap(self, x, y):
        self.calls.append((x, y))

    def open(self, package):
        raise PhoneError(f"Refused: {package} is restricted")

    def small_screenshot(self):
        return b"jpeg bytes"


class Server(unittest.TestCase):
    def setUp(self):
        self.phone = FakePhone()
        self.server = mcp_server.Server(lambda: self.phone)

    def request(self, method, **params):
        return self.server.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})

    def call(self, name, **arguments):
        return self.request("tools/call", name=name, arguments=arguments)["result"]

    def test_handshake_accepts_the_client_version(self):
        result = self.request("initialize", protocolVersion="2025-03-26", capabilities={}, clientInfo={})["result"]
        self.assertEqual(result["protocolVersion"], "2025-03-26")
        self.assertIn("tools", result["capabilities"])

    def test_ignores_notifications(self):
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_offers_no_way_around_the_blocklist(self):
        tools = json.dumps(self.request("tools/list")["result"])
        self.assertNotIn("force", tools)
        self.assertTrue(self.call("phone_open", package="com.whatsapp", force_restricted=True)["isError"])

    def test_real_refusals_do_not_mention_the_override(self):
        with tempfile.TemporaryDirectory() as folder:
            real = phone.Phone(serial="fake", last_ui=Path(folder) / "ui.json")
            server = mcp_server.Server(lambda: real)
            result = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": "phone_open", "arguments": {"package": "com.whatsapp"}}})["result"]
        self.assertTrue(result["isError"])
        self.assertIn("restricted", result["content"][0]["text"])
        self.assertNotIn("force", result["content"][0]["text"])

    def test_passes_refusals_back_as_tool_errors(self):
        result = self.call("phone_open", package="com.whatsapp")
        self.assertTrue(result["isError"])
        self.assertIn("restricted", result["content"][0]["text"])

    def test_taps(self):
        self.assertFalse(self.call("phone_tap", x=3, y=4).get("isError"))
        self.assertEqual(self.phone.calls, [(3, 4)])

    def test_rejects_missing_and_mistyped_arguments(self):
        for arguments in ({"x": 3}, {"x": "3", "y": 4}, {"x": True, "y": 4}):
            with self.subTest(arguments):
                self.assertTrue(self.call("phone_tap", **arguments)["isError"])
        self.assertEqual(self.phone.calls, [])

    def test_returns_ui_as_text_and_screenshot_as_image(self):
        self.assertIn('"Wi-Fi"', self.call("phone_ui")["content"][0]["text"])
        image = self.call("phone_screenshot")["content"][0]
        self.assertEqual((image["type"], base64.b64decode(image["data"])), ("image", b"jpeg bytes"))

    def test_reports_unknown_methods_and_tools(self):
        self.assertEqual(self.request("nope")["error"]["code"], -32601)
        self.assertEqual(self.request("tools/call", name="nope", arguments={})["error"]["code"], -32602)

    def test_survives_bad_input_lines(self):
        out = io.StringIO()
        mcp_server.serve(self.server, io.StringIO('not json\n[]\n{"jsonrpc":"2.0","id":7,"method":"ping"}\n'), out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([reply.get("id") for reply in replies], [None, None, 7])


if __name__ == "__main__":
    unittest.main()
