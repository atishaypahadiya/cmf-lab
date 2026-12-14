"""What this lab needs to know about your phone, from config.toml. One attached phone works without it."""

import hmac
import re
import secrets
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

FILE = Path(__file__).resolve().parent / "config.toml"
PROOF_SCRIPT = Path(__file__).resolve().parent / "proof.js"
ANSWER_SECONDS = 5
REFUSED = 4403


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


def fresh_address(port):
    """A name for this server that no other program has seen.

    Browsers resolve every *.localhost name to their own device, and treat each as a site of its own. An app on
    the phone that once held the port could have left a script in Chrome under plain localhost, to read secrets later.
    """
    return f"{secrets.token_hex(8)}.localhost:{port}"


def own_address(name, port):
    return bool(re.fullmatch(rf"((?:[0-9a-f]{{16}}\.)?localhost|127\.0\.0\.1):{port}", name))


def page(path):
    """A page that can prove it has its secret, with the script for that put in."""
    return path.read_text(encoding="utf-8").replace("<!--proof.js-->", f"<script>\n{PROOF_SCRIPT.read_text()}</script>")


def proof(secret, message):
    return hmac.new(secret.encode(), message.encode(), "sha256").hexdigest()


def proves(secret, message, given):
    return hmac.compare_digest(given.encode(errors="surrogatepass"), proof(secret, message).encode())


async def admits(socket, secret):
    """Whether the page on this WebSocket has the secret. It closes the socket if not."""
    # The challenge belongs to this connection, so an answer overheard on another one is worth nothing.
    challenge = secrets.token_hex(16)
    try:
        await socket.send_json({"type": "challenge", "challenge": challenge})
        answer = (await socket.receive(timeout=ANSWER_SECONDS)).data
    except (TimeoutError, ConnectionError):
        answer = None
    if isinstance(answer, str) and proves(secret, challenge, answer):
        return True
    await socket.close(code=REFUSED)
    return False
