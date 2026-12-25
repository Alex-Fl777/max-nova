#!/bin/bash
set -euo pipefail
export PATH=/opt/android-sdk/cmdline-tools/latest/bin:$PATH
EXTRA=/opt/android-sdk-extra
if [ ! -f "$EXTRA/platforms/android-28/android.jar" ] || [ ! -x "$EXTRA/build-tools/34.0.0/d8" ]; then
    yes | sdkmanager --sdk_root="$EXTRA" "platforms;android-28" "build-tools;34.0.0"
fi
ANDROID_JAR="$EXTRA/platforms/android-28/android.jar"
BUILD_TOOLS="$EXTRA/build-tools/34.0.0"
TMP=$(mktemp -d)
trap "rm -rf $TMP" EXIT
javac -source 8 -target 8 -bootclasspath "$ANDROID_JAR:$BUILD_TOOLS/core-lambda-stubs.jar" -d "$TMP" /src/OceanPlay.java
"$BUILD_TOOLS/d8" --min-api 28 --lib "$ANDROID_JAR" --output "$TMP" "$TMP"/*.class
mv "$TMP/classes.dex" /src/ocean-mp.dex
ls -lh /src/ocean-mp.dex
