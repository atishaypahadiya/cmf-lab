import json
import os
import shutil
import socket
import subprocess
import sys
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


PRETEND_CLAUDE = """#!{python}
import json, os, pathlib, sys
here = pathlib.Path.cwd()
pathlib.Path({seen!r}).write_text(json.dumps(dict(args=sys.argv[1:], cwd=str(here), env=dict(os.environ),
    files=sorted(str(path.relative_to(here)) for path in here.rglob("*") if path.is_file() and ".git/" not in str(path)))))
{does}
print(json.dumps({answer!r}))
"""


class Worker(Case):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.repo = self.folder / "lab"
        self.repo.mkdir()
        self.enterContext(mock.patch.object(autofix, "HERE", self.repo))
        self.enterContext(mock.patch.object(autofix, "INCIDENTS", self.repo / ".incidents"))
        for name, text in ((".gitignore", ".incidents/\n.pad_token\nprivate/\n"), ("code.py", "wrong = 1\nsame = 2\n"), ("old.py", "x\n")):
            (self.repo / name).write_text(text)
        self.git("init", "-q"), self.git("add", "-A")
        self.git("-c", "user.name=A", "-c", "user.email=a@example.com", "commit", "-qm", "start")
        (self.repo / ".pad_token").write_text("s3cret")
        (self.repo / "private").mkdir()
        (self.repo / "private/notes").write_text("s3cret")
        (self.repo / "code.py").write_text("wrong = 1\nsame = 3\n")
        (self.repo / "new.py").write_text("mine\n")
        (self.repo / "old.py").unlink()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], capture_output=True, text=True, check=True).stdout

    def contents(self):
        return {str(path.relative_to(self.repo)): path.read_bytes() for path in self.repo.rglob("*")
                if path.is_file() and path.relative_to(self.repo).parts[0] not in (".git", ".incidents")}

    def work(self, does="", answer=None):
        claude, seen = self.folder / "claude", self.folder / "seen.json"
        answer = answer or {"result": "Fixed it.", "num_turns": 4, "is_error": False}
        claude.write_text(PRETEND_CLAUDE.format(python=sys.executable, seen=str(seen), does=does, answer=answer))
        claude.chmod(0o700)
        with mock.patch.object(autofix, "find_claude", lambda: str(claude)):
            self.fail()
            autofix.work(self.started[-1])
        self.seen = json.loads(seen.read_text()) if seen.exists() else None
        return self.incidents()[-1]

    FIX = "(here / 'code.py').write_text('right = 1\\nsame = 3\\n'); (here / 'test_new.py').write_text('added\\n')"

    def test_your_folder_is_left_alone_and_the_patch_applies(self):
        before, status = self.contents(), self.git("status", "--short")
        saved = self.work(self.FIX)
        self.assertEqual((self.contents(), self.git("status", "--short")), (before, status))
        self.assertEqual(saved["status"], "finished")
        patch = autofix.INCIDENTS / saved["fix"]["patch"]
        self.assertEqual(patch.stat().st_mode & 0o777, 0o600)
        subprocess.run(saved["fix"]["apply"], shell=True, check=True)
        self.assertEqual(self.contents(), before | {"code.py": b"right = 1\nsame = 3\n", "test_new.py": b"added\n"})

    def test_the_notification_has_the_command_first(self):
        saved = self.work(self.FIX)
        title, text = self.notices[-1]
        self.assertIn("macropad mute", title)
        self.assertEqual(text.splitlines()[0], saved["fix"]["apply"])
        self.assertIn("git -C", saved["fix"]["apply"])
        self.assertIn(" apply .incidents/", saved["fix"]["apply"])
        self.assertIn("Fixed it.", text)

    def test_your_own_git_settings_do_not_spoil_the_patch(self):
        config = self.folder / "gitconfig"
        config.write_text("[diff]\n noprefix = true\n external = /usr/bin/false\n[color]\n diff = always\n[commit]\n gpgsign = true\n")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config)}):
            saved = self.work(self.FIX)
        self.assertNotIn("\x1b", (autofix.INCIDENTS / saved["fix"]["patch"]).read_text())
        subprocess.run(saved["fix"]["apply"], shell=True, check=True)
        self.assertEqual((self.repo / "code.py").read_text(), "right = 1\nsame = 3\n")

    def test_the_copy_has_your_unfinished_work_but_no_secrets_and_is_gone_afterwards(self):
        self.work()
        files = self.seen["files"]
        self.assertLessEqual({"code.py", "new.py", ".gitignore"}, set(files))
        self.assertFalse({".pad_token", "private/notes", "old.py"} & set(files))
        self.assertNotEqual(self.seen["cwd"], str(self.repo))
        self.assertFalse(Path(self.seen["cwd"]).exists())

    def test_no_change_means_no_patch(self):
        saved = self.work()
        self.assertEqual((saved["status"], list(autofix.INCIDENTS.glob("*.patch"))), ("finished", []))
        self.assertNotIn("git", self.notices[-1][1])

    def test_unfinished_work_is_not_offered(self):
        saved = self.work(self.FIX, {"subtype": "error_max_turns", "is_error": True, "num_turns": 25})
        self.assertEqual((saved["status"], saved["fix"]["summary"]), ("stopped", "error_max_turns"))
        self.assertEqual(list(autofix.INCIDENTS.glob("*.patch")), [])

    def test_a_patch_that_no_longer_fits_says_so(self):
        saved = self.work(self.FIX + f"; pathlib.Path({str(self.repo / 'code.py')!r}).write_text('changed meanwhile')")
        self.assertIn("no longer fits", self.notices[-1][1])
        self.assertTrue((autofix.INCIDENTS / saved["fix"]["patch"]).exists())

    def test_a_worker_that_hangs_is_stopped(self):
        with mock.patch.object(autofix, "WORK_SECONDS", 0.5):
            self.assertEqual(self.work("import time; time.sleep(30)")["status"], "stopped")

    def test_a_worker_that_crashes_is_reported(self):
        saved = self.work("sys.exit('no such model')")
        self.assertEqual((saved["status"], saved["fix"]["summary"]), ("stopped", "no such model"))

    def test_without_git_it_says_so(self):
        shutil.rmtree(self.repo / ".git")
        saved = self.work()
        self.assertEqual((saved["status"], self.seen), ("stopped", None))
        self.assertIn("git", saved["fix"]["summary"])

    def test_claude_gets_the_report_and_strict_limits(self):
        with mock.patch.dict(os.environ, {"SOME_PASSWORD": "x", "ANTHROPIC_API_KEY": "y"}):
            self.work()
        args, cwd, environment = self.seen["args"], self.seen["cwd"], self.seen["env"]
        flags, runner = " ".join(args[2:]), f"{cwd}/.incidents/run-tests"
        self.assertIn(".incidents/report.json", args[1])
        self.assertLessEqual({".incidents/report.json", ".incidents/run-tests"}, set(self.seen["files"]))
        self.assertIn(runner, args[1])
        self.assertIn("--max-turns", args)
        self.assertIn("--permission-mode dontAsk", flags)
        self.assertIn("--strict-mcp-config", flags)
        self.assertNotIn("bypass", flags)
        self.assertNotIn("dangerously", flags)
        rules = args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]
        self.assertEqual(rules, ["Read(./**)", "Edit(./**)", f"Bash({runner})", "Bash(git diff)", "Bash(git status --short)"])
        self.assertNotIn("SOME_PASSWORD", environment)
        self.assertEqual((environment["ANTHROPIC_API_KEY"], environment["CMF_AUTOFIX"]), ("y", "0"))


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
        self.enterContext(mock.patch.object(autofix.Path, "home", lambda: self.home))
        self.copy = Path(folder.name).resolve() / "copy"
        (self.copy / ".incidents").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", self.copy], check=True)

    def attempt(self, code):
        (self.copy / "test_it.py").write_text("import os, pathlib, socket, subprocess, tempfile\ndef test_it():\n    " + code)
        with tempfile.TemporaryDirectory() as scratch:
            return subprocess.run([autofix.write_test_runner(self.copy, "test_it.py", scratch)], capture_output=True, text=True)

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

    def test_neither_folder_can_be_written_or_committed_to(self):
        for place in (self.copy, self.repo):
            self.refused(f"pathlib.Path({str(place / 'planted.py')!r}).write_text('x')")
        self.refused("subprocess.run(['git', '-c', 'user.name=x', '-c', 'user.email=x@example.com', 'commit', "
                     "'--allow-empty', '-m', 'x'], check=True)")

    def test_secrets_cannot_be_read(self):
        for name in (".pad_token", "private/notes", "../.ssh_key"):
            with self.subTest(name):
                self.refused(f"pathlib.Path({str(self.repo / name)!r}).read_text()")

    def test_nothing_outside_this_mac_can_be_reached(self):
        self.refused("socket.create_connection(('192.0.2.1', 443), 2)")

    def test_the_phone_the_pad_and_whatever_else_is_running_cannot_be_reached(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            for port in (5037, 8787, server.getsockname()[1]):
                with self.subTest(port):
                    self.refused(f"socket.create_connection(('127.0.0.1', {port}), 2)")

    def test_a_link_or_clone_is_no_way_around(self):
        # Outside the home folder, where tests may read: Homebrew's programs are there, and the user can write to them.
        outside = self.copy.parent / "program"
        outside.write_text("untouched")
        clone = f"assert not ctypes.CDLL(None, use_errno=True).clonefile({str(outside)!r}.encode(), to.encode(), 0), 'not permitted'"
        for way in (f"os.link({str(outside)!r}, to)", clone, f"os.rename({str(outside)!r}, to)"):
            with self.subTest(way):
                self.refused(f"import ctypes; to = tempfile.mkdtemp() + '/x'; {way}")
        self.assertEqual(outside.read_text(), "untouched")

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
