"""Run from this directory after build.sh and fixture.sh."""
from pathlib import Path
import json, subprocess, sys, tempfile
from collections import defaultdict, Counter
from extract import extract
from solver import State,join,Solver

def analyze(name):
    out=Path('build')/name
    src=out if name=='ir' else Path('../race-bridge/build')/name
    subprocess.run([sys.executable,'-B','analyze.py',src/'result.json',out],check=True)
    r=json.loads((out/'final_races.json').read_bytes())
    assert r['summary']['anchor_hits']==r['summary']['endpoints']
    assert r['summary']['solver']['stub_skipped']>0
    assert set(x['candidate'] for x in r['filtered']+r['final_races'])==set(range(r['summary']['pre_lockset_candidates']))
    return r

for name in ('same','guards','stack'):
    r=analyze(name)
    outcomes=defaultdict(list)
    for x in r['filtered']+r['final_races']:
        lines=tuple(r['sides'][i]['site']['source']['line'] for i in x['sides'])
        outcomes[lines].append(x.get('proof',x.get('reason')))
    member='unique_main_stack_receiver' if name=='stack' else 'same_direct_this_field'
    for pair,reason in {(23,37):member,(32,49):'global_or_static',(25,42):'no_common_must_lock',
                        (29,46):'both_shared',(24,38):member if name=='stack' else 'instance_unproven'}.items():
        assert outcomes[pair]==[reason]*3, (pair,outcomes[pair])

r=analyze('ir')
facts=json.loads(Path('build/ir/lock_facts.json').read_bytes())
blocks=facts['functions']['_Z8exerciseb']['blocks']
invoke,=[b for b in blocks if b['exit']=='invoke' and b['ops'][-1]['call']=='_Z9may_throwb']
assert blocks[invoke['unwind']]['landingpad'] and invoke['normal']!=invoke['unwind']
assert any(o.get('event',{}).get('op')=='destroy' for o in blocks[invoke['unwind']]['ops'])
assert any(b['exit']=='resume' for b in blocks)
protected={'held','inner','owned','tried','thrown','posix','scoped','raw','acquired'}
unprotected={'deferred','early','joined','after_guard','after_try','failed_try','after_raii',
             'caught','outside','naked','aliased','uncertain','unchecked','multi_context','direct_shared'}
counts=Counter()
for x in r['filtered']+r['final_races']:
    a,b=[r['sides'][i] for i in x['sides']]
    var=a['address'].get('name')
    if not var:
        continue
    assert b['address'].get('name')==var
    counts[var]+=1
    if var=='mixed':
        modes={side['must_locks'][0]['mode'] for side in (a,b)}
        assert ('proof' in x)==('exclusive' in modes)
        continue
    assert ('proof' in x)==(var in protected), (var,x)
    for side in (a,b):
        must,may=side['must_locks'],side['may_locks']
        if var in ('early','after_guard','outside','after_raii','caught','naked','failed_try'):
            assert not may, (var,may)
        if var in ('joined','after_try','multi_context','unchecked','uncertain','aliased'):
            assert not must and may, var
        if var=='multi_context':
            assert len(side['contexts'])==2 and {len(c['must_locks']) for c in side['contexts']}=={0,1}
        if var=='scoped':
            assert {l['id'][1] for l in must}=={'m','second'}
        if var=='direct_shared':
            assert x['reason']=='both_shared'
assert all(counts[k]==5 for k in protected|unprotected),counts
assert counts['mixed']==19
# Negative digest test. The frontend must not start.
with tempfile.TemporaryDirectory(dir='build') as d:
    p=Path(d)
    (p/'instrumented.bc').write_bytes(b'bad')
    (p/'result.json').write_bytes(Path('build/ir/result.json').read_bytes())
    try:
        extract(p/'result.json',p/'out')
    except ValueError as e:
        assert 'SHA-256' in str(e) and not (p/'out').exists()
    else:
        raise AssertionError('digest mismatch accepted')
lock=('global','rw',0)
def held(mode):
    t=frozenset([(lock,mode)])
    return State(t,t)
assert join(held('exclusive'),held('shared')).must==held('any').must
# Replay the actual pthread stub under a synthetic held lock. The same
# target must still be reachable at an ordinary synchronous callsite.
stub = next(o for b in facts['functions']['main']['blocks'] for o in b['ops'] if o.get('stub'))
probe = {'entrypoints':[{'id':'parent','roots':['main']},{'id':'worker','roots':[stub['call']]}],
         'access_sites':[{'ir_inst_key':'test-access'}]}
def body(ops):
    return {'blocks':[{'ops':ops,'succ':[],'exit':'ret'}]}
acquire = next(o for b in blocks for o in b['ops'] if o.get('call')=='_ZNSt5mutex4lockEv')
small = {'stack':{},'functions':{'main':body([acquire,stub]),stub['call']:body([{'key':'test-access'}])}}
isolated = Solver(small,probe)
assert ('parent','test-access') not in isolated.samples
assert not isolated.samples['worker','test-access'][()][0].must
small['functions']['main']['blocks'][0]['ops'].append(dict(stub,key='real-call',stub=False))
sync = Solver(small,probe)
assert sync.samples['parent','test-access'][('real-call',)][0].must
assert not sync.samples['worker','test-access'][()][0].must
print('All synthetic guardrails passed.')
