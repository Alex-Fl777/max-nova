#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${ROOT}/pulsar-max-src"
IMAGE="${PULSAR_BUILDER_IMAGE:-pulsar-builder:latest}"

docker run --rm -v "${SRC}:/src" -w /src "${IMAGE}" bash -c '
  NDK=$(ls -d /opt/android-sdk/ndk/* | head -n1)
  BIN=$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin
  export CC_aarch64_linux_android=$BIN/aarch64-linux-android28-clang
  export CXX_aarch64_linux_android=$BIN/aarch64-linux-android28-clang++
  export AR_aarch64_linux_android=$BIN/llvm-ar
  export CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER=$BIN/aarch64-linux-android28-clang++
  export PULSAR_SS_SRC=/src/third_party/sendspin-cpp/src
  export PULSAR_SS_BUILD=/src/build/sendspin-cpp
  export PULSAR_REQUIRE_SS=1
  export PATH=$BIN:$PATH
  cargo build --release --target aarch64-linux-android -p pulsar-max
  $BIN/llvm-strip --strip-unneeded -o /src/build/pulsar-max-stripped /src/target/aarch64-linux-android/release/pulsar-max
  ls -lh /src/build/pulsar-max-stripped
'
