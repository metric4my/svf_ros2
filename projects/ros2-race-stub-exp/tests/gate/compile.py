from pathlib import Path
import subprocess
root = Path(__file__).resolve().parents[2]
flags = [f"-I{p}" for p in sorted(Path("/opt/ros/jazzy/include").iterdir()) if p.is_dir()]
for case in ("timer", "timer_sync", "thread", "shared"):
    dest = root / "build/gate" / case
    dest.mkdir(parents=True, exist_ok=True)
    src = root / "tests/gate" / (case.split("_")[0] + ".cpp")
    subprocess.run(["clang++-18", "-std=c++17", "-O0", "-g", *flags,
                    *(["-DSYNC"] if case == "timer_sync" else []),
                    "-emit-llvm", "-c", src, "-o", dest/"user.bc"], check=True)
