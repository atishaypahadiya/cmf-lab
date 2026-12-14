import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import journal_sync

NAME = "20261213T222005Z"


class FakePhone:
    """An inbox on the phone, answering the few commands the sync sends."""

    def __init__(self, files):
        self.files = dict(files)
        self.pulled = []
        self.corrupt = self.drop_before_delete = False

    def shell(self, command):
        if command.startswith("ls"):
            return "".join(f"{name}\n" for name in sorted(self.files))
        if "sha256sum" in command:
            return "".join(f"{len(data)} {hashlib.sha256(data).hexdigest()}  {name}\n"
                           for name, data in self.files.items() if name in command)
        if command.startswith("rm"):
            if self.drop_before_delete:
                raise journal_sync.PhoneError("connection lost")
            for name in [name for name in self.files if name in command]:
                del self.files[name]
            return ""
        raise AssertionError(command)

    def pull(self, remote, local):
        name = remote.rpartition("/")[2]
        self.pulled.append(name)
        Path(local).write_bytes(self.files[name][:-1] if self.corrupt else self.files[name])


class Finished(unittest.TestCase):
    def test_only_finished_recordings_count(self):
        listing = f"{NAME}.m4a\n{NAME}.json\n20261213T230000Z.m4a.tmp\n20261213T230000Z.json.tmp\n"
        self.assertEqual(journal_sync.finished(listing), [NAME])

    def test_odd_names_never_reach_a_shell_command(self):
        self.assertEqual(journal_sync.finished("x; rm -rf ~.m4a\nnotes.m4a\n../a.m4a\n$(id).m4a\n"), [])

    def test_an_empty_or_missing_inbox(self):
        self.assertEqual(journal_sync.finished(""), [])


class Collect(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.staging = Path(folder.name) / "staging"
        self.phone = FakePhone({f"{NAME}.m4a": b"sound", f"{NAME}.json": json.dumps({"lat": 1}).encode(),
                                "20261213T230000Z.m4a.tmp": b"still recording"})

    def staged(self):
        return sorted(path.name for path in self.staging.iterdir() if not path.name.startswith("."))

    def collect(self):
        return journal_sync.collect(self.phone, self.staging)

    def test_moves_a_recording_and_leaves_the_one_in_progress(self):
        self.assertEqual(self.collect(), 1)
        self.assertEqual(self.staged(), [f"{NAME}.json", f"{NAME}.m4a"])
        self.assertEqual((self.staging / f"{NAME}.m4a").read_bytes(), b"sound")
        self.assertEqual(list(self.phone.files), ["20261213T230000Z.m4a.tmp"])

    def test_a_damaged_copy_is_thrown_away_and_the_original_kept(self):
        self.phone.corrupt = True
        self.assertEqual(self.collect(), 0)
        self.assertEqual(self.staged(), [])
        self.assertIn(f"{NAME}.m4a", self.phone.files)
        self.phone.corrupt = False
        self.assertEqual(self.collect(), 1)

    def test_losing_the_phone_before_the_delete_does_not_make_a_second_entry(self):
        self.phone.drop_before_delete = True
        with self.assertRaises(journal_sync.PhoneError):
            self.collect()
        self.assertEqual(self.staged(), [f"{NAME}.json", f"{NAME}.m4a"])
        for path in self.staging.glob("2*"):
            path.unlink()
        self.phone.drop_before_delete = False
        self.assertEqual(self.collect(), 0)
        self.assertEqual(self.staged(), [])
        self.assertNotIn(f"{NAME}.m4a", self.phone.files)

    def test_a_recording_without_its_details_still_comes_across(self):
        del self.phone.files[f"{NAME}.json"]
        self.assertEqual(self.collect(), 1)
        self.assertEqual(self.staged(), [f"{NAME}.m4a"])


if __name__ == "__main__":
    unittest.main()
