"""Build fresh user-only modules for integration regressions."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess as sp

root = Path(__file__).resolve().parents[2]
workspace = root.parents[1]
out = root/"build/regression"
bench = workspace/"benchmarks/ros2"
official = bench/"official-examples/rclcpp"
twist = bench/"real-world/twist_mux"
cbg = official/"executors/cbg_executor"
case2 = workspace/"experiments/svf/case2-timer-completed-x74rYu/original"
cases = {
    "minimal_timer": [official/"timers/minimal_timer/member_function.cpp"],
    "race_node_bind": [bench/"data-race/race_node_bind.cpp"],
    "minimal_subscriber": [official/"topics/minimal_subscriber/member_function.cpp"],
    "minimal_service": [official/"services/minimal_service/main.cpp"],
    "cbg_executor": [cbg/"src/ping_pong.cpp", *sorted((cbg/"src/examples_rclcpp_cbg_executor").glob("*.cpp"))],
    "twist_mux": [twist/"src"/(name+".cpp") for name in ("twist_mux_node","twist_mux","twist_mux_diagnostics")],
    "twist_marker": [twist/"src/twist_marker.cpp"],
    "case2": list(case2.glob("*.cpp")),
    "runtime_subscription": [root/"tests/regression/runtime_subscription.cpp"],
    "external": [root/"tests/regression/external.cpp"],
    "shared": [root/"tests/gate/shared.cpp"],
    "pthread": [root/"tests/threads.cpp"],
    **{f"groups{i}": [root/"tests/timers.cpp"] for i in (0,1,2,3,4,5)},
}

def source_root(name):
    if name == "cbg_executor": return cbg
    return twist if name.startswith("twist_") else cases[name][0].parent

def compile_case(name):
    dest = out/name
    dest.mkdir(parents=True, exist_ok=True)
    inc = [p for p in sorted(Path("/opt/ros/jazzy/include").iterdir()) if p.is_dir()]
    inc += [cbg/"include", twist/"include", workspace/"experiments/svf/twist-mux-4.5.0/deps/diagnostic_updater/include"]
    objects = []
    for src in cases[name]:
        obj = dest/(src.stem+".bc" if len(cases[name])>1 else "user.bc")
        sp.run(["clang++-18","-g","-O0","-std=c++17","-emit-llvm","-c",
                *["-I"+str(p) for p in inc],*(["-DVARIANT="+name[-1]] if name.startswith("groups") else []),
                src,"-o",obj],check=True)
        objects.append(obj)
    if len(objects)>1:
        sp.run(["llvm-link-18",*objects,"-o",dest/"user.bc"],check=True)

if __name__=="__main__":
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(compile_case, cases))
