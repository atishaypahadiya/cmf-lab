#!/usr/bin/env python3
"""Build VoiceTracer and put it on the phone, using the tools and key that build CmfTelemetry."""

import importlib.util
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAB = HERE.parent
PACKAGE = "com.cmflab.voicetracer"


def build():
    # Loaded by path because telemetry's folder is called `android`, which is no package name to import.
    spec = importlib.util.spec_from_file_location("telemetry_build", LAB / "telemetry/android/build.py")
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    return tools.build(HERE / "app").rename(HERE / "app/build/VoiceTracer.apk")


def install(phone):
    apk = build()
    print("Installing on the phone.", flush=True)
    # -g grants what the manifest asks for: the microphone, precise location and notifications.
    result = subprocess.run(["adb", "-s", phone.serial, "install", "-r", "-g", str(apk)], capture_output=True, text=True)
    if "Success" not in result.stdout:
        raise SystemExit(f"Not installed: {(result.stderr or result.stdout).strip()}")
    # Without this, Android may stop a long recording while the phone lies still.
    phone.shell(f"cmd deviceidle whitelist +{PACKAGE}")


if __name__ == "__main__":
    sys.path.insert(0, str(LAB))
    from phone import Phone
    install(Phone())
    print("Installed.")
