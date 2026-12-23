#!/bin/sh
# Run the Swift test suite.
#
# When the Command Line Tools ship swift-testing (Testing.framework), build and
# run the tests with the CLT compiler, whatever xcode-select points at: an older
# Xcode's compiler cannot load a newer CLT Testing.framework ("module compiled
# with Swift 6.3.3 cannot be imported by the Swift 6.2.3 compiler").
#
# SwiftPM's synthesised test runner does not get the test targets' -F flag, so
# without the framework path on every target it compiles `#if canImport(Testing)`
# to nothing and "runs" zero tests with exit 0. lib_TestingInterop.dylib needs
# its own rpath. The CLT build uses its own .build-clt so it never mixes objects
# with the Xcode-built app in .build.
#
# Extra arguments go to swift test (for example: scripts/test.sh --filter ParserTests).
set -eu
cd "$(dirname "$0")/.."
CLT=/Library/Developer/CommandLineTools
CLT_FW=$CLT/Library/Developer/Frameworks
CLT_LIB=$CLT/Library/Developer/usr/lib
if [ -d "$CLT_FW/Testing.framework" ]; then
  DEVELOPER_DIR=$CLT exec swift test \
    --scratch-path .build-clt \
    -Xswiftc -F -Xswiftc "$CLT_FW" \
    -Xlinker -rpath -Xlinker "$CLT_FW" \
    -Xlinker -rpath -Xlinker "$CLT_LIB" \
    "$@"
fi
exec swift test "$@"
