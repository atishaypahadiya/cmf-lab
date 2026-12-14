"""Build the phone app without the Android SDK or Gradle, from four pinned files."""

import hashlib
import shutil
import subprocess
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = Path.home() / "Library/Caches/cmf-telemetry"
GOOGLE = "https://dl.google.com/android/maven2/com/android/tools"
TOOLS = {
    "aapt2.jar": (f"{GOOGLE}/build/aapt2/9.5.3-16666295/aapt2-9.5.3-16666295-osx.jar",
                  "a43df4c45549e8a877a8d61b130ee255669eec8a36064f2fc8cd58206457f2a3"),
    "r8.jar": (f"{GOOGLE}/r8/9.6.1/r8-9.6.1.jar",
               "1067d4bb884a065f7a73119e8adbfecfe260d5c53018a4cb4f2592061cbf62a2"),
    "apksig.jar": (f"{GOOGLE}/build/apksig/9.5.3/apksig-9.5.3.jar",
                   "7ae2e5980c77d853e3513074ee7c822bbdcdcde1668889d17faa7fe8bc8aa821"),
    # The Android 16 framework itself, so it also compiles calls to hidden methods that would fail on the phone.
    "android.jar": ("https://repo1.maven.org/maven2/org/robolectric/android-all/16-robolectric-13921718/"
                    "android-all-16-robolectric-13921718.jar",
                    "8b74a0a137330658d2f33f0dc715d42734f74ba8b2d7014fc2e95aa40d3f682d"),
}
PACKAGE = "com.cmflab.telemetry"
# Android 11 is where Wireless debugging began.
MIN_SDK, TARGET_SDK = "30", "36"


def fetch_tools():
    CACHE.mkdir(parents=True, exist_ok=True)
    for name, (url, digest) in TOOLS.items():
        path = CACHE / name
        if not path.exists():
            partial = path.with_suffix(".part")
            with urllib.request.urlopen(url) as reply, open(partial, "wb") as file:
                shutil.copyfileobj(reply, file)
            partial.rename(path)
        with open(path, "rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                path.unlink()
                raise SystemExit(f"{name} does not match its checksum. Run again to download it afresh.")
    aapt2 = CACHE / "aapt2"
    if not aapt2.exists():
        with zipfile.ZipFile(CACHE / "aapt2.jar") as jar:
            jar.extract("aapt2", CACHE)
        aapt2.chmod(0o755)


def run(*command):
    result = subprocess.run(list(map(str, command)), capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f"{Path(str(command[0])).name} failed:\n{result.stdout}{result.stderr}")


def build(project=HERE):
    fetch_tools()
    out, android = project / "build", CACHE / "android.jar"
    shutil.rmtree(out, ignore_errors=True)
    (out / "classes").mkdir(parents=True)
    unsigned, signed, keystore = out / "unsigned.apk", out / "CmfTelemetry.apk", HERE / "app.keystore"

    run(CACHE / "aapt2", "compile", "--dir", project / "res", "-o", out / "res.zip")
    run(CACHE / "aapt2", "link", "-I", android, "--manifest", project / "AndroidManifest.xml", "-o", unsigned,
        "--java", out / "gen", "--min-sdk-version", MIN_SDK, "--target-sdk-version", TARGET_SDK, out / "res.zip")
    run("javac", "--release", "17", "-Xlint:-options", "-cp", android, "-d", out / "classes",
        *sorted((project / "src").rglob("*.java")), *sorted((out / "gen").rglob("*.java")))
    run("java", "-cp", CACHE / "r8.jar", "com.android.tools.r8.D8", "--release", "--lib", android,
        "--min-api", MIN_SDK, "--output", out, *sorted((out / "classes").rglob("*.class")))
    with zipfile.ZipFile(unsigned, "a", zipfile.ZIP_DEFLATED) as apk:
        apk.write(out / "classes.dex", "classes.dex")
    if not keystore.exists():
        # Android accepts updates only from the same key, so this file has to survive rebuilds.
        run("keytool", "-genkeypair", "-keystore", keystore, "-storetype", "PKCS12", "-storepass", "android",
            "-alias", "app", "-keyalg", "EC", "-groupname", "secp256r1", "-validity", "10000", "-dname", "CN=cmf-lab")
    run("java", "-cp", CACHE / "apksig.jar", HERE / "Sign.java", unsigned, signed, keystore)
    return signed


def allow_auto_adb(phone):
    phone.shell(f"pm grant {PACKAGE} android.permission.WRITE_SECURE_SETTINGS")
    # Without this, deep sleep holds back the wake-up that follows a Wi-Fi drop.
    phone.shell(f"cmd deviceidle whitelist +{PACKAGE}")


def install(phone):
    apk = build()
    print("Installing on the phone. If it asks about an unknown app, answer there.", flush=True)
    # -g grants what the manifest asks for: precise location and notifications.
    result = subprocess.run(["adb", "-s", phone.serial, "install", "-r", "-g", str(apk)], capture_output=True, text=True)
    if "Success" not in result.stdout:
        raise SystemExit(f"Not installed: {(result.stderr or result.stdout).strip()}")
    allow_auto_adb(phone)
    print("Installed.")
