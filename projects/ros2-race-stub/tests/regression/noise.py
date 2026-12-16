"""Exercise actual CFG, escaped/local stack objects and log policy through the CLI."""
import json
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root/"src"))
from analysis import overlap

def run(name, flags=(), options=()):
    dest = root/"build/noise"/name
    dest.mkdir(exist_ok=True,parents=True)
    src = Path(__file__).with_suffix(".cpp").resolve()
    bc = dest/"user.bc"
    subprocess.run(["clang++-18","-std=c++17","-O0","-g","-emit-llvm","-c",*flags,src,"-o",bc],check=True)
    subprocess.run([sys.executable,root/"analyze.py",bc,"--sources",src.parent,
                    "--output",dest/"result.json",*options],check=True)
    report = json.loads((dest/"result.json").read_bytes())
    summary = report["filter_summary"]
    assert summary["before"] == sum(summary["removed"].values()) + report["candidate_count"]
    sites = report["access_sites"]
    def line(i):
        return sites[i]["source"].get("line")
    pairs = {(line(a),line(b)) for _,a,b,_ in report["candidates"]}
    assert (17,8) in pairs and (19,33) in pairs
    assert (13,13) not in pairs and (16,16) in pairs
    assert summary["removed"]["confined_self"] > 0
    assert ((17,7) in pairs) == bool(flags)
    assert ((18,34) in pairs) == bool(options)
    assert bool(summary["removed"]["logging_global"]) == (not options)
    return report["instrumented_sha256"]

if __name__ == "__main__":
    expected = run("default")
    assert run("keep",options=["--keep-log-globals"]) == expected
    assert run("custom",options=["--ignore-log-global","stdout"]) == expected
    run("loop",flags=["-DLOOP"])
    a = dict(ptr="a",size=-1,unbounded=True)
    b = dict(ptr="b",size=4)
    assert overlap(a,b,{},{"a":{1},"b":{2}}) is None
    assert overlap(a,b,{},{"a":{1},"b":{1}})=="unknown assignment effect"
    assert overlap(a,b,{},{"a":set(),"b":{2}})=="unknown assignment effect"
    print("PASS noise guardrails")
