import json

import pytest

import phone


@pytest.fixture(autouse=True)
def someone_elses_blocklist(tmp_path, monkeypatch):
    """Nobody's own list of apps may decide whether a test passes."""
    listed = tmp_path / "blocked_apps.json"
    listed.write_text(json.dumps({"patterns": phone.BLOCK_PATTERNS, "packages": {"messaging": ["com.whatsapp"]}}))
    monkeypatch.setattr(phone, "BLOCKLIST", listed)
