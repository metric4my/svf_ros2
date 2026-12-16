#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
out=build/sound
mkdir -p "$out"
# Check the opaque library witness links, but do not execute intentionally racy code.
clang++-18 -std=c++17 -pthread tests/adversarial.cpp support/external.cpp -o "$out/witness"
clang++-18 -std=c++17 -O0 -g -emit-llvm -c "$PWD/tests/adversarial.cpp" -o "$out/user.bc"
python3 -B ../ros2-race-stub/analyze.py "$out/user.bc" --sources "$PWD/tests" --output "$out/result.json"
python3 -B analyze.py "$out/result.json" "$out/hardened"
python3 -B adversarial.py
