set -eu
cd "$(dirname "$0")"
stub=../ros2-race-stub
for name in race_node_bind case2 twist_mux; do
    case "$name" in
        race_node_bind) src=../../benchmarks/ros2/data-race ;;
        case2) src=../../experiments/svf/case2-timer-completed-x74rYu/original ;;
        twist_mux) src=../../benchmarks/ros2/real-world/twist_mux ;;
    esac
    mkdir -p "build/$name"
    python3 -B "$stub/analyze.py" "$stub/build/regression/$name/user.bc" \
        --sources "$(realpath "$src")" --output "$PWD/build/$name/result.json"
done
