import json

import pytest

import autofix
import phone


@pytest.fixture(autouse=True)
def someone_elses_blocklist(tmp_path, monkeypatch):
    """Nobody's own list of apps may decide whether a test passes."""
    listed = tmp_path / "blocked_apps.json"
    listed.write_text(json.dumps({"patterns": phone.BLOCK_PATTERNS, "packages": {"messaging": ["com.whatsapp"]}}))
    monkeypatch.setattr(phone, "BLOCKLIST", listed)


@pytest.fixture(autouse=True)
def no_real_reports(tmp_path, monkeypatch):
    """A test that fails an action on purpose must not file a report, notify anyone or start Claude."""
    monkeypatch.setattr(autofix, "INCIDENTS", tmp_path / "incidents")
    monkeypatch.setattr(autofix, "notify", lambda *_: None)
    monkeypatch.setenv("CMF_AUTOFIX", "0")
