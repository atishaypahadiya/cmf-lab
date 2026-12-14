#!/usr/bin/env python3
"""Keep the paired phone connected over Wireless debugging, with the macro pad and OTP watcher running.

It also collects location stamps and voice journal recordings whenever the phone is in reach.

`install` makes macOS run it at every login and after a crash.
"""

import argparse
import os
import plistlib
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import lab

PORT = 8787
HERE = Path(__file__).resolve().parent
PHONE_FILE = HERE / ".phone_serial"

LABEL = "com.cmf-lab.keeper"
AGENT = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
LOG = Path.home() / "Library/Logs/cmf-keeper.log"
JOURNAL_LOG = Path.home() / "Library/Logs/voice-journal.log"
DOMAIN = f"gui/{os.getuid()}"

POLL = 3
CHILD_RESTART = 10
DEAF_AFTER, ADB_RESTART_GAP = 60, 300
HUNG_LIMIT = 2
SYNC_EVERY = 60

CHILDREN = {"macropad": ["macropad.py", "--serve"], "otp_watcher": ["otp_watcher.py"]}


def run_adb(*args):
    return subprocess.run(["adb", *args], capture_output=True, text=True, errors="replace", timeout=10).stdout


def start_child(name, run=subprocess.Popen):
    # Discarded rather than logged, so no bug in the OTP watcher can ever put a message on disk.
    return run([sys.executable, *CHILDREN[name]], cwd=HERE, stdin=subprocess.DEVNULL,
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def pull_stamps():
    """Collect location stamps saved while away, without making the connection loop wait."""
    subprocess.Popen([sys.executable, str(HERE / "telemetry/telemetry.py"), "pull"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def sync_journal():
    """Move finished voice recordings here and file them. Returns the process, which can run for minutes."""
    with open(JOURNAL_LOG, "a") as log:
        return subprocess.Popen([sys.executable, str(HERE / "voice-journal/journal_sync.py")],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log)


def log_line(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)


def parse_devices(output):
    return dict(line.split("\t")[:2] for line in output.splitlines() if "\t" in line)


class Keeper:
    def __init__(self, hardware, adb=run_adb, start=start_child, clock=time.monotonic, log=log_line,
                 pull=pull_stamps, sync=sync_journal):
        self._ours = re.compile(rf"adb-{re.escape(hardware)}-")
        self._adb, self._start, self._clock, self._log, self._pull = adb, start, clock, log, pull
        self._sync, self._syncing, self._synced = sync, None, None
        self._online = None
        self._reported = None
        self._missing_since = self._adb_restarted = None
        self._hangs = 0
        self.children, self._started = {}, {}

    def step(self):
        try:
            online = self._connect()
            if online:
                self._open_tunnel(online)
            self._hangs = 0
        except subprocess.TimeoutExpired:
            online = None
            self._hangs += 1
            if self._hangs >= HUNG_LIMIT:
                self._restart_adb("adb stopped answering")
        if bool(online) != bool(self._online):
            self._log("phone online" if online else "phone offline")
            if online:
                self._pull()
                self._synced = None
        self._online = online
        if online:
            self._collect_recordings()
        if online or self.children:
            self._tend_children()

    def _collect_recordings(self):
        now = self._clock()
        if self._syncing and self._syncing.poll() is None:
            return
        if self._synced is None or now - self._synced >= SYNC_EVERY:
            self._synced, self._syncing = now, self._sync()

    def _connect(self):
        """The phone's serial if it is usable, after trying to make it so."""
        devices = parse_devices(self._adb("devices"))
        online = None
        for serial, state in devices.items():
            if not self._ours.match(serial):
                continue
            if state == "device":
                online = online or serial
            elif state == "offline":
                self._adb("disconnect", serial)
        if online:
            self._missing_since = self._reported = None
            return online

        services = [line.split("\t") for line in self._adb("mdns", "services").splitlines()]
        names = [parts[0] for parts in services
                 if len(parts) >= 3 and "_adb-tls-connect._tcp" in parts[1] and self._ours.match(parts[0])]
        for name in names:
            # By name rather than address: the address and port change, and phone.py picks the phone by name.
            serial = f"{name}._adb-tls-connect._tcp"
            answer = self._adb("connect", serial).strip()
            # adb reports success even when it fails, so look at the list instead.
            if parse_devices(self._adb("devices")).get(serial) == "device":
                self._missing_since = self._reported = None
                return serial
            if self._reported != serial:
                self._reported = serial
                self._log(f"connecting failed: {answer}")

        now = self._clock()
        self._missing_since = self._missing_since if self._missing_since is not None else now
        # After sleep or a network change adb can stop hearing announcements until it is restarted.
        in_use = any(state == "device" for state in devices.values())
        if not names and not in_use and now - self._missing_since >= DEAF_AFTER:
            self._restart_adb("phone not heard for a while")
        return None

    def _restart_adb(self, reason):
        now = self._clock()
        if self._adb_restarted is not None and now - self._adb_restarted < ADB_RESTART_GAP:
            return
        self._adb_restarted = now
        self._log(f"restarting adb: {reason}")
        try:
            self._adb("kill-server")
        except subprocess.TimeoutExpired:
            self._log("adb did not stop when asked")

    def _open_tunnel(self, serial):
        if f"tcp:{PORT} " not in self._adb("-s", serial, "reverse", "--list"):
            self._adb("-s", serial, "reverse", f"tcp:{PORT}", f"tcp:{PORT}")

    def _tend_children(self):
        for name in CHILDREN:
            child = self.children.get(name)
            if child and child.poll() is None:
                continue
            if child and self._clock() - self._started[name] < CHILD_RESTART:
                continue
            if child:
                self._log(f"{name} stopped with code {child.poll()}, restarting it")
            self.children[name] = self._start(name)
            self._started[name] = self._clock()

    def close(self):
        running = [child for child in self.children.values() if child.poll() is None]
        for child in running:
            child.terminate()
        for child in running:
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()


def run():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    if not PHONE_FILE.exists():
        sys.exit("No phone chosen yet. Connect it once, then run `cmf_keeper.py install`.")
    keeper = Keeper(PHONE_FILE.read_text().strip())
    log_line("keeper started")
    try:
        while True:
            keeper.step()
            time.sleep(POLL)
    finally:
        keeper.close()
        log_line("keeper stopped")


def agent_plist():
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(HERE / "cmf_keeper.py"), "run"],
        "WorkingDirectory": str(HERE),
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    })


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def running_pid():
    found = re.search(r"^\tpid = (\d+)", launchctl("print", f"{DOMAIN}/{LABEL}").stdout, re.M)
    return found and int(found[1])


def start():
    if not AGENT.exists():
        sys.exit("Not installed. Run `cmf_keeper.py install`.")
    if not running_pid():
        result = launchctl("bootstrap", DOMAIN, str(AGENT))
        if result.returncode:
            sys.exit(f"error: {result.stderr.strip()}")


def stop():
    launchctl("bootout", f"{DOMAIN}/{LABEL}")
    # launchd refuses to load it again until the old one is fully gone.
    for _ in range(100):
        if launchctl("print", f"{DOMAIN}/{LABEL}").returncode:
            return
        time.sleep(0.1)


def install():
    phone = lab.attached(run_adb("devices", "-l"), lab.load().model)
    if phone:
        PHONE_FILE.write_text(run_adb("-s", phone[0], "shell", "getprop ro.serialno").strip())
    elif not PHONE_FILE.exists():
        sys.exit("Connect the phone first, so it can be recognised later. With several attached, name one in config.toml.")
    stop()
    AGENT.write_bytes(agent_plist())
    start()


def status():
    pid = running_pid()
    print(f"Keeper    {f'running (pid {pid})' if pid else 'stopped'}")
    hardware = PHONE_FILE.read_text().strip() if PHONE_FILE.exists() else None
    online = hardware and any(serial.startswith(f"adb-{hardware}-") and state == "device"
                              for serial, state in parse_devices(run_adb("devices")).items())
    print(f"Phone     {'online' if online else 'offline'}")
    children = subprocess.run(["pgrep", "-fl", "-P", str(pid or 0)], capture_output=True, text=True).stdout
    for name, label in (("macropad", "Macro pad"), ("otp_watcher", "OTP watch")):
        print(f"{label} {'running' if name in children else 'stopped'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = {"install": install, "status": status, "start": start, "stop": stop,
                "restart": lambda: (stop(), start()), "run": run}
    parser.add_argument("command", choices=commands)
    commands[parser.parse_args().command]()


if __name__ == "__main__":
    main()
