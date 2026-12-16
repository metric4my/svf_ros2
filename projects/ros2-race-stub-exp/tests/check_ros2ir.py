"""Validate five-table references in a result file or its containing directory."""
import json
from pathlib import Path
import sys

src=Path(sys.argv[1])
data=json.loads((src/"result.json" if src.is_dir() else src).read_bytes())
m=data.get("ros2_model",data)
for rows in m.values():
    assert len({row["id"] for row in rows})==len(rows)
for table,field,target in (("spins","executor","executors"),("callback_groups","node","nodes"),
                           ("callbacks","node","nodes"),("callbacks","group","callback_groups")):
    ids={r["id"] for r in m[target]}
    for row in m[table]:
        assert set(row["may_"+field+"s"])<=ids
        assert row["must_"+field] is None or row["must_"+field] in row["may_"+field+"s"]
for e in m["executors"]:
    for kind,t in (("nodes","nodes"),("groups","callback_groups")):
        assert set(e["must_"+kind])<=set(e["may_"+kind])<={v["id"] for v in m[t]}
print("PASS model references")
