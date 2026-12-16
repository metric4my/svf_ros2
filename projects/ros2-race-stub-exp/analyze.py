#!/usr/bin/env python3
"""Prepare shared application BC and publish pre-lockset candidates."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/"src"))
from analysis import LOG_GLOBALS, analyze
from ros2ir import tree


def publish_report(path, report, candidates):
    count = 0
    with path.open("w") as stream:
        stream.write("{")
        for key,value in report.items():
            if key=="filter_summary": continue
            stream.write(json.dumps(key)+":")
            json.dump(value,stream,separators=(",",":"))
            stream.write(",\n")
        stream.write('"candidates":[')
        for candidate in candidates:
            if count: stream.write(",")
            stream.write(json.dumps(candidate,separators=(",",":")))
            count += 1
        stream.write('],"candidate_count":'+str(count)+',"filter_summary":')
        json.dump(report["filter_summary"],stream)
        stream.write("}\n")
    return count


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("bitcode",type=Path)
    p.add_argument("--sources",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--tree",action="store_true")
    p.add_argument("--ros2ir-output",type=Path,help="also publish the five entity tables")
    p.add_argument("--relations-output",type=Path,help="also publish entities, entrypoints and MHP reasons")
    p.add_argument("--facts-tool",type=Path,default=ROOT/"build/svf-facts")
    p.add_argument("--extapi",type=Path,default=Path(os.environ.get("SVF_BUILD",Path.home()/"SVF/Release-build"))/"lib/extapi.bc")
    logs=p.add_mutually_exclusive_group()
    logs.add_argument("--keep-log-globals",action="store_true",help="disable global symbol exclusions")
    logs.add_argument("--ignore-log-global",action="append",help="replace defaults with exact names or trailing-* prefixes")
    args=p.parse_args()
    patterns = [] if args.keep_log_globals else args.ignore_log_global or LOG_GLOBALS
    if any(not name.rstrip("*") or "*" in name[:-1] for name in patterns):
        p.error("expected nonempty symbol or prefix with a single trailing *")
    output=args.output.resolve()
    parent=output.parent
    parent.mkdir(parents=True,exist_ok=True)
    artifacts=["instrumented.bc","stub_metadata.json","facts.json"]
    paths=[parent/name for name in artifacts]+[output,parent/".analysis.lock"]
    optional=[p.resolve() for p in (args.ros2ir_output,args.relations_output) if p]
    paths+=optional
    if len(set(paths+[args.bitcode.resolve()]))!=len(paths)+1:
        p.error("input, output and artifact paths must be distinct")
    with (parent/".analysis.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=parent) as tmp:
        fcntl.flock(lock,fcntl.LOCK_EX)
        work=Path(tmp)
        module,metadata,facts=[work/name for name in artifacts]
        subprocess.run([ROOT/"build/stub-pass",args.bitcode.resolve(),args.sources.resolve(),module,metadata],check=True)
        meta=json.loads(metadata.read_bytes())
        if hashlib.sha256(module.read_bytes()).hexdigest()!=meta["instrumented_sha256"]:
            raise ValueError("instrumented module digest mismatch")
        subprocess.run([args.facts_tool.resolve(),"-stat=false","-extapi="+str(args.extapi.resolve()),module],
                       cwd=work,env=dict(os.environ,EXECUTOR_MAP=str(args.facts_tool.resolve().parent/"executor_vtable_map.json"),RACE_FACTS=str(facts),RACE_APP_ROOT=str(args.sources.resolve())),check=True)
        report,candidates=analyze(json.loads(facts.read_bytes()),meta,patterns)
        result=work/"report"
        count=publish_report(result,report,candidates)
        for name in artifacts: (work/name).replace(parent/name)
        for target,data in ((args.ros2ir_output,report["ros2_model"]),
                            (args.relations_output,{k:report[k] for k in ("schema","instrumented_sha256","ros2_model","entrypoints","mhp")})):
            if target:
                target.parent.mkdir(parents=True,exist_ok=True)
                with tempfile.TemporaryDirectory(dir=target.parent) as stage:
                    dest=Path(stage)/"projection"
                    dest.write_text(json.dumps(data,indent=2)+"\n")
                    dest.replace(target)
        result.replace(output)
    if args.tree: print(tree(report["ros2_model"]))
    for warning in meta["warnings"]:
        print(warning["code"],warning["event_id"],file=sys.stderr)
    print(f'{len(report["entrypoints"])} entries, {len(report["mhp"])} MHP pairs, {count} pre-lockset candidates')


if __name__=="__main__":
    main()
