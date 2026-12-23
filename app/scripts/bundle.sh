#!/bin/sh
# Build Tandem.app and FixtureApp.app into app/build/.
#
#   scripts/bundle.sh                  release build, ad-hoc signature
#   LOOKOUT_CONFIG=debug scripts/bundle.sh debug build (faster, smaller disk use)
#   LOOKOUT_SIGN_ID="Developer ID Application: Name (TEAMID)" scripts/bundle.sh
#                                      Developer ID signature with hardened runtime
#                                      and a secure timestamp (ready to notarize)
#   LOOKOUT_SIGN_ID="Apple Development: Name (ID)" scripts/bundle.sh
#                                      for local use. Do NOT use an "Apple
#                                      Distribution" identity: it is App Store
#                                      only, and macOS never lists the app under
#                                      Screen Recording, so capture fails silently.
#
# Notarization is a separate, manual step (xcrun notarytool); this script never
# uploads anything.
set -eu
cd "$(dirname "$0")/.."

CONFIG="${LOOKOUT_CONFIG:-release}"
SIGN_ID="${LOOKOUT_SIGN_ID:-}"
# No identity given: use an Apple Development certificate if the keychain has one.
# Ad-hoc signatures change with every build, and macOS then drops the Screen
# Recording / Accessibility grants; a real identity keeps them across rebuilds.
# Secure timestamps are only needed (and only reachable) for Developer ID builds.
if [ -z "$SIGN_ID" ] && [ "${LOOKOUT_ADHOC:-0}" != 1 ]; then
  SIGN_ID="$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/.*"\(Apple Development: [^"]*\)".*/\1/p' | head -1)"
fi
OUT="build"

echo "==> swift build -c $CONFIG (LookoutApp, FixtureApp, lookout-client)"
swift build -c "$CONFIG" --product LookoutApp
swift build -c "$CONFIG" --product FixtureApp
swift build -c "$CONFIG" --product lookout-client
BIN="$(swift build -c "$CONFIG" --show-bin-path)"

case "$SIGN_ID" in "Developer ID"*) TS=--timestamp ;; *) TS= ;; esac

make_app() {
  name="$1"; exe="$2"; plist="$3"; ents="$4"
  app="$OUT/$name.app"
  rm -rf "$app"
  mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
  cp "$BIN/$exe" "$app/Contents/MacOS/$name"
  cp "$plist" "$app/Contents/Info.plist"
  if [ -f "Resources/$name.icns" ]; then cp "Resources/$name.icns" "$app/Contents/Resources/"; fi
  printf 'APPL????' > "$app/Contents/PkgInfo"
  if [ -n "$SIGN_ID" ]; then
    codesign --force --options runtime $TS --entitlements "$ents" --sign "$SIGN_ID" "$app"
  else
    codesign --force --options runtime --entitlements "$ents" --sign - "$app"
  fi
  codesign --verify --strict "$app"
  echo "    built $app ($(codesign -dv "$app" 2>&1 | grep -E '^(Identifier|Signature)' | tr '\n' ' '))"
}

mkdir -p "$OUT"
make_app "Tandem" LookoutApp Resources/Lookout-Info.plist Resources/Lookout.entitlements
make_app "FixtureApp" FixtureApp Resources/FixtureApp-Info.plist Resources/FixtureApp.entitlements
# Headless client next to the apps, same signature.
cp "$BIN/lookout-client" "$OUT/lookout-client"
if [ -n "$SIGN_ID" ]; then
  codesign --force --options runtime $TS --sign "$SIGN_ID" "$OUT/lookout-client"
else
  codesign --force --options runtime --sign - "$OUT/lookout-client"
fi

plutil -lint "$OUT/Tandem.app/Contents/Info.plist" "$OUT/FixtureApp.app/Contents/Info.plist" >/dev/null
echo "==> done: $OUT/Tandem.app $OUT/FixtureApp.app $OUT/lookout-client"
if [ -z "$SIGN_ID" ]; then
  echo "    ad-hoc signed; set LOOKOUT_SIGN_ID to sign with a Developer ID (then notarize with xcrun notarytool)"
fi
