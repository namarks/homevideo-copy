#!/usr/bin/env bash
# Makes FromCamera.xcframework: the helper (library.go) for an iPhone app, for the iPhone and for the
# simulator on an Apple silicon Mac. Needs Go and Xcode. MIN_IOS is the oldest iOS of the app.
set -euo pipefail
cd "$(dirname "$0")"
min=${MIN_IOS:-18.0}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/include"
cat > "$work/include/FromCamera.h" <<'H'
/* Works until `in` ends; speaks and hears lines of JSON (helper.go). Closes both. */
int FromCameraHelper(int in, int out);
H
cat > "$work/include/module.modulemap" <<'M'
module FromCamera { header "FromCamera.h" export * link "resolv" link framework "Security" link framework "CoreFoundation" }
M
args=()
for kind in iphoneos iphonesimulator; do
  target=arm64-apple-ios$min; [ $kind = iphoneos ] || target+=-simulator
  sdk=$(xcrun --sdk $kind --show-sdk-path)
  CGO_ENABLED=1 GOOS=ios GOARCH=arm64 CC="$(xcrun --sdk $kind --find clang)" \
    CGO_CFLAGS="-isysroot $sdk -target $target" CGO_LDFLAGS="-isysroot $sdk -target $target" \
    go build -tags camera_library -buildmode=c-archive -trimpath -buildvcs=false -ldflags "-s -w" \
    -o "$work/$kind/libFromCamera.a" .
  # (That it can be linked; the simulator's can be run as well, see the workflow.)
  "$(xcrun --sdk $kind --find clang)" -isysroot "$sdk" -target "$target" -I "$work/include" smoke/library.c \
    "$work/$kind/libFromCamera.a" -lresolv -framework Security -framework CoreFoundation -o "smoke/$kind"
  args+=(-library "$work/$kind/libFromCamera.a" -headers "$work/include")
done
rm -rf FromCamera.xcframework
xcodebuild -create-xcframework "${args[@]}" -output FromCamera.xcframework
