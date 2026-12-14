#!/usr/bin/env python3
"""Build CmfMag and put it on the phone, using the tools and key that build CmfTelemetry."""

import importlib.util
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAB = HERE.parent


def build():
    # Loaded by path because telemetry's folder is called `android`, which is no package name to import.
    spec = importlib.util.spec_from_file_location("telemetry_build", LAB / "telemetry/android/build.py")
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    return tools.build(HERE / "app").rename(HERE / "app/build/CmfMag.apk")


def install(serial):
    result = subprocess.run(["adb", "-s", serial, "install", "-r", str(build())], capture_output=True, text=True)
    if "Success" not in result.stdout:
        raise SystemExit(f"Not installed: {(result.stderr or result.stdout).strip()}")


if __name__ == "__main__":
    sys.path.insert(0, str(LAB))
    from phone import Phone
    install(Phone().serial)
    print("Installed.")
