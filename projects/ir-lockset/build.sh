#!/bin/bash
set -eu
cd "$(dirname "$0")"
mkdir -p build/ir
svf=${SVF_ROOT:-"$HOME/SVF"}
svfb=${SVF_BUILD:-"$svf/Release-build"}
clang++-18 $(llvm-config-18 --cxxflags) -UNDEBUG -O1 \
 -I"$svf/svf/include" -I"$svf/svf-llvm/include" -I"$svfb" -I"$svfb/include" \
 "-DSVF_INSTALL_EXTAPI_BC=\"$svfb/lib/extapi.bc\"" facts.cpp \
 -Wl,--start-group "$svfb/lib/libSvfLLVM.a" "$svfb/lib/libSvfCore.a" -Wl,--end-group \
 $(llvm-config-18 --ldflags --libs --system-libs) -lz3 -o build/lock-facts
