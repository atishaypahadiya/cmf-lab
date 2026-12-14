import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autofix


class Case(unittest.TestCase):
    def setUp(self):
        self.started, self.notices, self.enabled = [], [], True
        self.enterContext(mock.patch.object(autofix, "spawn", lambda path, lock: self.started.append(path)))
        self.enterContext(mock.patch.object(autofix, "notify", lambda *told: self.notices.append(told)))
        self.enterContext(mock.patch.object(autofix, "enabled", lambda: self.enabled))
        self.enterContext(mock.patch.object(autofix, "find_claude", lambda: "/bin/claude"))

    def fail(self, message="it broke", action="mute", error=None, **more):
        told = autofix.report("macropad", action, error or autofix.Failed(message), tests="test_macropad.py", **more)
        return told, self.incidents()[-1]

    @staticmethod
    def incidents():
        return [json.loads(path.read_text()) for path in sorted(autofix.INCIDENTS.glob("*.json"))]


class Reports(Case):
    def test_says_what_happened(self):
        error = autofix.Failed("Nothing changed", command=["tool", "-x"], exit_code=3, stdout="out", stderr="err",
                               before={"muted": False}, after={"muted": False})
        _, saved = self.fail(error=error, handler="macropad.toggle_mute", log=["13:00 mute pressed"])
        self.assertEqual((saved["tool"], saved["action"], saved["handler"]), ("macropad", "mute", "macropad.toggle_mute"))
        self.assertEqual((saved["message"], saved["kind"]), ("Nothing changed", "bug"))
        self.assertEqual(saved["evidence"], {"command": ["tool", "-x"], "exit_code": 3, "stdout": "out", "stderr": "err",
                                             "before": {"muted": False}, "after": {"muted": False}})
        self.assertEqual(saved["log"], ["13:00 mute pressed"])

    def test_only_you_can_read_them(self):
        self.fail()
        self.assertEqual(autofix.INCIDENTS.stat().st_mode & 0o777, 0o700)
        for path in autofix.INCIDENTS.glob("*.json"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_two_in_the_same_second_are_both_kept(self):
        self.fail(), self.fail()
        self.assertEqual(len(self.incidents()), 2)

    def test_a_flagged_action_is_reported_as_a_bug_with_what_it_saw(self):
        autofix.report("macropad", "play", evidence={"before": {"playing": True}}, flagged=True)
        saved = self.incidents()[0]
        self.assertEqual((saved["flagged"], saved["kind"], saved["evidence"]["before"]), (True, "bug", {"playing": True}))
        self.assertEqual(len(self.started), 1)


class Cleaning(Case):
    def test_secrets_and_addresses_are_removed(self):
        for secret in ("hunter2!", "Zk3v9QmT1xLr7PwB2nYc5A", "0123456789abcdef0123456789abcdef", "sk-ant-abc", "ghp_abc",
                       "someone@example.com", "192.168.1.44", "aa:bb:cc:dd:ee:ff", "adb-00123ABC-xyz"):
            text = autofix.clean(f"password={secret} and {secret} end", secrets=["hunter2!"])
            self.assertNotIn(secret, text)
            self.assertTrue(text.endswith("end"), text)

    def test_it_reaches_everything_in_the_report(self):
        token = "Zk3v9QmT1xLr7PwB2nYc5A"
        error = autofix.Failed(f"bad {token}", command=["x", f"#{token}"], stderr=token, before={"a": [token]})
        told, _ = self.fail(error=error, log=[f"token: {token}"])
        self.assertNotIn(token, next(autofix.INCIDENTS.glob("*.json")).read_text() + told)

    def test_a_known_secret_goes_even_if_it_looks_ordinary(self):
        _, saved = self.fail("the word is marmalade", secrets=["marmalade"])
        self.assertNotIn("marmalade", json.dumps(saved))

    def test_useful_text_survives(self):
        text = "File macropad.py, line 120, in toggle_mute: test_an_overheard_press_cannot_be_used_again, token is missing"
        self.assertEqual(autofix.clean(text), text)
        self.assertEqual(autofix.clean(f"{Path.home()}/cmf-lab/x.py"), "~/cmf-lab/x.py")
        self.assertEqual(autofix.clean({"exit_code": 1, "muted": None}), {"exit_code": 1, "muted": None})


class Permissions(Case):
    def test_claude_is_not_started_and_the_setting_is_named(self):
        with mock.patch.object(autofix, "holder", lambda: "/opt/some/bin/python3.13"):
            told, saved = self.fail(error=autofix.MissingPermission("Accessibility"))
        self.assertNotIn("/opt", told)
        self.assertEqual(saved["evidence"]["program"], "/opt/some/bin/python3.13")
        self.assertEqual((saved["kind"], self.started), ("permission", []))
        self.assertIn("python3.13", told)
        self.assertIn("Accessibility", told)
        self.assertIn("Accessibility", " ".join(self.notices[0]))

    def test_recognised_from_what_a_command_printed(self):
        for stderr, permission in (("execution error: Not authorized to send Apple events to Music. (-1743)", "Automation"),
                                   ("osascript is not allowed assistive access. (-25211)", "Accessibility")):
            with self.subTest(permission):
                _, saved = self.fail(error=autofix.Failed("osascript failed", stderr=stderr))
                self.assertEqual(saved["kind"], "permission")
                self.assertIn(permission, saved["message"])
        self.assertEqual(self.started, [])

    def test_an_ordinary_failure_is_not_one(self):
        _, saved = self.fail(error=autofix.Failed("osascript failed", stderr="Can't make missing value into type boolean. (-1700)"))
        self.assertEqual(saved["kind"], "bug")

    def test_something_that_is_simply_not_there_is_reported_but_not_fixed(self):
        told, saved = self.fail(error=autofix.Unavailable("Nothing is open to play or pause"))
        self.assertEqual((told, saved["kind"], self.started), ("Nothing is open to play or pause", "unavailable", []))


class Dispatch(Case):
    def test_off_means_off(self):
        self.enabled = False
        _, saved = self.fail()
        self.assertEqual((saved["status"], self.started), ("off", []))

    def test_the_same_failure_is_tried_once_until_cleared(self):
        self.assertEqual(self.fail("timed out after 1.2 s")[1]["status"], "started")
        self.assertEqual(self.fail("timed out after 3.4 s")[1]["status"], "tried")
        self.assertEqual(len(self.started), 1)
        autofix.clear()
        self.fail("timed out after 1.2 s")
        self.assertEqual(len(self.started), 2)

    def test_another_failure_gets_its_own_try(self):
        self.fail(), self.fail(action="play"), self.fail("something else")
        self.assertEqual(len(self.started), 3)

    def test_one_worker_at_a_time(self):
        held = []
        with mock.patch.object(autofix, "spawn", lambda path, lock: held.append(os.dup(lock.fileno()))):
            self.fail()
        _, saved = self.fail(action="play")
        self.assertEqual((saved["status"], self.started), ("busy", []))
        os.close(held[0])
        self.assertEqual(self.fail(action="play")[1]["status"], "started")

    def test_no_more_than_a_few_a_day(self):
        with mock.patch.object(autofix, "DAILY", 2):
            for action in "abc":
                self.fail(action=action)
        self.assertEqual((len(self.started), self.incidents()[-1]["status"]), (2, "limit"))

    def test_without_claude_nothing_is_used_up(self):
        with mock.patch.object(autofix, "find_claude", lambda: None):
            self.assertEqual(self.fail()[1]["status"], "no claude")
        self.assertEqual(self.fail()[1]["status"], "started")


class Enabled(unittest.TestCase):
    def check(self, variable, config):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(autofix.lab, "FILE", Path(folder) / "config.toml"):
            if config:
                autofix.lab.FILE.write_text(config)
            with mock.patch.dict(os.environ):
                os.environ.pop("CMF_AUTOFIX", None)
                if variable is not None:
                    os.environ["CMF_AUTOFIX"] = variable
                return autofix.enabled()

    def test_off_unless_asked_for(self):
        on = "[autofix]\nenabled = true\n"
        self.assertFalse(self.check(None, None))
        self.assertFalse(self.check(None, "[phone]\n"))
        self.assertTrue(self.check(None, on))
        self.assertTrue(self.check("1", None))
        self.assertFalse(self.check("0", on))

    def test_the_example_config_leaves_it_off(self):
        self.assertFalse(self.check(None, (autofix.HERE / "config.example.toml").read_text()))


class Worker(Case):
    def work(self, answer=None, error=None, head=("a", "a")):
        self.fail()
        path, self.calls, heads = self.started[0], [], iter(head)

        def run(args, **options):
            self.calls.append((args, options))
            if args[0] == "git":
                return subprocess.CompletedProcess(args, 0, next(heads) if "rev-parse" in args else " M macropad.py\n", "")
            if error:
                raise error
            return subprocess.CompletedProcess(args, 0, json.dumps(answer), "")
        with mock.patch.object(autofix.subprocess, "run", run):
            autofix.work(path)
        self.args, self.options = next(call for call in self.calls if call[0][0] == "/bin/claude")
        return self.incidents()[0]

    def test_claude_gets_the_report_and_strict_limits(self):
        self.work({"result": "Fixed it.", "num_turns": 4, "is_error": False})
        flags = " ".join(self.args[3:])
        self.assertIn(self.started[0].name, self.args[2])
        self.assertIn("--max-turns", self.args)
        self.assertIn("--permission-mode dontAsk", flags)
        self.assertIn("--strict-mcp-config", flags)
        self.assertNotIn("bypass", flags)
        self.assertNotIn("dangerously", flags)
        self.assertEqual(self.options["cwd"], autofix.HERE)
        rules = self.args[self.args.index("--allowedTools") + 1:self.args.index("--disallowedTools")]
        runner = str(autofix.INCIDENTS / "run-tests")
        self.assertEqual(rules, ["Read(./**)", "Edit(./**)", f"Bash({runner})", "Bash(git diff)", "Bash(git status --short)"])
        self.assertIn(runner, self.args[2])
        self.assertEqual(self.options["env"]["CMF_AUTOFIX"], "0")
        self.assertGreater(self.options["timeout"], 0)

    def test_the_summary_is_saved_and_shown(self):
        saved = self.work({"result": "Fixed it.", "num_turns": 4, "is_error": False})
        self.assertEqual((saved["status"], saved["fix"]["summary"], saved["fix"]["turns"]), ("finished", "Fixed it.", 4))
        self.assertIn("macropad.py", saved["fix"]["uncommitted"])
        self.assertIn("Fixed it.", self.notices[-1][1])

    def test_running_out_of_turns_or_time_is_not_a_fix(self):
        self.assertEqual(self.work({"subtype": "error_max_turns", "is_error": True, "num_turns": 25})["status"], "stopped")

    def test_a_worker_that_hangs_is_reported(self):
        self.assertEqual(self.work(error=subprocess.TimeoutExpired("claude", 1))["status"], "stopped")

    def test_a_commit_would_be_noticed(self):
        self.assertIn("commit", self.work({"result": "Done", "is_error": False}, head=("a", "b"))["fix"]["warning"])

    def test_claude_gets_only_the_environment_it_needs(self):
        with mock.patch.dict(os.environ, {"SOME_PASSWORD": "x", "ANTHROPIC_API_KEY": "y"}):
            environment = autofix.worker_environment()
        self.assertNotIn("SOME_PASSWORD", environment)
        self.assertEqual((environment["ANTHROPIC_API_KEY"], environment["HOME"]), ("y", os.environ["HOME"]))

    def test_git_itself_refuses_to_commit_or_push(self):
        with tempfile.TemporaryDirectory() as folder:
            def git(*args, env=None):
                return subprocess.run(["git", "-C", f"{folder}/copy", *args], capture_output=True, text=True, env=env)
            subprocess.run(["git", "init", "-q", "--bare", f"{folder}/origin"], check=True)
            subprocess.run(["git", "clone", "-q", f"{folder}/origin", f"{folder}/copy"], check=True, capture_output=True)
            git("config", "user.name", "A"), git("config", "user.email", "a@example.com")
            Path(folder, "copy", "file").write_text("x")
            git("add", "file")
            locked = autofix.worker_environment()
            self.assertNotEqual(git("commit", "--no-verify", "-m", "x", env=locked).returncode, 0)
            self.assertEqual(git("commit", "-m", "x").returncode, 0)
            for where in ("origin", f"{folder}/origin"):
                self.assertNotEqual(git("push", "--no-verify", where, "HEAD", env=locked).returncode, 0)
            self.assertEqual(git("status", "--short", env=locked).returncode, 0)


def nested():
    return subprocess.run(["sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"], capture_output=True).returncode != 0


@unittest.skipIf(nested(), "already inside a sandbox, and macOS does not nest them")
class Sandbox(unittest.TestCase):
    """What a test that Claude wrote could try. Each runs for real, in a pretend repository."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / "home"
        self.repo = self.home / "repo"
        (self.repo / "private").mkdir(parents=True)
        for name in (".pad_token", "private/notes", "../.ssh_key"):
            (self.repo / name).write_text("s3cret")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.enterContext(mock.patch.object(autofix, "HERE", self.repo))
        self.enterContext(mock.patch.object(autofix, "INCIDENTS", self.repo / ".incidents"))
        self.enterContext(mock.patch.object(autofix.Path, "home", lambda: self.home))
        autofix.INCIDENTS.mkdir()

    def attempt(self, code):
        (self.repo / "test_it.py").write_text("import os, pathlib, socket, subprocess, tempfile\ndef test_it():\n    " + code)
        with tempfile.TemporaryDirectory() as scratch:
            return subprocess.run([autofix.write_test_runner("test_it.py", scratch)], capture_output=True, text=True)

    def allowed(self, code):
        done = self.attempt(code)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def refused(self, code):
        done = self.attempt(code)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertRegex(done.stdout, "not permitted|CalledProcessError")

    def test_ordinary_tests_work(self):
        self.allowed("pathlib.Path(tempfile.mkdtemp(), 'x').write_text('x'); pathlib.Path('test_it.py').read_text()")
        self.allowed("s = socket.create_server(('127.0.0.1', 0)); socket.create_connection(s.getsockname())")

    def test_the_repository_cannot_be_written_or_committed_to(self):
        self.refused("pathlib.Path('planted.py').write_text('x')")
        self.refused("subprocess.run(['git', '-c', 'user.name=x', '-c', 'user.email=x@example.com', 'commit', "
                     "'--allow-empty', '-m', 'x'], check=True)")

    def test_secrets_cannot_be_read(self):
        for name in (".pad_token", "private/notes", "../.ssh_key"):
            with self.subTest(name):
                self.refused(f"pathlib.Path({name!r}).read_text()")

    def test_nothing_outside_this_mac_can_be_reached(self):
        self.refused("socket.create_connection(('192.0.2.1', 443), 2)")

    def test_the_phone_and_the_pad_cannot_be_reached(self):
        for port in (5037, 8787):
            with self.subTest(port):
                self.refused(f"socket.create_connection(('127.0.0.1', {port}), 2)")

    def test_nothing_can_be_started_outside_it(self):
        self.refused("subprocess.run(['launchctl', 'submit', '-l', 'cmf-lab.escape', '--', '/usr/bin/true'], check=True)")
        self.refused("subprocess.run(['open', '-g', '-b', 'com.apple.TextEdit'], check=True)")
        self.refused("subprocess.run(['osascript', '-e', 'tell application \"Finder\" to count windows'], check=True)")

    def test_other_programs_cannot_be_stopped(self):
        self.refused(f"os.kill({os.getpid()}, 0)")

    def test_it_gets_none_of_the_environment(self):
        with mock.patch.dict(os.environ, {"SOME_API_KEY": "s3cret"}):
            self.allowed("assert 'SOME_API_KEY' not in os.environ")


class Running(unittest.TestCase):
    def test_a_command_that_fails_keeps_everything_it_said(self):
        with self.assertRaises(autofix.Failed) as caught:
            autofix.run("sh", "-c", "echo out; echo why >&2; exit 3")
        self.assertEqual(str(caught.exception), "sh failed: why")
        self.assertEqual({key: caught.exception.evidence[key] for key in ("exit_code", "stdout", "stderr")},
                         {"exit_code": 3, "stdout": "out\n", "stderr": "why\n"})

    def test_a_command_that_hangs_or_is_missing(self):
        with self.assertRaisesRegex(autofix.Failed, "did not finish"):
            autofix.run("sleep", "5", timeout=0.05)
        with self.assertRaises(autofix.Failed):
            autofix.run("no-such-command-here")


if __name__ == "__main__":
    unittest.main()
