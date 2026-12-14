import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import phone

TLS = "adb-0012-abcdef._adb-tls-connect._tcp"


def devices(*rows):
    return "List of devices attached\n" + "".join(f"{s}\t{state}\n" for s, state in rows) + "\n"


class PickSerial(unittest.TestCase):
    def test_prefers_tls_entry_over_other_connections(self):
        out = devices(("192.168.1.5:37001", "device"), (TLS, "device"))
        self.assertEqual(phone.pick_serial(out), TLS)

    def test_skips_offline_tls_entry(self):
        out = devices((TLS, "offline"), ("192.168.1.5:37001", "device"))
        self.assertEqual(phone.pick_serial(out), "192.168.1.5:37001")

    def test_treats_mdns_duplicate_as_same_phone(self):
        duplicate = "adb-0012-abcdef (2)._adb-tls-connect._tcp"
        out = devices((TLS, "device"), (duplicate, "device"))
        self.assertEqual(phone.pick_serial(out), TLS)

    def test_refuses_to_guess_between_two_phones(self):
        out = devices((TLS, "device"), ("adb-9999-other._adb-tls-connect._tcp", "device"))
        with self.assertRaisesRegex(phone.PhoneError, "PHONE_SERIAL"):
            phone.pick_serial(out)

    def test_reports_when_nothing_is_attached(self):
        with self.assertRaisesRegex(phone.PhoneError, "No active device"):
            phone.pick_serial(devices())


def node(children="", **attrs):
    base = {"text": "", "resource-id": "", "class": "android.view.View", "content-desc": "",
            "clickable": "false", "scrollable": "false", "bounds": "[0,0][100,200]"}
    base.update({k.replace("_", "-"): v for k, v in attrs.items()})
    return "<node " + " ".join(f'{k}="{v}"' for k, v in base.items()) + f">{children}</node>"


def hierarchy(*nodes):
    return "<?xml version='1.0' encoding='UTF-8'?><hierarchy rotation=\"0\">" + "".join(nodes) + "</hierarchy>"


class ParseUi(unittest.TestCase):
    def test_drops_empty_containers_but_keeps_their_children(self):
        nodes = phone.parse_ui(hierarchy(node(node(text="Wi-Fi"))))
        self.assertEqual([n["text"] for n in nodes], ["Wi-Fi"])

    def test_keeps_each_kind_of_useful_node(self):
        nodes = phone.parse_ui(hierarchy(
            node(text="a"), node(content_desc="b"), node(clickable="true"), node(scrollable="true"), node()))
        self.assertEqual([n["index"] for n in nodes], [0, 1, 2, 3])

    def test_computes_center_and_short_id(self):
        [n] = phone.parse_ui(hierarchy(
            node(text="x", bounds="[100,200][300,600]", resource_id="com.app:id/title")))
        self.assertEqual((n["x"], n["y"], n["id"]), (200, 400, "title"))

    def test_drops_nodes_with_no_visible_area(self):
        self.assertEqual(phone.parse_ui(hierarchy(node(text="x", bounds="[0,50][0,50]"))), [])


class InputText(unittest.TestCase):
    def typed(self, text):
        """What `input text` would enter after the device shell and %s expansion."""
        result = ""
        for command in phone.input_text_commands(text):
            program, verb, arg = shlex.split(command)
            self.assertEqual((program, verb), ("input", "text"))
            result += arg.replace("%s", " ")
        return result

    def test_round_trips_shell_special_characters(self):
        text = """it's "quoted" & $HOME; `id` | a>b <c> (d) * ? \\ ~ # !"""
        self.assertEqual(self.typed(text), text)

    def test_round_trips_literal_percent_s(self):
        self.assertEqual(self.typed("100%sure %s"), "100%sure %s")

    def test_rejects_characters_input_cannot_send(self):
        for text in ("café", "a\nb", ""):
            with self.subTest(text=text), self.assertRaises(phone.PhoneError):
                phone.input_text_commands(text)


class ParseFocus(unittest.TestCase):
    APP = "  mFocusedApp=ActivityRecord{279 u0 com.android.settings/.Settings t101}\n"

    def test_reads_focused_activity(self):
        dump = "  mCurrentFocus=Window{b23 u0 com.android.settings/com.android.settings.Settings}\n" + self.APP
        self.assertEqual(phone.parse_focus(dump)["app"], "com.android.settings/com.android.settings.Settings")

    def test_names_overlay_and_falls_back_to_app_below(self):
        focus = phone.parse_focus("  mCurrentFocus=Window{b23 u0 NotificationShade}\n" + self.APP)
        self.assertEqual(focus, {"window": "NotificationShade", "app": "com.android.settings/.Settings"})

    def test_handles_no_focus(self):
        self.assertEqual(phone.parse_focus("  mCurrentFocus=null\n"), {"window": None, "app": None})


NOTIFICATIONS = """Current Notification Manager state:
  Notification List:
    NotificationRecord(0x0a1: pkg=com.example.mail user=UserHandle{0} id=1 tag=null importance=3 key=0|com.example.mail|1|null|10: Notification(channel=c))
      uid=10 userId=0
      extras={
          android.title=String (Hello (again))
          android.subText=null
          android.text=SpannableString (line one
line two)
          android.showWhen=Boolean (true)
      }
      stats=SingleNotificationStats{}
    NotificationRecord(0x0a2: pkg=com.example.sync user=UserHandle{0} id=2 tag=null importance=2 key=0|com.example.sync|2|null|11: Notification(channel=c))
      extras={
          android.title=null
      }

  Enqueued Notification List:
    NotificationRecord(0x0a3: pkg=com.example.pending user=UserHandle{0} id=3 tag=null importance=2 key=k: Notification(channel=c))
      extras={
          android.title=String (Not active yet)
      }
"""


class ParseNotifications(unittest.TestCase):
    def test_reads_active_records_only(self):
        self.assertEqual(phone.parse_notifications(NOTIFICATIONS), [
            {"package": "com.example.mail", "title": "Hello (again)", "text": "line one\nline two", "big_text": ""},
            {"package": "com.example.sync", "title": "", "text": "", "big_text": ""},
        ])

    def test_no_list_section_means_none_active(self):
        self.assertEqual(phone.parse_notifications("Current Notification Manager state:\n"), [])


BLOCKLIST = {"patterns": ["bank", "pay"], "packages": {"messaging": ["com.whatsapp", "org.telegram"]}}


def input_window(name, region, config="0x0", pid=1):
    return (f"      0: name=a1b2c3 {name}, id=1, displayId=0, inputConfig={config}, alpha=1, frame=[0,0][0,0], "
            f"touchableRegion={region}, ownerPid={pid}, ownerUid=1\n")


FULL = "[0,0][1080,2400]"


class FakePhone(phone.Phone):
    def __init__(self, window, last_ui, app="com.a/com.a.Main", force=False):
        blocklist = Path(last_ui).with_name("blocked.json")
        if not blocklist.exists():
            blocklist.write_text(json.dumps(BLOCKLIST))
        super().__init__(serial="fake", last_ui=last_ui, blocklist=blocklist, force_restricted=force)
        self.window = window
        self.app = app
        self.sent = []
        self.overlays = ""
        self.window_pid = 1
        self.looks = 0
        self.home = "com.nothing.launcher/.Home"
        self.wm_size = "Physical size: 1080x2400\n"

    def shell(self, command):
        if command.startswith("dumpsys window"):
            self.looks += 1
            return (f"  mCurrentFocus=Window{{b23 u0 {self.window}}}\n"
                    f"  mFocusedApp=ActivityRecord{{279 u0 {self.app} t1}}\n"
                    + self.overlays + input_window(self.window, FULL, pid=self.window_pid) + input_window(self.app, FULL))
        if command.startswith("pm list packages"):
            return "package:com.ubercab.eats\npackage:com.android.settings\npackage:com.whatsapp\n"
        if "category.HOME" in command:
            return f"priority=0 preferredOrder=0\n{self.home}\n"
        if command == "wm size":
            return self.wm_size
        if "uiautomator dump" in command:
            return "UI hierchary dumped to: /sdcard/ui.xml\n" + hierarchy(
                node(text="OK", bounds="[100,200][300,600]"))
        self.sent.append(command)
        return ""


class TapId(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.device = FakePhone("com.a/com.a.Main", Path(folder.name) / "ui.json")

    def test_taps_center_of_indexed_node_from_saved_dump(self):
        self.device.ui()
        self.device.tap_id(0)
        self.assertEqual(self.device.sent, ["input tap 200 400"])

    def test_refuses_when_screen_changed_since_dump(self):
        self.device.ui()
        self.device.window = "com.b/com.b.Other"
        with self.assertRaisesRegex(phone.PhoneError, "changed"):
            self.device.tap_id(0)
        self.assertEqual(self.device.sent, [])

    def test_explains_unknown_index(self):
        self.device.ui()
        with self.assertRaisesRegex(phone.PhoneError, "index 9"):
            self.device.tap_id(9)

    def test_explains_missing_dump(self):
        with self.assertRaisesRegex(phone.PhoneError, "Run `ui` first"):
            self.device.tap_id(0)


class TempFolder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.last_ui = Path(folder.name) / "ui.json"


class BlockReason(unittest.TestCase):
    def test_blocks_exact_name_prefix_and_pattern(self):
        for package in ("com.whatsapp", "org.telegram.messenger", "com.MyBank.app", "net.one97.paytm"):
            with self.subTest(package=package):
                self.assertTrue(phone.block_reason(package, BLOCKLIST))

    def test_allows_unrelated_and_merely_similar_names(self):
        for package in ("com.android.settings", "com.whatsappy", "Draziw.Button.Mines"):
            with self.subTest(package=package):
                self.assertIsNone(phone.block_reason(package, BLOCKLIST))


ACTIONS = {
    "tap": lambda d: d.tap(1, 2),
    "long_press": lambda d: d.long_press(1, 2),
    "type": lambda d: d.type("hi"),
    "swipe": lambda d: d.swipe("up"),
    "enter": lambda d: d.key("enter"),
}


class Guard(TempFolder):
    def assert_refused(self, device, action, message="Refused"):
        with self.assertRaisesRegex(phone.PhoneError, message):
            action(device)
        self.assertEqual(device.sent, [])

    def test_open_refuses_blocked_package(self):
        self.assert_refused(FakePhone("com.a/.Main", self.last_ui), lambda d: d.open("com.whatsapp"))

    def test_input_refused_while_blocked_app_is_in_front(self):
        for name, action in ACTIONS.items():
            with self.subTest(action=name):
                self.assert_refused(FakePhone("com.whatsapp/.Home", self.last_ui), action)

    def test_tap_id_refused_while_blocked_app_is_in_front(self):
        device = FakePhone("com.whatsapp/.Home", self.last_ui)
        device.ui()
        self.assert_refused(device, lambda d: d.tap_id(0))

    def test_input_refused_when_popup_covers_blocked_app(self):
        device = FakePhone("PopupWindow:12", self.last_ui, app="com.whatsapp/.Home")
        self.assert_refused(device, ACTIONS["tap"])

    def test_input_allowed_in_a_popup_of_the_app_in_front(self):
        for name, action in ACTIONS.items():
            with self.subTest(action=name):
                device = FakePhone("PopupWindow:12", self.last_ui)
                action(device)
                self.assertEqual(len(device.sent), 1)

    def test_input_refused_while_the_notification_shade_is_over_an_allowed_app(self):
        for name, action in ACTIONS.items():
            with self.subTest(action=name):
                device = FakePhone("NotificationShade", self.last_ui)
                device.window_pid = 2
                self.assert_refused(device, action, "NotificationShade")

    def test_keyboard_refused_while_it_types_into_the_notification_shade(self):
        device = FakePhone("NotificationShade", self.last_ui)
        device.window_pid = 2
        device.overlays = input_window("InputMethod", FULL, pid=3)
        self.assert_refused(device, ACTIONS["tap"], "NotificationShade")

    def test_input_refused_when_foreground_is_unknown(self):
        device = FakePhone("", self.last_ui, app="")
        self.assert_refused(device, ACTIONS["tap"])

    def test_input_refused_when_blocklist_is_missing(self):
        device = FakePhone("com.a/.Main", self.last_ui)
        device.blocklist.unlink()
        with self.assertRaisesRegex(phone.PhoneError, "scan-blocked"):
            device.tap(1, 2)
        self.assertEqual(device.sent, [])

    def test_can_always_leave_a_blocked_app(self):
        device = FakePhone("com.whatsapp/.Home", self.last_ui)
        device.key("home")
        self.assertEqual(device.sent, ["input keyevent 3"])

    def test_input_allowed_in_other_apps(self):
        device = FakePhone("com.a/.Main", self.last_ui)
        for action in ACTIONS.values():
            action(device)
        self.assertEqual(len(device.sent), len(ACTIONS))

    def test_force_overrides(self):
        device = FakePhone("com.whatsapp/.Home", self.last_ui, force=True)
        device.tap(1, 2)
        device.open("com.whatsapp")
        self.assertEqual(len(device.sent), 2)


class TouchTarget(unittest.TestCase):
    def test_finds_topmost_window_that_accepts_the_touch(self):
        dump = (input_window("[Gesture Monitor] swipe-up", "[-10800,-24000][10800,24000]", "TRUSTED_OVERLAY | SPY")
                + input_window("StatusBar", FULL, "NOT_VISIBLE | NOT_FOCUSABLE")
                + input_window("Hint", FULL, "NOT_TOUCHABLE")
                + input_window("GAME_ENTRY", "[0,300][67,548]", "NOT_FOCUSABLE")
                + input_window("Embedded", "<empty>")
                + input_window("com.a/com.a.Main", FULL))
        self.assertEqual(phone.touch_target(dump, 50, 417), "GAME_ENTRY")
        self.assertEqual(phone.touch_target(dump, 78, 417), "com.a/com.a.Main")
        self.assertIsNone(phone.touch_target(dump, 5000, 417))


class Overlays(TempFolder):
    def test_refuses_tap_that_an_overlay_would_receive(self):
        device = FakePhone("com.a/com.a.Main", self.last_ui)
        device.overlays = input_window("GAME_PANEL", "[0,300][1080,1148]")
        with self.assertRaisesRegex(phone.PhoneError, "GAME_PANEL"):
            device.tap(500, 500)
        device.tap(500, 2000)
        self.assertEqual(device.sent, ["input tap 500 2000"])

    def test_refuses_tap_on_a_blocked_app_beside_the_focused_one(self):
        device = FakePhone("com.a/com.a.Main", self.last_ui)
        device.overlays = input_window("com.whatsapp/com.whatsapp.Home", "[0,0][1080,1200]")
        with self.assertRaisesRegex(phone.PhoneError, "com.whatsapp is restricted"):
            device.tap(500, 500)

    def test_burst_checks_every_point_in_one_look_and_sends_all_or_nothing(self):
        device = FakePhone("com.a/com.a.Main", self.last_ui)
        device.overlays = input_window("GAME_PANEL", "[0,300][1080,1148]")
        with self.assertRaisesRegex(phone.PhoneError, "GAME_PANEL"):
            device.tap_burst([(500, 2000), (500, 500)])
        self.assertEqual((device.sent, device.looks), ([], 1))
        device.tap_burst([(500, 2000), (600, 2000)])
        self.assertEqual(device.sent, ["input tap 500 2000; input tap 600 2000"])

    def test_burst_refused_on_the_home_screen(self):
        device = FakePhone("com.nothing.launcher/.Home", self.last_ui, app="com.nothing.launcher/.Home")
        with self.assertRaisesRegex(phone.PhoneError, "one at a time"):
            device.tap_burst([(1, 2), (3, 4)])

    def test_allows_the_keyboard(self):
        device = FakePhone("com.a/com.a.Main", self.last_ui)
        device.overlays = input_window("InputMethod", "[0,1500][1080,2400]")
        device.tap(500, 2000)
        self.assertEqual(len(device.sent), 1)


LAUNCHER_DUMP = """
}) targetComponent=ComponentInfo{com.whatsapp/com.whatsapp.Main} screen=0 user=UserHandle{0} title=WhatsApp isPrivateApp=false
}) targetComponent=ComponentInfo{com.chess/com.chess.Home} screen=0 user=UserHandle{0} title=Chess isPrivateApp=false
       title="My Bank" bitmapIcon=android.graphics.Bitmap@7a componentName=com.mybank.app
"""


class LauncherPhone(FakePhone):
    """Home screen with one 100x100 icon per label, left to right."""

    def __init__(self, last_ui, *labels, dump=LAUNCHER_DUMP, force=False):
        super().__init__("com.nothing.launcher/.Home", last_ui, app="com.nothing.launcher/.Home", force=force)
        self.screen_xml = hierarchy(*(
            node(content_desc=label, clickable="true", bounds=f"[{i * 100},0][{i * 100 + 100},100]")
            for i, label in enumerate(labels)))
        self.dump = dump

    def shell(self, command):
        if command.startswith("dumpsys activity"):
            return self.dump
        if "uiautomator dump" in command:
            return self.screen_xml
        return super().shell(command)


class LauncherIcons(TempFolder):
    def assert_refused(self, device, action, message="Refused"):
        with self.assertRaisesRegex(phone.PhoneError, message):
            action(device)
        self.assertEqual(device.sent, [])

    def test_reads_titles_from_home_screen_and_app_drawer(self):
        self.assertEqual(phone.parse_launcher_titles(LAUNCHER_DUMP),
                         {("WhatsApp", "com.whatsapp"), ("Chess", "com.chess"), ("My Bank", "com.mybank.app")})

    def test_refuses_blocked_icon_but_allows_its_neighbour(self):
        device = LauncherPhone(self.last_ui, "WhatsApp", "Chess")
        self.assert_refused(device, lambda d: d.tap(50, 50), "com.whatsapp")
        device.tap(150, 50)
        self.assertEqual(device.sent, ["input tap 150 50"])

    def test_refuses_blocked_icon_by_index_and_long_press(self):
        device = LauncherPhone(self.last_ui, "My Bank")
        device.ui()
        self.assert_refused(device, lambda d: d.tap_id(0))
        self.assert_refused(device, lambda d: d.long_press(50, 50))

    def test_refuses_icon_with_notification_badge(self):
        self.assert_refused(LauncherPhone(self.last_ui, "WhatsApp, 3 notifications"), lambda d: d.tap(50, 50))

    def test_refuses_card_whose_label_is_elsewhere_inside_it(self):
        device = LauncherPhone(self.last_ui)
        device.screen_xml = hierarchy(node(
            node(text="WhatsApp", bounds="[0,0][100,20]"), clickable="true", bounds="[0,0][500,900]"))
        self.assert_refused(device, lambda d: d.tap(250, 600))

    def test_refuses_unlabelled_button(self):
        self.assert_refused(LauncherPhone(self.last_ui, ""), lambda d: d.tap(50, 50), "cannot tell")

    def test_refuses_when_launcher_titles_are_unreadable(self):
        self.assert_refused(LauncherPhone(self.last_ui, "Chess", dump=""), lambda d: d.tap(50, 50), "cannot tell")

    def test_refuses_enter_which_launches_the_top_search_result(self):
        self.assert_refused(LauncherPhone(self.last_ui, "Chess"), lambda d: d.key("enter"))

    def test_guards_whichever_launcher_the_phone_uses(self):
        device = LauncherPhone(self.last_ui, "WhatsApp")
        device.window = device.app = device.home = "com.google.android.apps.nexuslauncher/.NexusLauncherActivity"
        self.assert_refused(device, lambda d: d.tap(50, 50), "com.whatsapp")

    def test_refuses_when_the_launcher_cannot_be_told(self):
        device = LauncherPhone(self.last_ui, "Chess")
        device.home = "No activity found"
        self.assert_refused(device, lambda d: d.tap(50, 50), "home screen")

    def test_force_overrides(self):
        device = LauncherPhone(self.last_ui, "WhatsApp", force=True)
        device.tap(50, 50)
        self.assertEqual(device.sent, ["input tap 50 50"])


class Swipes(TempFolder):
    def test_fits_the_screen(self):
        device = FakePhone("com.a/.Main", self.last_ui)
        device.swipe("up")
        device.wm_size = "Physical size: 1440x3120\nOverride size: 720x1560\n"
        device._size = None
        device.swipe("left")
        self.assertEqual(device.sent, ["input swipe 540 1700 540 700 300", "input swipe 587 780 133 780 300"])


class ScanBlocked(TempFolder):
    def test_adds_installed_matches_and_keeps_existing_entries(self):
        device = FakePhone("com.a/.Main", self.last_ui)
        self.assertEqual(device.scan_blocked(), ["com.ubercab.eats"])
        saved = json.loads(device.blocklist.read_text())
        self.assertEqual(saved["packages"]["food_delivery"], ["com.ubercab.eats"])
        self.assertEqual(saved["packages"]["messaging"], ["com.whatsapp", "org.telegram"])

    def test_creates_the_file_when_missing(self):
        device = FakePhone("com.a/.Main", self.last_ui)
        device.blocklist.unlink()
        self.assertEqual(device.scan_blocked(), ["com.ubercab.eats", "com.whatsapp"])


class OpenApp(TempFolder):
    def test_rejects_anything_that_is_not_a_package_name(self):
        device = FakePhone("com.a/com.a.Main", self.last_ui)
        with self.assertRaises(phone.PhoneError):
            device.open("com.a; reboot")
        self.assertEqual(device.sent, [])


class OpenCommand(unittest.TestCase):
    def launch(self, rotation, monkey_exit=0):
        """Run the device command in a local shell where monkey enables auto-rotate, as the real one does."""
        with tempfile.TemporaryDirectory() as folder:
            setting = Path(folder) / "rotation"
            setting.write_text(rotation)
            stubs = (f'settings() {{ if [ "$1" = get ]; then cat {setting}; else printf %s "$4" > {setting}; fi; }}\n'
                     f"monkey() {{ printf 1 > {setting}; return {monkey_exit}; }}\n")
            result = subprocess.run(["sh", "-c", stubs + phone.open_command("com.a")], capture_output=True)
            return setting.read_text(), result.returncode

    def test_keeps_auto_rotate_off(self):
        self.assertEqual(self.launch("0"), ("0", 0))

    def test_keeps_auto_rotate_on(self):
        self.assertEqual(self.launch("1"), ("1", 0))

    def test_still_reports_launch_failure(self):
        self.assertEqual(self.launch("0", monkey_exit=252), ("0", 252))


class CommandLine(unittest.TestCase):
    def test_refusal_tells_a_person_about_the_override(self):
        with mock.patch.object(sys, "argv", ["phone.py", "open", "com.whatsapp"]), \
                mock.patch.dict(os.environ, {"PHONE_SERIAL": "fake"}), \
                self.assertRaisesRegex(SystemExit, "restricted.*--force-restricted"):
            phone.main()


if __name__ == "__main__":
    unittest.main()
