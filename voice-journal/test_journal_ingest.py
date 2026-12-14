import contextlib
import io
import json
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import yaml

import journal_ingest as journal
import places

SAID = "um so I was thinking uh the camera LUT should be warmer and I need to email Sam about the lens"
CLEAN = "So I was thinking the camera LUT should be warmer and I need to email Sam about the lens."
META = {"slug": "Camera LUT Ideas!", "tags": ["Camera", "colour grading"],
        "action_items": [{"task": "email Sam about the lens", "quote": "I need to email Sam about the lens"}]}
SIDECAR = {"timestamp_utc": "2026-12-13T22:20:05Z", "timezone": "America/Los_Angeles", "duration_sec": 65.4,
           "lat": 37.7749, "lon": -122.4194, "altitude_m": 25.3, "accuracy_m": 4.0, "source": "gps"}
NAME = "20261213T222005Z"


class FakeLlama(BaseHTTPRequestHandler):
    """Just enough of llama-server's chat endpoint."""
    prose, meta, status = CLEAN, META, 200

    def do_GET(self):
        self.answer({"status": "ok"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.asked.append((self.headers.get("Authorization"), body))
        text = json.dumps(self.server.meta) if "response_format" in body else self.server.prose
        self.answer({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}, self.server.status)

    def answer(self, reply, status=200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())

    def log_message(self, *_):
        pass


class JournalCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = journal.Config(root=Path(folder.name) / "Journal", llama_url="http://127.0.0.1:1")
        self.config.staging.mkdir(parents=True)
        self.heard = SAID
        self.places = mock.patch.object(places, "near", return_value="San Francisco, CA")
        self.places.start()
        self.addCleanup(self.places.stop)

    def llama(self, **answers):
        server = HTTPServer(("127.0.0.1", 0), FakeLlama)
        server.asked, server.prose, server.meta, server.status = [], CLEAN, META, 200
        vars(server).update(answers)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.config.llama_url = f"http://127.0.0.1:{server.server_port}"
        return server

    def stage(self, name=NAME, sidecar=SIDECAR):
        (self.config.staging / f"{name}.m4a").write_bytes(b"sound")
        if sidecar is not None:
            (self.config.staging / f"{name}.json").write_text(json.dumps(sidecar))

    def transcribe(self, audio, config):
        if isinstance(self.heard, Exception):
            raise self.heard
        return self.heard

    def ingest(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return journal.ingest(self.config, transcribe=self.transcribe)

    def reprocess(self):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = journal.reprocess(self.config, transcribe=self.transcribe)
        return code, said.getvalue()

    def files(self):
        return sorted(str(path.relative_to(self.config.root)) for path in self.config.root.rglob("*")
                      if path.is_file() and ".staging" not in path.parts)

    def only_entry(self):
        (path,) = self.config.root.rglob("2*.md")
        return path


class Paths(unittest.TestCase):
    def folder(self, *when):
        return str(journal.folder(Path("/j"), datetime(*when)))

    def test_year_month_week(self):
        self.assertEqual(self.folder(2026, 12, 13), "/j/2026/12-December/W50")
        self.assertEqual(self.folder(2026, 3, 2), "/j/2026/03-March/W10")

    def test_a_week_across_new_year_keeps_the_calendar_year_in_its_path(self):
        self.assertEqual(self.folder(2027, 1, 1), "/j/2027/01-January/W53")
        self.assertEqual(journal.week_of(datetime(2027, 1, 1)), "2026-W53")


class Slugs(unittest.TestCase):
    def test_cleans_whatever_the_model_returns(self):
        for given, wanted in {
            "Camera LUT Ideas!": "camera-lut-ideas",
            "../../etc/passwd notes": "etc-passwd-notes",
            "café_plans — déjà vu": "cafe-plans-deja-vu",
            "one two three four five six seven eight": "one-two-three-four-five-six",
            "cmf-camera-lut-ideas.md": "cmf-camera-lut-ideas",
        }.items():
            self.assertEqual(journal.slugify(given), wanted)

    def test_nothing_usable(self):
        self.assertEqual(journal.slugify("!!! ???"), "")


class Filing(JournalCase):
    def test_a_full_entry(self):
        self.llama()
        self.stage()
        self.assertEqual(self.ingest(), 1)
        base = "2026/12-December/W50"
        self.assertEqual(self.files(), [f"{base}/2026-12-13_14-20_camera-lut-ideas.md",
                                        f"{base}/audio/2026-12-13_14-20_camera-lut-ideas.m4a"])
        text = self.only_entry().read_text()
        _, front, body = text.split("---\n", 2)
        self.assertEqual(yaml.safe_load(front), {
            "date": datetime(2026, 12, 13).date(), "time": "14:20", "week": "2026-W50", "duration": "00:01:05",
            "location": "San Francisco, CA", "coords": [37.7749, -122.4194], "altitude_m": 25.3,
            "tags": ["camera", "colour-grading"], "audio": "audio/2026-12-13_14-20_camera-lut-ideas.m4a",
            "status": "processed"})
        self.assertTrue(body.strip().startswith(CLEAN))
        self.assertIn("- [ ] Email Sam about the lens\n", body)
        self.assertRegex(body, r"(?s)<details>\n<summary>Raw transcript</summary>\n\n" + SAID + r"\n\n</details>\n$")
        self.assertEqual(list(self.config.staging.glob("2*")), [])

    def test_no_tasks_means_no_section(self):
        self.llama(meta=META | {"action_items": []})
        self.stage()
        self.ingest()
        self.assertNotIn("Action items", self.only_entry().read_text())

    def test_a_task_nobody_mentioned_is_dropped(self):
        self.llama(meta=META | {"action_items": [{"task": "Book a studio", "quote": "I should book a studio"}]})
        self.stage()
        self.ingest()
        self.assertNotIn("- [ ]", self.only_entry().read_text())

    def test_a_rewrite_is_refused_in_favour_of_what_was_said(self):
        for prose in ("The speaker outlines key strategic considerations regarding colour science deliverables today.",
                      "Camera stuff."):
            with self.subTest(prose):
                self.assertEqual(journal.keep_voice(SAID, prose), SAID)
        self.assertEqual(journal.keep_voice(SAID, CLEAN), CLEAN)

    def test_two_entries_in_one_minute(self):
        self.stage()
        self.stage("20261213T222030Z", SIDECAR | {"timestamp_utc": "2026-12-13T22:20:30Z"})
        self.assertEqual(self.ingest(), 2)
        self.assertEqual([Path(name).name for name in self.files()],
                         ["2026-12-13_14-20-2.md", "2026-12-13_14-20.md", "2026-12-13_14-20-2.m4a",
                          "2026-12-13_14-20.m4a"])

    def test_without_a_position_or_details(self):
        self.stage(sidecar=None)
        self.assertEqual(self.ingest(), 1)
        front = yaml.safe_load(self.only_entry().read_text().split("---\n")[1])
        self.assertEqual((front["location"], front["coords"], front["altitude_m"]), (None, None, None))

    def test_silence_is_filed_without_asking_the_model(self):
        server = self.llama()
        self.heard = ""
        self.stage()
        self.ingest()
        self.assertEqual(server.asked, [])
        self.assertIn("No speech heard.", self.only_entry().read_text())
        self.assertIn("status: processed", self.only_entry().read_text())

    def test_whisper_marks_for_silence_are_not_words(self):
        self.assertEqual(journal.spoken(" [BLANK_AUDIO]\n (wind blowing) \n"), "")
        self.assertEqual(journal.spoken(" Hello there. [MUSIC]\n And again."), "Hello there. And again.")


class WithoutTheModel(JournalCase):
    def test_saved_at_once_as_raw_under_its_time(self):
        self.stage()
        self.assertEqual(self.ingest(), 1)
        self.assertEqual(self.only_entry().name, "2026-12-13_14-20.md")
        text = self.only_entry().read_text()
        self.assertIn("status: raw", text)
        self.assertIn(SAID, text)

    def test_a_failing_model_also_leaves_it_raw(self):
        for answers in ({"status": 500}, {"meta": "nonsense"}):
            with self.subTest(answers):
                self.llama(**answers)
                self.stage()
                self.ingest()
                path = self.only_entry()
                self.assertIn("status: raw", path.read_text())
                path.unlink()
                next(path.parent.rglob("*.m4a")).unlink()

    def test_a_failing_whisper_loses_nothing(self):
        self.heard = journal.TranscribeError("no model")
        self.stage()
        self.assertEqual(self.ingest(), 1)
        self.assertIn("Not transcribed yet", self.only_entry().read_text())
        self.heard = SAID
        self.llama()
        self.assertEqual(self.reprocess()[0], 0)
        self.assertIn(SAID, self.only_entry().read_text())
        self.assertIn("status: processed", self.only_entry().read_text())


class Reprocess(JournalCase):
    def test_upgrades_raw_entries_and_renames_both_files(self):
        self.stage()
        self.ingest()
        self.llama()
        self.assertEqual(self.reprocess()[0], 0)
        self.assertEqual([Path(name).name for name in self.files()],
                         ["2026-12-13_14-20_camera-lut-ideas.md", "2026-12-13_14-20_camera-lut-ideas.m4a"])
        text = self.only_entry().read_text()
        self.assertIn("status: processed", text)
        self.assertIn("San Francisco, CA", text)
        self.assertIn(SAID, text)

    def test_changes_nothing_while_the_model_is_off(self):
        self.stage()
        self.ingest()
        before = {name: (self.config.root / name).read_bytes() for name in self.files()}
        code, said = self.reprocess()
        self.assertEqual(code, 1)
        self.assertIn("llama-server", said)
        self.assertEqual(before, {name: (self.config.root / name).read_bytes() for name in self.files()})

    def test_leaves_entries_you_edited_alone(self):
        self.stage()
        self.ingest()
        path = self.only_entry()
        path.write_text(path.read_text() + "\nmy own note\n")
        self.llama()
        code, said = self.reprocess()
        self.assertIn("my own note", path.read_text())
        self.assertIn("edited", said)

    def test_processed_entries_are_not_sent_again(self):
        server = self.llama()
        self.stage()
        self.ingest()
        server.asked.clear()
        self.reprocess()
        self.assertEqual(server.asked, [])


class FindingTheModel(JournalCase):
    def process(self, *argv, port=8093):
        one = mock.Mock(info={"name": "llama-server", "cmdline": ["llama-server", *argv]})
        one.connections.return_value = [mock.Mock(status="LISTEN", laddr=mock.Mock(port=port))]
        return one

    def found(self, *processes):
        self.config.llama_url = None
        with mock.patch.object(journal.psutil, "process_iter", return_value=list(processes)):
            return journal.find_llama(self.config)

    def test_uses_the_port_the_running_server_listens_on(self):
        self.assertEqual(self.found(self.process(port=8093)), ("http://127.0.0.1:8093", None))

    def test_uses_the_key_it_was_started_with(self):
        key = self.config.root / "server.key"
        key.write_text("abc123\n")
        self.assertEqual(self.found(self.process("--api-key-file", str(key)))[1], "abc123")
        self.assertEqual(self.found(self.process("--api-key", "xyz"))[1], "xyz")

    def test_sends_that_key(self):
        server = self.llama()
        url = self.config.llama_url
        with mock.patch.object(journal, "find_llama", return_value=(url, "abc123")):
            self.stage()
            self.ingest()
        self.assertEqual({key for key, _ in server.asked}, {"Bearer abc123"})

    def test_none_running(self):
        self.assertIsNone(self.found(mock.Mock(info={"name": "ollama", "cmdline": []})))


class Settings(unittest.TestCase):
    def test_environment_beats_the_file_and_the_file_beats_the_default(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "config.toml"
            self.assertEqual(journal.load_config(file, {}).root, Path.home() / "VoiceJournal")
            file.write_text('root = "~/Notes/Voice"\n')
            self.assertEqual(journal.load_config(file, {}).root, Path.home() / "Notes/Voice")
            self.assertEqual(journal.load_config(file, {"VOICE_JOURNAL_ROOT": "/x"}).root, Path("/x"))


class Digest(JournalCase):
    def digest(self, week="2026-W50"):
        with contextlib.redirect_stdout(io.StringIO()):
            return journal.digest(self.config, week)

    def test_lists_the_week_and_its_open_tasks(self):
        self.llama()
        self.stage()
        self.ingest()
        entry = self.only_entry()
        entry.write_text(entry.read_text().replace("- [ ] Email", "- [x] Call the lab\n- [ ] Email"))
        path = self.digest()
        self.assertEqual(path, self.config.root / "2026/12-December/W50/_W50-digest.md")
        text = path.read_text()
        self.assertIn("(2026-12-13_14-20_camera-lut-ideas.md)", text)
        self.assertIn("- [ ] Email Sam about the lens", text)
        self.assertNotIn("Call the lab", text)

    def test_a_week_over_two_months_is_one_digest(self):
        self.stage("20261130T200000Z", SIDECAR | {"timestamp_utc": "2026-11-30T20:00:00Z"})
        self.stage("20261201T200000Z", SIDECAR | {"timestamp_utc": "2026-12-01T20:00:00Z"})
        self.ingest()
        path = self.digest("2026-W49")
        self.assertEqual(path, self.config.root / "2026/12-December/W49/_W49-digest.md")
        self.assertIn("(../../11-November/W49/2026-11-30_12-00.md)", path.read_text())
        self.assertIn("(2026-12-01_12-00.md)", path.read_text())

    def test_works_without_the_model_and_can_be_repeated(self):
        self.stage()
        self.ingest()
        first = self.digest().read_text()
        self.assertEqual(self.digest().read_text(), first)

    def test_an_empty_week_writes_nothing(self):
        self.assertIsNone(self.digest("2026-W20"))


if __name__ == "__main__":
    unittest.main()
