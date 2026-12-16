set -eu
cd "$(dirname "$0")"
mkdir -p build/ir
clang++-18 -std=c++17 -O0 -g -c -emit-llvm "$PWD/tests/ir.cpp" -o build/ir/user.bc
python3 -B ../ros2-race-stub/analyze.py build/ir/user.bc --sources "$PWD/tests" --output build/ir/result.json
llvm-dis-18 build/ir/instrumented.bc -o build/ir/check.ll
