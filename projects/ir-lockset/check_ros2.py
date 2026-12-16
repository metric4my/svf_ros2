import json, subprocess, hashlib, re
from collections import Counter
from pathlib import Path
root=Path(__file__).resolve().parent/'build/ros2_cases'
summary={}
for d in sorted(root.glob('*_node')):
    bc=d/'instrumented.bc'
    f,r,up=[json.loads((d/n).read_bytes()) for n in ('lock_facts.json','final_races.json','result.json')]
    assert f['instrumented_sha256']==r['instrumented_sha256']==up['instrumented_sha256']==hashlib.sha256(bc.read_bytes()).hexdigest()
    keys=Counter(o['key'] for fn in f['functions'].values() for b in fn['blocks'] for o in b['ops'] if o['key'])
    ir=subprocess.check_output(['llvm-dis-18',bc,'-o','-'])
    md=dict(re.findall(rb'^!(\d+) = !\{!"(.*:bb\d+:i\d+)"\}',ir,re.M))
    assert Counter(md[x].decode() for x in re.findall(rb'!ros2.inst_key !(\d+)',ir))==keys and max(keys.values())==1
    assert all(s['site']['ir_inst_key'] in keys and s['status']=='analyzed' for s in r['sides'])
    src=root.parents[1]/'tests/ros2_cases'/(d.name+'.cpp')
    lines={i:l for i,l in enumerate(src.read_text().splitlines(),1) if '// [' in l}
    rows={}
    for label in ('SAFE','RACE'):
        marked=[i for i,l in lines.items() if '['+label in l]
        assert len(marked)==2
        def matches(x,cross=False):
            a,b=[r['sides'][i] for i in x['sides']]
            nums=[s['site']['source'].get('line') for s in [a,b]]
            return all(i in marked for i in nums) and a['address']==b['address'] and bool(a['address']) and (not cross or set(nums)==set(marked))
        rows[label]={cat:[x['candidate'] for x in r[cat] if matches(x)] for cat in ['filtered','final_races']}
        rows[label]['cross']=[x['candidate'] for x in r['filtered']+r['final_races'] if matches(x,True)]
        assert rows[label]['cross']
    summary[d.name]=dict(summary=r['summary'],anchors=len(keys),fields=rows)
    print(d.name,len(keys),rows)
(root/'summary.json').write_text(json.dumps(summary,indent=2))

# Check all same-field pairs, including additional self-pairs in an entry.
# At sensor_cache_node:33 both sides of two self-pairs are protected.
expected = {'sensor_cache_node': (2,3), 'reentrant_config_node': (2,2),
            'shared_state_node': (3,3), 'worker_thread_node': (1,1)}
assert set(summary)==set(expected)
for name,(safe,race) in expected.items():
    fields=summary[name]['fields']
    good,bad=fields['SAFE'],fields['RACE']
    assert len(good['filtered'])==safe and not good['final_races']
    assert len(bad['filtered'])+len(bad['final_races'])==race
    assert len(bad['cross'])==1 and set(bad['cross'])<=set(bad['final_races'])
    assert len(bad['filtered'])==(2 if name=='sensor_cache_node' else 0)
    if bad['filtered']:
        data=json.loads((root/name/'final_races.json').read_bytes())
        for row in data['filtered']:
            if row['candidate'] in bad['filtered']:
                a,b=[data['sides'][i] for i in row['sides']]
                assert a['entry_id']==b['entry_id']
                assert a['site']['source']['line']==b['site']['source']['line']==33
                assert row['modes']==['exclusive','exclusive']
print('8/8 safe pairs filtered. 4/4 cross-entry race pairs retained.')
