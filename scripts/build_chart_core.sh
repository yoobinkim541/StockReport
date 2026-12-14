#!/usr/bin/env bash
# Build on the dashboard host: production is ARM64, development is x86-64.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
src=dashboard/series_core.c
lib=build/series_core.so
if [[ $lib -nt $src && $lib -nt scripts/build_chart_core.sh ]]; then exit 0; fi
tmp=$(mktemp build/series_core.XXXXXXXX)
trap 'rm -f "$tmp"' EXIT
cc -std=c11 -O3 -Wall -Wextra -fPIC -shared "$src" -o "$tmp"
mv -f "$tmp" "$lib"
