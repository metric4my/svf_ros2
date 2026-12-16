"""Validate completed CLI reports and sample candidate anchors in the shared BC."""
import hashlib
import json
from pathlib import Path
import random
import re
import subprocess
import sys
from compile import cases, out

def read(path):
    return json.loads(path.read_bytes())

def pair_between(report, left, right):
    return next(i for i,pair in enumerate(report["mhp"])
                if {pair["left"],pair["right"]}=={left,right})

def validate(name):
    dest=out/name
    r=read(dest/"result.json")
    m=read(dest/"stub_metadata.json")
    bc=dest/"instrumented.bc"
    assert hashlib.sha256(bc.read_bytes()).hexdigest()==m["instrumented_sha256"]==r["instrumented_sha256"]
    subprocess.run(["opt-18","-passes=verify","-disable-output",bc],check=True)
    def ros_definitions(module):
        raw=subprocess.check_output(["llvm-nm-18","--defined-only","--just-symbol-name",module],text=True)
        return {sym for sym in raw.splitlines() if re.match(r"_ZNK?(6rclcpp|13rclcpp_action)",sym)
                and not sym.startswith("_ZTV")}
    before,after=map(ros_definitions,(dest/"user.bc",bc))
    # LLVM aliases may remain in the symbol table. Check exactly the definitions
    # the pass reports as pruned, and confirm that the retained ones still exist.
    assert before-after==set(m["pruned"])
    assert set(m["retained"])<=after
    assert r["stage"]=="pre-lockset" and r["candidate_count"]==len(r["candidates"])
    stats=r["filter_summary"]
    assert stats["retained"] == len(r["candidates"])
    assert stats["before"] == stats["retained"] + sum(stats["removed"].values())
    sites=r["access_sites"]
    model=r["ros2_model"]
    assert set(model)=={"nodes","executors","callback_groups","callbacks","spins"}
    entries=r["entrypoints"]
    event_ids={e["event_id"] for e in m["events"]}
    assert event_ids=={e["id"] for e in entries if e["kind"]!="main"}
    assert all(e.get("target") and e["stub_key"] for e in m["events"] if e["kind"]!="external")
    if name.startswith("groups"):
        callbacks=model["callbacks"]
        left,right=callbacks[-2:]
        pi=pair_between(r,left["id"],right["id"])
        reason=r["mhp"][pi]["mhp_reason"]["code"]
        hits=[row for row in r["candidates"] if row[0]==pi]
        if name in ("groups1","groups2","groups3"):
            assert not hits and reason==("SAME_EXCLUSIVE_GROUP_INSTANCE" if name=="groups1" else "SAME_SINGLE_WORKER_EXECUTOR")
        else:
            assert hits and r["mhp"][pi]["status"]!="proven_serial"
        if name=="groups5":
            repeated=callbacks[0]["id"]
            assert r["mhp"][pair_between(r,repeated,repeated)]["status"]!="proven_serial"
    if name=="external":
        e,=m["events"]
        assert e["dispatch_mode"]=="unknown_may_sync_or_async" and e["target"]
        assert any(w["code"]=="UNMODELED_CALLBACK_API" for w in m["warnings"])
        assert any(entry.get("domain")=="UNKNOWN" for entry in entries)
        assert r["candidates"]
    if name=="shared":
        cb,thread=[e for e in entries if e["kind"]!="main"]
        pi=pair_between(r,cb["id"],thread["id"])
        assert any(p==pi and sites[a]["offset"]==sites[b]["offset"]==8 and
                   sites[a]["size"]==sites[b]["size"]==4 and r["overlap_codes"][why].startswith("overlapping")
                   for p,a,b,why in r["candidates"])
        assert len(model["callbacks"])==1 and not model["spins"]
    if name=="pthread":
        assert len(entries)==2 and not any("child" in f for f in r["entry_paths"]["main"])
        assert any("child" in f for e in entries if e["kind"]=="pthread" for f in e["roots"])
    if name=="race_node_bind":
        first,second=model["callbacks"]
        pi=pair_between(r,first["id"],second["id"])
        kinds={(sites[a]["kind"],sites[b]["kind"]) for p,a,b,_ in r["candidates"]
               if p==pi and sites[a]["source"].get("line")==34 and sites[b]["source"].get("line")==38}
        assert kinds=={("read","write"),("write","read"),("write","write")}
    if name=="runtime_subscription":
        facts=read(dest/"facts.json")
        cb,=model["callbacks"]
        assert cb["target"] and not model["spins"]
        assert any(a["kind"]=="read" and a["source"].get("line")==5 and
                   facts["values"][a["ptr"]]["bases"] for a in sites if a["function"]==cb["target"])
    if name=="minimal_service":
        facts=read(dest/"facts.json")
        cb,=model["callbacks"]
        observed=[(a["kind"],facts["values"][a["ptr"]]["bases"]) for a in sites
                  if a["function"]==cb["target"] and a["source"].get("line")==33]
        assert len(observed)==3 and all(len(v)==1 for _,v in observed)
        assert len({v[0] for _,v in observed})==2
    if name=="case2":
        cb,=model["callbacks"]
        pi=pair_between(r,cb["id"],"main")
        assert any(p==pi and sites[a]["source"].get("line")==31 and sites[a]["kind"]=="write"
                   and sites[b]["source"].get("line")==42 and sites[b]["kind"]=="read"
                   and r["overlap_codes"][why].startswith("overlapping")
                   for p,a,b,why in r["candidates"])
    if name=="cbg_executor":
        assert len(model["executors"])==len(model["spins"])==2
        assert len(model["callbacks"])==5
        assert len([e for e in entries if e["kind"]=="thread"])==2
        assert all(s["may_executors"] for s in model["spins"])
    if name=="twist_mux":
        assert len(model["callbacks"])==4
        by_id = {entry["id"]: entry["kind"] for entry in entries}
        remaining = [{by_id[r["mhp"][pi][side]] for side in ("left","right")}
                     for pi, *_ in r["candidates"]]
        assert {"external","main"} in remaining
        assert {"callback","main"} not in remaining
        assert {c["kind"] for c in model["callbacks"]}=={"timer","subscription"}
        event,=[e for e in m["events"] if e["kind"]=="external"]
        assert "TwistMuxDiagnostics11diagnostics" in event["target"]
        assert any(w["event_id"]==event["event_id"] and w["code"]=="UNMODELED_CALLBACK_API"
                   for w in m["warnings"])
    if name=="minimal_timer":
        assert r["candidate_count"]==0 and stats["removed"]["disjoint_bases"]>0
        exe,=model["executors"]
        assert exe["implicit"] and exe["workers"]==1
        assert model["spins"][0]["must_executor"]==exe["id"]
    if name in {"minimal_timer","minimal_subscriber","minimal_service","twist_mux","twist_marker","race_node_bind"}:
        assert model["nodes"] and model["callbacks"] and model["spins"]
    return r,m

def sample(report, directory):
    rng=random.Random(20261212)
    indices=sorted(rng.sample(range(report["candidate_count"]),3))
    ir=subprocess.check_output(["llvm-dis-18",directory/"instrumented.bc","-o","-"],text=True)
    keys=dict(re.findall(r'^!(\d+) = !\{!"([^"]+:bb\d+:i\d+)"\}$',ir,re.M))
    locations=dict(re.findall(r"^!(\d+) = (?:distinct )?!DILocation\(line: (\d+)",ir,re.M))
    instructions={}
    for line in ir.splitlines():
        md=re.search(r"!ros2\.inst_key !(\d+)",line)
        if md:
            key=keys[md[1]]
            assert key not in instructions
            instructions[key]=line.strip()
    rows=[]
    for index in indices:
        pi,ai,bi,_=report["candidates"][index]
        pair=report["mhp"][pi]
        for side,access in (("left",ai),("right",bi)):
            a=report["access_sites"][access]
            key=a["ir_inst_key"]
            assert a["function"] in report["entry_paths"][pair[side]]
            instruction=instructions[key]
            dbg=re.search(r"!dbg !(\d+)",instruction)
            assert dbg and int(locations[dbg[1]])==a["source"]["line"]
            if a.get("access_role") in ("read","write"):
                assert ("load " if a["kind"]=="read" else "store ") in instruction
            rows.append(dict(candidate=index,side=side,key=key,source=a["source"],ir=instructions[key]))
    (directory/"anchor_sample.json").write_text(json.dumps(rows,indent=2)+"\n")

if __name__=="__main__":
    summary=[]
    for name in sys.argv[1:] or cases:
        r,m=validate(name)
        if name=="race_node_bind": sample(r,out/name)
        summary.append(dict(case=name,entries=len(r["entrypoints"]),pruned=len(m["pruned"]),
                            retained=len(m["retained"]),candidates=r["candidate_count"],warnings=len(m["warnings"]),
                            filter_summary=r["filter_summary"]))
        print(summary[-1],flush=True)
    (out/"summary.json").write_text(json.dumps(summary,indent=2)+"\n")
