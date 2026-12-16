set -euo pipefail
cd "$(dirname "$0")"
flags=()
for d in /opt/ros/jazzy/include/*/; do flags+=("-I$d"); done
for src in "$PWD"/tests/ros2_cases/*.cpp; do
  name=$(basename "$src" .cpp)
  o="$PWD/build/ros2_cases/$name"
  mkdir -p "$o"
  echo "$name"
  clang++-18 -g -O0 -std=c++17 -emit-llvm -c "${flags[@]}" "$src" -o "$o/user.bc"
  python3 -B ../ros2-race-stub/analyze.py "$o/user.bc" --sources "$PWD/tests/ros2_cases" --output "$o/result.json"
  opt-18 -passes=verify -disable-output "$o/instrumented.bc"
  python3 -B analyze.py "$o/result.json" "$o"
done
python3 -B check_ros2.py
