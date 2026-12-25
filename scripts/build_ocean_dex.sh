#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${ROOT}/station-ui"
IMAGE="${PULSAR_BUILDER_IMAGE:-pulsar-builder:latest}"

docker run --rm -v "${SRC}:/src" -v android-sdk-extra:/opt/android-sdk-extra "${IMAGE}" bash /src/build_dex.sh
ls -lh "${SRC}/ocean-mp.dex"
