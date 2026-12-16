set -eu
cd "$(dirname "$0")"
out=build/guards
mkdir -p "$out"
flags=()
for dir in /opt/ros/jazzy/include/*/; do flags+=("-I$dir"); done
clang++-18 -std=c++17 -O0 -g "${flags[@]}" -emit-llvm -c "$PWD/fixtures/guards.cpp" -o "$out/user.bc"
python3 -B ../ros2-race-stub/analyze.py "$out/user.bc" --sources "$PWD/fixtures" --output "$out/result.json"
out=build/same
mkdir -p "$out"
sed -e 's/SharedPtr timer_;/SharedPtr timer_, timer2_; rclcpp::CallbackGroup::SharedPtr g1_, g2_;/' \
 -e 's/timer_ = create_wall_timer\(.*left, this)\));/g1_ = create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive); timer_ = create_wall_timer\1, g1_);/' \
 -e 's/timer_ = create_wall_timer\(.*right, this)\));/g2_ = create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive); timer2_ = create_wall_timer\1, g2_);/' \
 -e 's/b->start_right/a->start_right/' -e 's/  auto b = .*/ /' -e 's/  exec.add_node(b);/ /' fixtures/guards.cpp > "$out/same.cpp"
clang++-18 -std=c++17 -O0 -g "${flags[@]}" -emit-llvm -c "$PWD/$out/same.cpp" -o "$out/user.bc"
python3 -B ../ros2-race-stub/analyze.py "$out/user.bc" --sources "$PWD/$out" --output "$out/result.json"
out=build/stack
mkdir -p "$out"
sed -e 's/auto a = std::make_shared<GuardNode>("a");/GuardNode a("a");/' \
    -e 's/a->start/a.start/' -e 's/add_node(a)/add_node(a.get_node_base_interface())/' \
    build/same/same.cpp > "$out/stack.cpp"
clang++-18 -std=c++17 -O0 -g "${flags[@]}" -emit-llvm -c "$PWD/$out/stack.cpp" -o "$out/user.bc"
python3 -B ../ros2-race-stub/analyze.py "$out/user.bc" --sources "$PWD/$out" --output "$out/result.json"
