#!/bin/zsh
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
CONFIG=${1:-release}
APP="$HOME/Applications/Jarvis.app"
mkdir -p "$HOME/Applications"
rm -rf "$ROOT/build/Jarvis.app"
KC="$ROOT/.signing/jarvis-dev.keychain-db"
IDENTITY="Jarvis Local Dev"

cd "$ROOT/app"
swift build -c "$CONFIG" 2>&1 | grep -v "^warning: " | grep -E "error|warning:|Compiling|Build complete" | grep -v "Compiling" || true
BIN="$(swift build -c "$CONFIG" --show-bin-path)/Jarvis"
[[ -x "$BIN" ]] || { echo "build failed"; exit 1; }

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/Jarvis"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>ai.jarvis.app</string>
  <key>CFBundleName</key><string>Jarvis</string>
  <key>CFBundleDisplayName</key><string>Jarvis</string>
  <key>CFBundleExecutable</key><string>Jarvis</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>26.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppleEventsUsageDescription</key><string>Jarvis controls apps on your behalf when you ask it to.</string>
  <key>NSMicrophoneUsageDescription</key><string>Jarvis listens while its command bar is open so you can talk to it. Speech is recognized on this Mac.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Jarvis turns what you say into text on this Mac.</string>
  <key>JarvisBrainDir</key><string>$ROOT/brain</string>
</dict>
</plist>
EOF

"$ROOT/scripts/setup-signing.sh"
if ! security list-keychains -d user | grep -q "jarvis-dev.keychain-db"; then
  CURRENT=($(security list-keychains -d user | tr -d '"'))
  security list-keychains -d user -s "${CURRENT[@]}" "$KC"
fi
security unlock-keychain -p "$(<"$ROOT/.signing/keychain-pass")" "$KC"

ENT="$ROOT/build/Jarvis.entitlements"
mkdir -p "$ROOT/build"
cat > "$ENT" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>com.apple.security.device.audio-input</key><true/>
  <key>com.apple.security.automation.apple-events</key><true/>
</dict>
</plist>
PLIST
codesign --force --options runtime --entitlements "$ENT" --sign "$IDENTITY" --keychain "$KC" --identifier ai.jarvis.app "$APP" 2>&1 | grep -v "replacing existing" || true
codesign -dv -r- "$APP" 2>&1 | grep designated
echo "built $APP"
