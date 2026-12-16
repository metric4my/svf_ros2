#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
out=build/member_return
mkdir -p "$out"
clang++-18 -std=c++17 -O0 -g -emit-llvm -c "$PWD/tests/member_return.cpp" -o "$out/user.bc"
python3 -B ../ros2-race-stub/analyze.py "$out/user.bc" --sources "$PWD/tests" --output "$out/result.json"
python3 -B analyze.py "$out/result.json" "$out"
python3 -B check_member_return.py
