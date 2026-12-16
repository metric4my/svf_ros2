"""Check that restoration is frame local, and only after a proven normal return."""
from collections import defaultdict
import json
from pathlib import Path

from solver import Solver, State, MAX_DEPTH

out = Path('build/member_return')
data = json.loads((out/'final_races.json').read_bytes())
lines = {i: line.split('// check ')[1].strip()
         for i,line in enumerate(Path('tests/member_return.cpp').read_text().splitlines(),1)
         if '// check ' in line}
positive = {'good','helper_value','after_helper','local_copy'}
assert set(lines.values()) == positive | {'inside','overwritten','copied','via_this','via_ref','external_this','external_mutex',
                               'external_guard','cross','escaped','indirect_write','recursive'}
seen = defaultdict(list)
for row in data['filtered'] + data['final_races']:
    sides = [data['sides'][i] for i in row['sides']]
    a,b = [s['site']['source'].get('line') for s in sides]
    if 'proof' in row:
        assert a == b and lines.get(a) in positive
    if a != b or a not in lines:
        continue
    name = lines[a]
    seen[name].append(row)
    assert all(s['status']=='analyzed' and s['address']['origin']=='this' for s in sides)
    if name in positive:
        assert row.get('proof')=='same_direct_this_field'
    else:
        assert 'proof' not in row and all(not s['must_locks'] for s in sides), name
for name in lines.values():
    rows = seen[name]
    assert len(rows)==5, name
    assert any(data['mhp'][r['mhp']]['left'] != data['mhp'][r['mhp']]['right'] for r in rows)
    print(name, len(rows), 'filtered' if name in positive else 'retained')
assert data['summary']['solver']['relative_restored']>=2

# A positive summary computed with ample depth cannot be reused at the bound.
facts = json.loads((out/'lock_facts.json').read_bytes())
solver = Solver(facts,{'entrypoints':[], 'access_sites':[]})
helper, = [k for k in solver.functions if 'read_only' in k]
assert solver.safe_return(helper,MAX_DEPTH) and not solver.safe_return(helper,1)
# Exercise the two return edges independently, even with identical callee states.
token = frozenset([(('this','Node',0,'owner'),'exclusive')])
caller = State(token,token)
def simulate(fn,entry,path,ctx):
    assert not entry.must
    return entry,entry
solver.run = simulate
solver.truncated_frames = set()
normal,exc = solver.call('owner',dict(call=helper,key='probe',stub=False),caller,('owner',),())
assert normal.must==token and not exc.must

# Even an unanchored memory intrinsic must kill the binding, independently
# of whether the upstream emitted an access site for the intrinsic.
exercise, = [n for n in facts['functions'] if '8exercise' in n]
ops = [o for b in facts['functions'][exercise]['blocks'] for o in b['ops']]
guard_slots = {o['event']['guard']['slot'] for o in ops if 'guard' in o.get('event',{})}
overwrites = [o for o in ops if o.get('intrinsic') and o.get('write',{}).get('slot') in guard_slots]
assert len(overwrites)==2
for op in overwrites:
    before = State(token,token,bindings=frozenset([((op['write']['slot'],0),(token,True,True))]))
    after,_ = solver.call(exercise,dict(op,key=''),before,(exercise,),())
    assert not after.must and not after.bindings
# Check the positive external-call proof independently of upstream reachability.
tick, = [n for n in facts['functions'] if 'Private4tick' in n]
assert facts['functions'][tick].get('closed_receiver')
write, = [o for b in facts['functions'][tick]['blocks'] for o in b['ops']
          if o['kind']=='store' and o.get('address',{}).get('origin')=='this']
probe = {'entrypoints':[{'id':'isolated','roots':[tick]}],
         'access_sites':[{'ir_inst_key':write['key']}]}
def sampled():
    return Solver(facts,probe).samples['isolated',write['key']][()][0].must
assert sampled()
facts['functions'][tick]['closed_receiver']=False
assert not sampled()
print('Isolated receiver, unanchored guard overwrite and fail-closed controls passed.')
