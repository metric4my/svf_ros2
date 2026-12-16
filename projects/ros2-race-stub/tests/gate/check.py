"""Run the stage-one pipeline and check facts against the serialized LLVM module."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"src"))
from analysis import path, reachable, synchronous_graph

GATE = ROOT/"build/gate"
EXTAPI = Path(os.environ.get("SVF_BUILD", Path.home()/"SVF/Release-build"))/"lib/extapi.bc"


def check_split_normal_edge(out):
    # Make the normal destination shared with one unreachable predecessor in the
    # same TU. The synthetic call must live in its own edge block.
    source = subprocess.check_output(["llvm-dis-18", out/"user.bc", "-o", "-"], text=True)
    start = re.search(r"invoke void @[^\n]*_M_start_thread[^\n]*\n\s+to label %(\w+) unwind label %(\w+)", source)
    end = source.index("\n}", start.end())
    source = source[:end] + "\nextra.predecessor:\n  br label %" + start[1] + source[end:]
    variant = out/"split-edge"
    variant.mkdir(exist_ok=True)
    inp, bc = variant/"user.bc", variant/"instrumented.bc"
    subprocess.run(["llvm-as-18", "-o", inp], input=source, text=True, check=True)
    subprocess.run([ROOT/"build/stub-pass", inp, ROOT/"tests/gate", bc, variant/"stub_metadata.json"], check=True)
    subprocess.run(["opt-18", "-passes=verify", "-disable-output", bc], check=True)
    ir = subprocess.check_output(["llvm-dis-18", bc, "-o", "-"], text=True)
    edge = re.search(r"invoke void @[^\n]*_M_start_thread[^\n]*\n\s+to label %([\w.]+) unwind label %(\w+)", ir)
    block = re.search(r"^" + re.escape(edge[1]) + r":[^\n]*\n([^\n]+)\n\s+br label %(\w+)", ir, re.M)
    assert block and "!ros2_stub_call" in block[1]
    other = re.search(r"^extra.predecessor:[^\n]*\n\s+br label %(\w+)", ir, re.M)
    assert other and other[1] == block[2] and edge[1] != other[1]


def run(case):
    out = GATE/case
    bc = out/"instrumented.bc"
    meta = out/"stub_metadata.json"
    stub = [ROOT/"build/stub-pass", out/"user.bc", ROOT/"tests/gate", bc, meta]
    subprocess.run(stub, check=True)
    digest = hashlib.sha256(bc.read_bytes()).hexdigest()
    metadata = json.loads(meta.read_bytes())
    assert metadata["instrumented_sha256"] == digest and not metadata["warnings"]
    subprocess.run(stub, check=True)
    assert hashlib.sha256(bc.read_bytes()).hexdigest() == digest
    assert metadata == json.loads(meta.read_bytes())
    subprocess.run(["opt-18", "-passes=verify", "-disable-output", bc], check=True)
    ir = subprocess.check_output(["llvm-dis-18", bc, "-o", "-"], text=True)
    (out/"instrumented.ll").write_text(ir)
    # Reconcile the inventory against definitions in the actual serialized modules.
    original = subprocess.check_output(["llvm-dis-18", out/"user.bc", "-o", "-"], text=True)
    pattern = r'^define [^\n]*?@(_ZNK?(?:6rclcpp|13rclcpp_action)[^(]+)\('
    before, after = (set(re.findall(pattern, text, re.M)) for text in (original, ir))
    assert before - after == set(metadata["pruned"]) and after == set(metadata["retained"])
    keys = dict(re.findall(r'^!(\d+) = !\{!"([^"]+:bb\d+:i\d+)"\}$', ir, re.M))
    refs = re.findall(r"!ros2\.inst_key !(\d+)", ir)
    anchors = {keys[r] for r in refs}
    assert len(anchors) == len(refs)
    with (out/"svf.log").open("w") as log:
        subprocess.run([ROOT/"build/svf-facts", "-stat=false", "-extapi="+str(EXTAPI), bc],
                       cwd=out, env=dict(os.environ, RACE_APP_ROOT=str(ROOT/"tests/gate"),
                                         RACE_FACTS=str(out/"facts.json")),
                       stdout=log, stderr=subprocess.STDOUT, check=True)
    facts = json.loads((out/"facts.json").read_bytes())
    accesses, edges, values = facts["accesses"], facts["call_edges"], facts["values"]
    assert all(a["ir_inst_key"] in anchors for a in accesses)
    assert all(e["callsite_key"] in anchors for e in edges)
    for a in accesses:
        if a["id"].endswith((".src", ".dst")):
            assert a["id"] == a["ir_inst_key"] + "." + a["access_role"]
    owner, = [v for v in values.values() if v.get("allocated_type") == "struct.Owner"
              and v["alloca"] == "main"]
    owner_id, = owner["bases"]
    graph = synchronous_graph(edges)
    main = reachable(["main"], graph)
    functions = {f["name"]: f for f in facts["functions"]}
    calls = {c["id"]: c for c in facts["calls"] + facts["library_calls"]}
    events = metadata["events"]
    assert len(events) == len({e["event_id"] for e in events}) == (2 if case == "shared" else 1)
    assert {e["callsite_key"] for e in edges if e["is_stub_edge"]} == {e["stub_key"] for e in events}
    results = []
    for event in events:
        stub_key, goal = event["stub_key"], event["target"]
        edge, = [e for e in edges if e["callsite_key"] == stub_key]
        assert edge["target"] == goal and edge["caller"] in main
        actual = calls[stub_key]["args"][0]
        actual_bases = values[actual]["bases"]
        formal = functions[goal]["formals"][0]["value"]
        assert actual_bases and set(actual_bases) <= set(values[formal]["bases"])
        entry = reachable([goal], graph)
        write, = [a for a in accesses if a["function"] in entry and
                  a["kind"] == "write" and a["size"] == 4]
        objects = [facts["object_catalog"][str(obj)] for obj in values[write["ptr"]]["objects"]]
        assert len(objects) == 1 and objects[0]["base"] == owner_id
        assert write["offset"] == (0 if case.startswith("timer") else 8)
        chain = path(entry, write["function"])
        assert (write["function"] in main) == (case == "timer_sync")
        real_calls = [e["callsite_key"] for e in edges if not e["is_stub_edge"] and
                      e["caller"] == edge["caller"] and e["target"] == goal]
        assert bool(real_calls) == (case == "timer_sync")
        if event["kind"] == "thread":
            assert any("_Invoker" in name and name.endswith("clEv") for name in chain)
            # Inspect the actual LLVM normal successor, constructor receiver and stub operand.
            fn = next(body for body in re.findall(r"^define [^\n]+\{\n.*?^}", ir, re.M | re.S)
                      if edge["caller"] in body.splitlines()[0])
            invoke = re.search(r"invoke void @[^\n]*_M_start_thread[^\n]*\n\s+to label %(\w+) unwind label %(\w+)", fn)
            assert invoke and invoke[1] != invoke[2]
            block = re.search(r"^" + invoke[1] + r":[^\n]*\n([^\n]+)", fn, re.M)
            assert block and "!ros2_stub_call" in block[1] and goal in block[1]
            state = re.search(r"\(ptr (%\w+)\)", block[1])[1]
            init = next(line for line in fn.splitlines() if event["binding_constructor"] in line)
            assert re.search(r"\(ptr [^,]*" + re.escape(state) + r",", init)
        results.append(dict(kind=event["kind"], stub_key=stub_key, actual_bases=actual_bases,
                            formal_bases=values[formal]["bases"], path=chain, write_key=write["ir_inst_key"],
                            field_id=objects[0]["id"], base_id=owner_id, byte_offset=write["offset"],
                            main_reaches_handler=write["function"] in main, real_calls=real_calls))
    if case == "shared":
        assert results[0]["field_id"] == results[1]["field_id"]
    report = dict(stage="pointer_flow_gate", instrumented_sha256=digest, anchors=len(refs),
                  verified=True, events=results)
    (out/"result.json").write_text(json.dumps(report, indent=2)+"\n")
    print(case, digest, [(r["kind"], r["base_id"], r["field_id"], r["byte_offset"]) for r in results])


if __name__ == "__main__":
    subprocess.run([sys.executable, ROOT/"tests/gate/compile.py"], check=True)
    for name in ("timer", "timer_sync", "thread", "shared"):
        run(name)
    check_split_normal_edge(GATE/"thread")
    print("PASS shared normal successor")
