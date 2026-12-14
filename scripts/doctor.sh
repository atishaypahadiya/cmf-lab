#!/bin/bash
# Say what this Mac still needs, with the command that installs it. Changes nothing.
# Written for the Bash 3.2 that macOS ships.

cd "$(dirname "$0")/.." || exit 1
missing=0 absent_tools=

ok()       { printf '  ok       %s\n' "$1"; }
needed()   { printf '  MISSING  %s\n           %s\n' "$1" "$2"; missing=$((missing + 1)); }
optional() { printf '  optional %s\n           %s\n' "$1" "$2"; }
has()      { command -v "$1" >/dev/null 2>&1; }

[ "$(uname)" = Darwin ] || { echo "cmf-lab needs macOS: it drives the pointer, clipboard and camera through Apple's frameworks."; exit 1; }

echo "Needed"
has brew && ok brew || needed brew "See https://brew.sh"
has adb && ok adb || needed adb "brew install --cask android-platform-tools"
has scrcpy && ok scrcpy || needed scrcpy "brew install scrcpy"
has ffmpeg && ok ffmpeg || needed ffmpeg "brew install ffmpeg"

# macOS has a /usr/bin/javac that only asks you to install Java, so run it rather than look for it.
if javac -version >/dev/null 2>&1 && java -version >/dev/null 2>&1 && has keytool; then
  release=$(javac -version 2>&1 | sed -E 's/^javac ([0-9]+).*/\1/')
  if [ "$release" -ge 17 ]; then ok "Java $release"; else needed "Java 17 or newer (found $release)" "brew install openjdk"; fi
elif [ -x "$(brew --prefix 2>/dev/null)/opt/openjdk/bin/javac" ]; then
  needed "Java on your PATH" "echo 'export PATH=\"$(brew --prefix)/opt/openjdk/bin:\$PATH\"' >> ~/.zshrc && exec zsh"
else
  needed "Java 17 or newer" "brew install openjdk && echo 'export PATH=\"\$(brew --prefix)/opt/openjdk/bin:\$PATH\"' >> ~/.zshrc && exec zsh"
fi

if python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
  ok "$(python3 --version)"
  absent=$(python3 - <<'PYTHON'
import re
from importlib.metadata import PackageNotFoundError, version
for line in open("requirements.txt"):
    name = re.match(r"[\w.-]+", line)
    try:
        name and version(name[0])
    except PackageNotFoundError:
        print(name[0], end=" ")
PYTHON
)
  if [ -z "$absent" ]; then ok "Python packages"; else
    needed "Python packages: $absent" "python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt"
  fi
else
  needed "Python 3.11 or newer" "brew install python"
fi

echo
echo "Android SDK build-tools (not needed: telemetry/android/build.py fetches its own, pinned by checksum)"
sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}}
for tool in aapt2 d8 zipalign apksigner; do
  found=$(command -v "$tool" || ls "$sdk"/build-tools/*/"$tool" "$(brew --prefix 2>/dev/null)"/share/android-commandlinetools/build-tools/*/"$tool" 2>/dev/null | tail -1)
  if [ -n "$found" ]; then ok "$tool"; else absent_tools="$absent_tools $tool"; fi
done
[ -z "$absent_tools" ] || optional "$(echo $absent_tools)" 'brew install --cask android-commandlinetools && sdkmanager "build-tools;36.0.0"'

echo
echo "Voice journal"
has whisper-cli && ok whisper-cli || optional "whisper-cli, to transcribe recordings" "brew install whisper-cpp"
if ls ~/.cache/whisper.cpp/ggml-*.bin 2>/dev/null | grep -qv silero; then ok "Whisper model"; else
  optional "a Whisper model" "curl -L --create-dirs -o ~/.cache/whisper.cpp/ggml-large-v3-turbo.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin"
fi
has llama-server && ok llama-server || optional "llama-server, to tidy and name entries" "brew install llama.cpp"
[ -f voice-journal/places.tsv ] && ok "place names" || optional "place names for coordinates" "python3 voice-journal/places.py"

echo
echo "Phone"
if has adb; then
  count=$(adb devices | grep -cE '[[:space:]]device$')
  case $count in
    0) optional "no phone attached" "adb pair <address>:<port>, with the address and code from Developer options > Wireless debugging" ;;
    1) ok "1 phone attached" ;;
    *) [ -f config.toml ] && ok "$count phones attached" || optional "$count phones attached" "cp config.example.toml config.toml, then name one under model" ;;
  esac
fi
[ -f blocked_apps.json ] && ok "list of apps to keep out of" || optional "list of apps to keep out of, which taps need" "python3 phone.py scan-blocked"

echo
if [ "$missing" -eq 0 ]; then echo "Ready."; else echo "$missing missing."; exit 1; fi
