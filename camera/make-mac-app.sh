#!/bin/bash
# Makes "From Camera.app" in dist/. Run it on a Mac.
#   BUNDLE_ID=…   what macOS knows it by (default local.homevideo.from-camera); keep it the same,
#                 or macOS asks for its permissions again
#   SIGN_AS=…     the certificate to sign with (default: "-", only good on this Mac)
#   BINARY=…      a program that was built already (GOOS=darwin), instead of building one with Go
set -euo pipefail
cd "$(dirname "$0")"
id="${BUNDLE_ID:-local.homevideo.from-camera}"
app="dist/From Camera.app"
version="$(git rev-parse --short HEAD)"
number="$(git rev-list --count HEAD)"

rm -rf "./dist/From Camera.app"
mkdir -p "$app/Contents/MacOS"
if [ -n "${BINARY:-}" ]; then
  cp "$BINARY" "$app/Contents/MacOS/from-camera"
else
  CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags "-s -w" -o "$app/Contents/MacOS/from-camera" .
fi
chmod 755 "$app/Contents/MacOS/from-camera"
cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>$id</string>
<key>CFBundleName</key><string>From Camera</string>
<key>CFBundleExecutable</key><string>from-camera</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$version</string>
<key>CFBundleVersion</key><string>$number</string>
<key>LSMinimumSystemVersion</key><string>13.0</string>
<key>LSUIElement</key><true/>
<key>NSLocalNetworkUsageDescription</key><string>To find your camera on this Wi-Fi and copy its photos.</string>
</dict></plist>
PLIST
plutil -lint "$app/Contents/Info.plist"
if [ "${SIGN_AS:--}" = "-" ]; then
  codesign --force --sign - "$app"
else
  codesign --force --options runtime --timestamp --sign "$SIGN_AS" "$app"
fi
codesign --verify --strict --verbose=2 "$app"
echo "$app"
