# cmf-lab

![Agent Control, CmfTelemetry, VoiceTracer and CmfMag](docs/assets/hero-showcase.png)

An unrooted Android phone and a Mac, turned into a local-first lab: satellites, magnets, voice, and a real device that a coding agent can drive. Built on a Nothing CMF Phone 1 for any phone with Android 11 or newer.

| Module | What it does | Phone hardware | Start |
|---|---|---|---|
| [Auto-ADB Keeper](#auto-adb-keeper) | Keeps the phone reachable over Wi-Fi and collects what the apps saved | Wi-Fi | `python3 cmf_keeper.py install` |
| [CmfTelemetry](#cmftelemetry) | Live sky plot, radio signal and location stamps | GNSS, Wi-Fi, modem | `python3 telemetry/telemetry.py` |
| [VoiceTracer](#voicetracer) | Offline voice journal, filed as Markdown | Microphone, GNSS | `python3 voice-journal/build_app.py` |
| [CmfMag](#cmfmag) | Maps magnetic fields in 3D | Magnetometer, gyroscope, accelerometer | `python3 mag-scan/mag_scan.py` |

The pictures show the real apps and pages with made-up data. `scripts/render_demos.py` makes them.

## Agent control

![An agent installs an app, taps through it and checks a page on the phone](docs/assets/demo-agent-control.gif)

An agent installs, taps, reads the screen and checks a live page on real hardware. [Agent autonomy](docs/agent-autonomy.md) has the workflow and a `CLAUDE.md` to copy.

## CmfTelemetry

![The sky plot, a satellite's details, and privacy mode](docs/assets/demo-telemetry.gif)

Every satellite the phone hears, where it is and which spacecraft it is. Press `H` to hide your position before you share the screen.

```sh
python3 telemetry/telemetry.py install   # build the app and put it on the phone
python3 telemetry/telemetry.py           # then open http://localhost:8789
python3 telemetry/telemetry.py phone     # in another terminal, for the phone's own page
```

## VoiceTracer

![A recording on the phone becomes a journal entry on the Mac](docs/assets/demo-voicetracer.gif)

Tap the Quick Settings tile and talk. The Mac collects the recording, checks its SHA-256, transcribes it with Whisper, and files it by week.

```sh
python3 voice-journal/build_app.py
python3 cmf_keeper.py install            # collects recordings from then on
```

Settings are in [`voice-journal/config.example.toml`](voice-journal/config.example.toml).

## CmfMag

![A phone sweeps past a magnet and the field appears around it](docs/assets/demo-magscan.gif)

Sweep the phone past a magnet, a speaker or a wall, and see the field it leaves. The webcam follows two tags on the phone's screen to know where each reading was taken.

```sh
python3 mag-scan/build_app.py
python3 mag-scan/mag_scan.py             # then open http://localhost:8791 and press Z
```

Set your screen's size in `config.toml` first, because distance is measured by it.

## Auto-ADB Keeper

Wireless debugging switches off when Wi-Fi drops. CmfTelemetry's Auto-ADB switches it back on from the phone, and the keeper reconnects from the Mac.

```sh
python3 cmf_keeper.py install            # runs at every login
python3 cmf_keeper.py status
```

## Also here

- `macropad.py` turns the phone into a macro pad for the Mac. The keeper serves it, and `python3 macropad.py phone` opens it.
- `autofix.py` keeps a report when a pad button fails. If you turn it on in `config.toml`, Claude Code tries one fix and leaves it uncommitted for you to review.
- `otp_watcher.py` copies login codes to the clipboard, and never saves or prints them.
- `sonar.py` reads hand gestures with a tone too high to hear.
- `minesweeper_bot.py` and `dino_bot.py` play games, tuned to a 1080×2400 screen.

## Setup

### Install the tools

```sh
brew install --cask android-platform-tools
brew install scrcpy ffmpeg openjdk python
echo 'export PATH="$(brew --prefix)/opt/openjdk/bin:$PATH"' >> ~/.zshrc && exec zsh
```

You need no Android Studio, Gradle or SDK. The first build downloads `aapt2`, D8, the signer and the Android framework, and checks each against a pinned checksum.

### Get the code

Clone this repository, then in its folder:

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
scripts/doctor.sh
```

`doctor.sh` prints the command for anything still missing.

### Connect the phone

1. In Settings > About phone, tap the build number seven times.
2. In Developer options, turn on Wireless debugging.
3. Tap "Pair device with pairing code", and on the Mac run `adb pair <address>:<port>` with the code shown.
4. Run `adb devices`. If the phone is not listed, run `adb connect` with the address on the Wireless debugging screen.

### Let the phone reconnect by itself

`telemetry.py install` does this for you. It is one permission, and one exemption from Doze:

```sh
adb shell pm grant com.cmflab.telemetry android.permission.WRITE_SECURE_SETTINGS
adb shell cmd deviceidle whitelist +com.cmflab.telemetry
```

Then turn on Auto-ADB in the app.

### Keep taps out of private apps

```sh
python3 phone.py scan-blocked
```

This lists your banking, shopping and messaging apps in `blocked_apps.json`. Until that file exists, `phone.py` refuses to tap anything.

### Choose a phone, if you have several

```sh
cp config.example.toml config.toml
```

### Run the tests

```sh
python3 -m pytest -q
```

They need no phone.

## How it is built

**Zero Gradle.** [`telemetry/android/build.py`](telemetry/android/build.py) runs `aapt2`, `javac`, D8 and the signer, and nothing else. It makes a signing key on the first build; keep that file, because Android accepts updates only from the same key.

**Pure black.** Every screen is `#000000` with hairlines and white text, so an OLED panel lights only what you read.

**No internet permission.** No app here can send anything anywhere. Data leaves the phone over adb, to your Mac.

## Make the pictures again

```sh
pip install -r scripts/requirements-demos.txt && playwright install chromium
python3 scripts/render_demos.py film     # once, with a phone attached
python3 scripts/render_demos.py
```

## Licence

[MIT](LICENSE). Place names come from [GeoNames](https://www.geonames.org) under CC BY 4.0, and are downloaded rather than included.
