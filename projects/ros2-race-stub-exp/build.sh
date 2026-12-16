#!/usr/bin/env bash
set -eu
root=$(cd "$(dirname "$0")" && pwd)
svf=${SVF_ROOT:-"$HOME/SVF"}
build=${SVF_BUILD:-"$svf/Release-build"}
out=${1:-"$root/build"}
mkdir -p "$out"
python3 -B "$root/tools/probe.py" "$out"
clang++-18 $(llvm-config-18 --cxxflags) -UNDEBUG -O1 \
  -I"$svf/svf/include" -I"$svf/svf-llvm/include" -I"$build" -I"$build/include" \
  "-DSVF_INSTALL_EXTAPI_BC=\"$build/lib/extapi.bc\"" "$root/src/facts.cpp" \
  -Wl,--start-group "$build/lib/libSvfLLVM.a" "$build/lib/libSvfCore.a" -Wl,--end-group \
  $(llvm-config-18 --ldflags --libs --system-libs) -lz3 -o "$out/svf-facts"
clang++-18 $(llvm-config-18 --cxxflags) -O1 "$root/src/stub_pass.cpp" \
  $(llvm-config-18 --ldflags --libs --system-libs) -o "$out/stub-pass"
