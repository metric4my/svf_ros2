"""Confirm the three cross-handler pairs on RaceNode::shared_data_."""
import json
from pathlib import Path
import sys

r=json.loads(Path(sys.argv[1]).read_bytes())
left,right=r["ros2_model"]["callbacks"]
pi=next(i for i,p in enumerate(r["mhp"]) if (p["left"],p["right"])==(left["id"],right["id"]))
sites=r["access_sites"]
pairs={(sites[a]["kind"],sites[b]["kind"]) for p,a,b,_ in r["candidates"] if p==pi
       and sites[a]["source"].get("line")==34 and sites[b]["source"].get("line")==38}
assert pairs=={("read","write"),("write","read"),("write","write")}
print("PASS RaceNode::shared_data_")
