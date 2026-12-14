#!/usr/bin/env python3
"""Move finished recordings from the phone to this Mac, then file them. The keeper runs this."""

import fcntl
import hashlib
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import journal_ingest
from phone import Phone as Adb
from phone import PhoneError

INBOX = "/sdcard/Android/data/com.cmflab.voicetracer/files/inbox"


class Phone(Adb):
    def pull(self, remote, local):
        self._run("-s", self.serial, "pull", remote, str(local))


def finished(listing):
    """Recordings ready to move. The app renames to .m4a last, so anything else is still being written."""
    return [name[:-4] for name in listing.split("\n") if re.fullmatch(r"\d{8}T\d{6}Z\.m4a", name)]


def measure(phone, name):
    """{file: (size, sha256)} as the phone sees them."""
    files = f"{name}.m4a {name}.json"
    lines = phone.shell(f"cd {INBOX} && for f in {files}; do [ -f $f ] && "
                        f'echo "$(stat -c %s $f) $(sha256sum $f)"; done; true')
    return {file: (int(size), digest) for size, digest, file in map(str.split, lines.splitlines())}


def local_measure(path):
    with open(path, "rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
        os.fsync(file.fileno())
    return path.stat().st_size, digest


def collect(phone, staging):
    """Copy, check, then remove each finished recording. Returns how many arrived."""
    staging.mkdir(parents=True, exist_ok=True)
    ledger = staging / ".received"
    received = set(ledger.read_text().split()) if ledger.exists() else set()
    arrived = 0
    for name in finished(phone.shell(f"ls -1 {INBOX} 2>/dev/null || true")):
        wanted = measure(phone, name)
        audio = f"{name}.m4a"
        if audio not in wanted:
            continue
        # Already here if the phone left between the check and the delete last time.
        if wanted[audio][1] not in received:
            partial = {file: staging / f".{file}.part" for file in wanted}
            for file, path in partial.items():
                phone.pull(f"{INBOX}/{file}", path)
            if any(local_measure(path) != wanted[file] for file, path in partial.items()):
                for path in partial.values():
                    path.unlink()
                print(f"{name} did not copy cleanly, will try again")
                continue
            for file in sorted(partial):
                partial[file].rename(staging / file)
            with open(ledger, "a") as file:
                file.write(wanted[audio][1] + "\n")
                file.flush()
                os.fsync(file.fileno())
            size, digest = wanted[audio]
            print(time.strftime("%F %T"), f"{audio} moved here, {size:,} bytes, sha256 {digest[:12]} matches", flush=True)
            arrived += 1
        phone.shell(f"rm -f {INBOX}/{name}.m4a {INBOX}/{name}.json")
    return arrived


def main():
    config = journal_ingest.load_config()
    config.staging.mkdir(parents=True, exist_ok=True)
    with open(config.staging / ".sync-lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            collect(Phone(), config.staging)
        except PhoneError as error:
            print(time.strftime("%F %T"), error, flush=True)
        if any(config.staging.glob("[0-9]*.m4a")):
            print(time.strftime("%F %T"), journal_ingest.ingest(config), "filed", flush=True)


if __name__ == "__main__":
    main()
