"""Independently compare LLVM-disassembled anchors with the post-SVF records."""
import json, re, subprocess
from collections import Counter
from pathlib import Path

for name in ['guards','same','stack','ir','sound','member_return','race_node_bind','case2','twist_mux']:
    out=Path('build')/name
    src=out if name in ('ir','member_return') else (Path('../race-bridge/build') if name in ('guards','stack','same')
                               else Path('../ros2-race-stub/build/regression'))/name
    if name=='sound':
        src=out
        out=out/'hardened'
    facts=json.loads((out/'lock_facts.json').read_bytes())
    r=json.loads((out/'final_races.json').read_bytes())
    up=json.loads((src/'result.json').read_bytes())
    assert facts['instrumented_sha256']==r['instrumented_sha256']==up['instrumented_sha256']
    keys=Counter(o['key'] for f in facts['functions'].values() for b in f['blocks'] for o in b['ops'] if o['key'])
    refs=[]
    definitions={}
    with subprocess.Popen(['llvm-dis-18',src/'instrumented.bc','-o','-'],stdout=subprocess.PIPE) as p:
        for line in p.stdout:
            if b'!ros2.inst_key !' in line:
                refs.append(re.search(rb'!ros2.inst_key !(\d+)',line)[1])
            elif line.startswith(b'!') and b':bb' in line:
                match=re.match(rb'!(\d+) = !\{!"(.*:bb\d+:i\d+)"\}',line)
                if match:
                    definitions[match[1]]=match[2].decode()
        assert p.wait()==0
    original=Counter(definitions[k] for k in refs)
    assert keys==original and max(keys.values())==1, (name,len(original-keys),len(keys-original))
    assert all(s['site']['ir_inst_key'] in original for s in r['sides'])
    assert sum(r['summary']['alignment'].values())==2*len(up['candidates'])
    assert len(r['filtered'])+len(r['final_races'])==len(up['candidates'])
    assert all(not s['must_locks'] for s in r['sides'] if s['status']!='analyzed')
    print(name,len(keys),'unique anchors, exact match',flush=True)
