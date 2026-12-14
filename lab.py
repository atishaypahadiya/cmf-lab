"""What this lab needs to know about your phone, from config.toml. One attached phone works without it."""

import re
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

FILE = Path(__file__).resolve().parent / "config.toml"


@dataclass(frozen=True)
class Settings:
    model: str | None = None
    screen_inches: float | None = None
    body_mm: tuple = (77, 164)


def load(path=FILE):
    if not path.exists():
        return Settings()
    given = tomllib.loads(path.read_text()).get("phone", {})
    unknown = given.keys() - {field.name for field in fields(Settings)}
    if unknown:
        raise SystemExit(f"{path.name} has settings nothing reads: {', '.join(sorted(unknown))}")
    return Settings(**{name: tuple(value) if isinstance(value, list) else value for name, value in given.items()})


def attached(listing, model):
    """(serial, connection number) of the phone in `adb devices -l`, or None if there is none or no telling which."""
    ready = re.findall(r"^(\S.*?)\s+device .*?model:(\S+) .*?transport_id:(\d+)", listing, re.M)
    phones = {}
    for serial, name, connection in ready:
        if model in (None, name):
            # adb lists the same phone again as "name (2)" after a reconnect.
            phones.setdefault(re.sub(r" \(\d+\)", "", serial), (serial, connection))
    return next(iter(phones.values())) if len(phones) == 1 else None
