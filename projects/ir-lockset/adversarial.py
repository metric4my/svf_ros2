"""The source markers are test oracles only. Production alignment uses metadata."""
from pathlib import Path
import json
from collections import Counter, defaultdict
from analyze import report

out = Path('build/sound')
r = json.loads((out/'hardened/final_races.json').read_bytes())
probes = {i: line.split('// probe ')[1].strip()
          for i,line in enumerate(Path('tests/adversarial.cpp').read_text().splitlines(),1)
          if '// probe ' in line}
positive = {'positive','positive_unique'}
relative = {'other_arg','indirect_field'}
cut = {'recursive_body','deep_body'}
negative = {'cross_call','rebound','nested','guard_adopt','unique_adopt','adopt_after_try',
            'released','after_release','swapped','after_swap','moved','after_move',
            'by_ref','escaped','rec','deep','opaque_call'} | relative | cut
assert set(probes.values()) == negative | positive
assert len(probes)==len(set(probes.values()))
seen = defaultdict(Counter)
entries = defaultdict(set)
for row in r['filtered']+r['final_races']:
    sides = [r['sides'][idx] for idx in row['sides']]
    l,h = [s['site']['source'].get('line') for s in sides]
    if 'proof' in row:
        assert l==h and probes.get(l) in positive, row
    if l!=h or l not in probes:
        continue
    name = probes[l]
    seen[name][row.get('proof','kept')] += 1
    for s in sides:
        entries[name].add(s['entry_id'])
        if name not in cut:
            assert s['status']=='analyzed', (name,s['status'])
        else:
            assert s['status'] in ('context_truncated','no_synchronous_context')
        if name in relative:
            # A lock really is held but it does not protect the target object.
            assert s['must_locks'] and s['address'].get('origin')!='this'
            assert row['reason']=='instance_unproven'
        elif name not in positive:
            assert not s['must_locks'], (name,s['must_locks'])
for name in probes.values():
    expected = 'global_or_static' if name in positive else 'kept'
    assert seen[name]=={expected:5} and len(entries[name])==2, (name,seen[name])
    print(name,dict(seen[name]))
assert r['summary']['solver']['truncated']>=4
assert r['summary']['solver']['indirect']>=2
assert r['summary']['anchor_hits']==r['summary']['endpoints']
print(f'{5*len(negative)} negative pairs retained, {5*len(positive)} positive pairs filtered')

# Removing the direct registration proof must defeat singleton filtering even
# with the original one-element Andersen sets, without losing relative proofs.
stack = json.loads(Path('build/stack/lock_facts.json').read_bytes())
upstream = json.loads(Path('../race-bridge/build/stack/result.json').read_bytes())
assert len(stack['routes'])==2
for routes in ([],stack['routes']*2):
    weakened = report(upstream,dict(stack,routes=routes))
    assert 'unique_main_stack_receiver' not in weakened['summary']['proofs']
    assert weakened['summary']['proofs']['same_direct_this_field']==11
print('Missing and ambiguous receiver routes rejected')
