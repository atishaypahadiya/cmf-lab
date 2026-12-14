import contextlib
import io
import time
import unittest
from unittest import mock

import mcp_server
import otp_watcher
from phone import PhoneError

SMS = "Your TestCo login code is 482913. Valid for 10 minutes."


def note(text="", title="AD-TESTCO", big_text="", package="com.example.sms"):
    return {"package": package, "title": title, "text": text, "big_text": big_text}


class FindCode(unittest.TestCase):
    def test_finds_the_code(self):
        for text, code in {
            SMS: "482913",
            "123456 is your OTP for Rs 5000 at SHOP, card ending 4321. Do not share.": "123456",
            "OTP for txn 88776655 of INR 2,499.00 is 1234": "1234",
            "Use OTP:7788 to sign in": "7788",
            "G-654321 is your Google verification code.": "654321",
            "Your WhatsApp code: 123-456": "123456",
            "Your verification code is 123 456.": "123456",
            "<#> 4821 is your Uber code. Never share it.": "4821",
            "One-time password 12345678 expires at 10:30 on 12-12-2026": "12345678",
            "Your OTP is 482913\n@example.com #482913": "482913",
        }.items():
            with self.subTest(text):
                self.assertEqual(otp_watcher.find_code(text), code)

    def test_ignores_other_numbers(self):
        for text in (
            "Rs 5000 debited from a/c XX4321. Avl bal 45210. Never share your OTP.",
            "Use code 2024 for 50% off",
            "Your promo code is 2024, enjoy the discount",
            "Your order 123456 has shipped",
            "Call 9876543210 to complete verification",
            "Your OTP is 123",
            "Your OTP is 123456789",
            "See you at 1030",
            "",
        ):
            with self.subTest(text):
                self.assertIsNone(otp_watcher.find_code(text))


class FakeClipboard:
    def __init__(self, text="mine"):
        self.text = text

    def read(self):
        return self.text

    def write(self, text):
        self.text = text


class WatcherCase(unittest.TestCase):
    def watcher(self, clear_after=60):
        self.clipboard, self.alerts = FakeClipboard(), []
        watcher = otp_watcher.Watcher(self.clipboard, self.alerts.append, clear_after)
        self.addCleanup(watcher.clear)
        watcher.check([])
        return watcher


class Watching(WatcherCase):
    def test_copies_a_new_code_and_names_the_sender(self):
        self.watcher().check([note(SMS)])
        self.assertEqual((self.clipboard.text, self.alerts), ("482913", ["AD-TESTCO"]))

    def test_reads_the_expanded_text(self):
        self.watcher().check([note("Sign in", big_text="Your verification code is 5566")])
        self.assertEqual(self.clipboard.text, "5566")

    def test_ignores_codes_that_were_there_before_it_started(self):
        clipboard = FakeClipboard()
        otp_watcher.Watcher(clipboard, self.fail).check([note(SMS)])
        self.assertEqual(clipboard.text, "mine")

    def test_copies_once_even_when_two_apps_show_the_same_message(self):
        watcher = self.watcher()
        watcher.check([note(SMS)])
        watcher.check([note(SMS), note(SMS, package="com.example.callerid")])
        self.assertEqual(self.alerts, ["AD-TESTCO"])

    def test_copies_again_when_a_dismissed_code_is_resent(self):
        watcher = self.watcher()
        for notes in ([note(SMS)], [], [note(SMS)]):
            watcher.check(notes)
        self.assertEqual(len(self.alerts), 2)

    def test_alert_never_contains_the_code(self):
        for title, text in (("482913 is your OTP", ""), ("482 913", "is your OTP")):
            with self.subTest(title):
                self.watcher().check([note(text, title=title)])
                self.assertEqual((self.clipboard.text, self.alerts), ("482913", ["com.example.sms"]))


class Clearing(WatcherCase):
    def test_clears_an_untouched_code_when_time_is_up(self):
        self.watcher(clear_after=0.05).check([note(SMS)])
        time.sleep(0.2)
        self.assertEqual(self.clipboard.text, "")

    def test_leaves_anything_copied_since(self):
        self.watcher(clear_after=0.05).check([note(SMS)])
        self.clipboard.write("my own text")
        time.sleep(0.2)
        self.assertEqual(self.clipboard.text, "my own text")

    def test_a_second_code_gets_its_full_time(self):
        watcher = self.watcher(clear_after=0.3)
        watcher.check([note(SMS)])
        time.sleep(0.2)
        watcher.check([note("Your OTP is 7788")])
        time.sleep(0.2)
        self.assertEqual(self.clipboard.text, "7788")
        time.sleep(0.2)
        self.assertEqual(self.clipboard.text, "")


class Running(WatcherCase):
    def run_with(self, *polls):
        """Run until the polls are used up, then stop it the way Ctrl-C does. Returns everything printed."""
        polls = iter(polls)

        def connect():
            def read():
                result = next(polls, KeyboardInterrupt())
                if isinstance(result, BaseException):
                    raise result
                return result
            return read

        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), self.assertRaises(KeyboardInterrupt):
            otp_watcher.run(self.watcher(), connect, interval=0)
        return out.getvalue()

    def test_survives_a_lost_phone(self):
        self.run_with(PhoneError("gone"), [note(SMS)])
        self.assertEqual(self.alerts, ["AD-TESTCO"])

    def test_ignores_codes_that_arrived_during_a_long_absence(self):
        with mock.patch.object(otp_watcher, "STALE_AFTER", -1):
            self.run_with([], PhoneError("gone"), [note(SMS)])
        self.assertEqual(self.alerts, [])

    def test_prints_neither_codes_nor_messages(self):
        # A dropped connection can leave half a dump, texts included, in the error.
        printed = self.run_with([note(SMS)], PhoneError(f"adb failed: {SMS}"))
        for secret in ("482913", "TestCo", "login code"):
            self.assertNotIn(secret, printed)

    def test_removes_the_code_when_stopped(self):
        self.run_with([note(SMS)])
        self.assertEqual(self.clipboard.text, "")


class Isolation(unittest.TestCase):
    def test_mcp_server_offers_no_notification_tool(self):
        self.assertFalse([name for name in mcp_server.TOOLS if "notif" in name or "otp" in name])
        self.assertFalse(hasattr(mcp_server, "otp_watcher"))


if __name__ == "__main__":
    unittest.main()
