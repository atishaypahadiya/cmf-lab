import plistlib
import subprocess
import unittest
from pathlib import Path

import cmf_keeper
import mcp_server

NAME = "adb-123ABC-xyz"
SERIAL = f"{NAME}._adb-tls-connect._tcp"
OTHER = "adb-999ZZZ-abc"


class FakeAdb:
    """An adb with one phone that can be announced on the network, connectable, or neither."""

    def __init__(self):
        self.devices, self.services = {}, [NAME]
        self.reachable = True
        self.tunnel = False
        self.hung = False
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if self.hung and args != ("kill-server",):
            raise subprocess.TimeoutExpired("adb", 10)
        match args:
            case ("devices",):
                return "List of devices attached\n" + "".join(f"{k}\t{v}\n" for k, v in self.devices.items()) + "\n"
            case ("mdns", "services"):
                return "List of discovered mdns services\n" + "".join(
                    f"{name}\t_adb-tls-connect._tcp\t10.0.0.9:4{n}000\n" for n, name in enumerate(self.services))
            case ("connect", target):
                if not self.reachable:
                    return f"failed to connect to {target}"
                self.devices[target] = "device"
                return f"connected to {target}"
            case ("disconnect", target):
                self.devices.pop(target, None)
                self.tunnel = False
            case ("-s", _, "reverse", "--list"):
                return "host-1 tcp:8787 tcp:8787\n" if self.tunnel else "\n"
            case ("-s", _, "reverse", *_):
                self.tunnel = True
        return ""

    def sent(self, command):
        return [call for call in self.calls if command in call]


class FakeChild:
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


class KeeperCase(unittest.TestCase):
    def setUp(self):
        self.adb, self.now, self.started, self.lines = FakeAdb(), 1000.0, [], []
        self.pulls = []
        self.keeper = cmf_keeper.Keeper("123ABC", self.adb, self.start, lambda: self.now, self.lines.append,
                                        pull=lambda: self.pulls.append(self.now), sync=FakeChild)

    def start(self, name):
        self.started.append((name, FakeChild()))
        return self.started[-1][1]

    def steps(self, count, seconds=3):
        for _ in range(count):
            self.keeper.step()
            self.now += seconds


class Connecting(KeeperCase):
    def test_connects_an_announced_phone_and_opens_the_tunnel(self):
        self.steps(1)
        self.assertEqual(self.adb.devices, {SERIAL: "device"})
        self.assertTrue(self.adb.tunnel)

    def test_leaves_a_healthy_connection_alone(self):
        self.steps(5)
        self.assertEqual(len(self.adb.sent("connect")), 1)
        self.assertEqual(len(self.adb.sent(f"tcp:{cmf_keeper.PORT}")), 1)

    def test_recovers_after_the_phone_returns_on_another_network(self):
        self.steps(1)
        self.adb.devices, self.adb.services, self.adb.tunnel = {}, [], False
        self.steps(3)
        self.adb.services = [NAME]
        self.steps(1)
        self.assertEqual((self.adb.devices, self.adb.tunnel), ({SERIAL: "device"}, True))

    def test_replaces_an_offline_entry(self):
        self.adb.devices = {SERIAL: "offline"}
        self.steps(1)
        self.assertIn(("disconnect", SERIAL), self.adb.calls)
        self.assertEqual(self.adb.devices, {SERIAL: "device"})

    def test_clears_an_offline_duplicate_beside_a_working_connection(self):
        duplicate = f"{NAME} (2)._adb-tls-connect._tcp"
        self.adb.devices = {SERIAL: "device", duplicate: "offline"}
        self.steps(1)
        self.assertEqual(self.adb.devices, {SERIAL: "device"})

    def test_ignores_every_other_device(self):
        self.adb.services = [OTHER]
        self.adb.devices = {"emulator-5554": "offline", f"{OTHER}._adb-tls-connect._tcp": "device"}
        self.steps(40)
        self.assertEqual(self.adb.sent("connect") + self.adb.sent("disconnect") + self.adb.sent("kill-server"), [])

    def test_reports_a_failure_once(self):
        self.adb.reachable = False
        self.steps(10)
        self.assertEqual(len([line for line in self.lines if "failed" in line]), 1)


class RestartingAdb(KeeperCase):
    def test_restarts_adb_when_it_stops_hearing_the_network(self):
        self.adb.services = []
        self.steps(10)
        self.assertEqual(self.adb.sent("kill-server"), [])
        self.steps(30)
        self.assertEqual(len(self.adb.sent("kill-server")), 1)

    def test_never_restarts_adb_under_another_device(self):
        self.adb.services, self.adb.devices = [], {"emulator-5554": "device"}
        self.steps(60)
        self.assertEqual(self.adb.sent("kill-server"), [])

    def test_restarts_a_hung_adb(self):
        self.adb.hung = True
        self.steps(3)
        self.assertEqual(len(self.adb.sent("kill-server")), 1)


class Children(KeeperCase):
    def names(self):
        return [name for name, _ in self.started]

    def test_starts_both_once_the_phone_is_online(self):
        self.adb.services = []
        self.steps(2)
        self.assertEqual(self.names(), [])
        self.adb.services = [NAME]
        self.steps(5)
        self.assertEqual(self.names(), ["macropad", "otp_watcher"])

    def test_restarts_one_that_died_without_a_tight_loop(self):
        self.steps(5)
        self.started[0][1].code = 1
        self.steps(1)
        self.assertEqual(self.names(), ["macropad", "otp_watcher", "macropad"])
        self.started[2][1].code = 1
        self.steps(2)
        self.assertEqual(len(self.started), 3)
        self.steps(3)
        self.assertEqual(len(self.started), 4)

    def test_keeps_them_while_the_phone_is_away(self):
        self.steps(1)
        self.adb.devices, self.adb.services = {}, []
        self.steps(5)
        self.assertEqual(self.names(), ["macropad", "otp_watcher"])


class Stamps(KeeperCase):
    def test_collects_once_each_time_the_phone_returns(self):
        self.steps(5)
        self.assertEqual(len(self.pulls), 1)
        self.adb.devices, self.adb.services = {}, []
        self.steps(3)
        self.adb.services = [NAME]
        self.steps(5)
        self.assertEqual(len(self.pulls), 2)

    def test_not_while_the_phone_is_away(self):
        self.adb.services = []
        self.steps(5)
        self.assertEqual(self.pulls, [])


class VoiceJournal(KeeperCase):
    def setUp(self):
        super().setUp()
        self.syncs = []
        self.keeper = cmf_keeper.Keeper("123ABC", adb=self.adb, start=lambda name: FakeChild(), log=lambda text: None,
                                        clock=lambda: self.now, pull=lambda: None, sync=self.sync)

    def sync(self):
        self.syncs.append(FakeChild())
        return self.syncs[-1]

    def test_collects_on_every_connection_and_now_and_then_while_connected(self):
        self.keeper.step()
        self.assertEqual(len(self.syncs), 1)
        self.syncs[0].code = 0
        self.now += cmf_keeper.SYNC_EVERY - 1
        self.keeper.step()
        self.assertEqual(len(self.syncs), 1)
        self.now += 1
        self.keeper.step()
        self.assertEqual(len(self.syncs), 2)

    def test_never_runs_two_at_once(self):
        self.keeper.step()
        self.now += 10 * cmf_keeper.SYNC_EVERY
        self.keeper.step()
        self.assertEqual(len(self.syncs), 1)

    def test_does_not_wait_after_the_phone_returns(self):
        self.keeper.step()
        self.syncs[0].code = 0
        self.adb.devices, self.adb.services = {}, []
        self.keeper.step()
        self.assertEqual(len(self.syncs), 1)
        self.adb.services = [NAME]
        self.keeper.step()
        self.assertEqual(len(self.syncs), 2)


class Privacy(unittest.TestCase):
    def test_everything_the_otp_watcher_prints_is_thrown_away(self):
        for name in cmf_keeper.CHILDREN:
            child = cmf_keeper.start_child(name, run=lambda *args, **options: options)
            self.assertEqual((child["stdout"], child["stderr"]), (subprocess.DEVNULL, subprocess.DEVNULL))

    def test_mcp_server_stays_separate(self):
        source = Path(mcp_server.__file__).read_text()
        for word in ("cmf_keeper", "otp_watcher", "macropad"):
            self.assertNotIn(word, source)


class Agent(unittest.TestCase):
    def test_starts_at_login_and_after_a_crash(self):
        agent = plistlib.loads(cmf_keeper.agent_plist())
        self.assertTrue(agent["RunAtLoad"] and agent["KeepAlive"])
        self.assertEqual(agent["ProgramArguments"][-1], "run")
        self.assertIn("/opt/homebrew/bin", agent["EnvironmentVariables"]["PATH"])


if __name__ == "__main__":
    unittest.main()
