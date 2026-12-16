"""Join entry-local lock facts to schema-3 candidate endpoints by IR anchor."""
import argparse
import json
from collections import Counter
from pathlib import Path
from extract import extract
from solver import Solver, join


def locks(tokens):
    return [dict(id=list(i),mode=m) for i,m in sorted(tokens,key=str)]


def endpoint(x,r,eid,n):
    site = r['access_sites'][n]
    k = site['ir_inst_key']
    side = dict(entry_id=eid, site=site, must_locks=[], may_locks=[], contexts=[],
                upstream_path=r['entry_paths'][eid].get(site['function'],[]))
    if k not in x.anchors:
        return dict(side,status='missing_anchor')
    fn,block,op = x.anchors[k]
    if fn!=site['function']:
        raise ValueError('anchor/function mismatch: '+k)
    side.update(block=block,order=op['order'],address=op.get('address',{}))
    contexts = x.samples.get((eid,k),{})
    state = None
    for ctx,(sample,path) in sorted(contexts.items()):
        state = join(state,sample)
        side['contexts'].append(dict(callsite=ctx,example_path=path,
            must_locks=locks(sample.must), may_locks=locks(sample.may),
            prior_uncertainty=sample.uncertain))
    if state is None:
        return dict(side,status='no_synchronous_context')
    side['may_locks']=locks(state.may)
    if fn in x.cut[eid]:
        return dict(side,status='context_truncated')
    return dict(side,status='analyzed',must_locks=locks(state.must))


def prove(left,right):
    if any(s['status']!='analyzed' for s in (left,right)):
        return dict(reason='incomplete_context')
    reason='no_common_must_lock'
    for a in left['must_locks']:
        for b in right['must_locks']:
            i,j=a['id'],b['id']
            if i[:3]!=j[:3]:
                continue
            modes=[a['mode'],b['mode']]
            if 'exclusive' not in modes:
                reason='both_shared'
                continue
            proof=None
            if i[0]=='global':
                proof='global_or_static'
            elif i[0]=='singleton' and i==j:
                proof='unique_main_stack_receiver'
            elif i[0]=='this':
                l,r=left['address'],right['address']
                if (l==r and l.get('origin')=='this' and l.get('receiver_arg')==0
                    and l.get('arg')==0 and l['class']==i[1] and
                    left['site']['function']==i[3] and right['site']['function']==j[3]):
                    proof='same_direct_this_field'
            if proof:
                return dict(proof=proof,locks=[i,j],modes=modes)
            reason='instance_unproven'
    return dict(reason=reason)


def report(r,facts):
    if r['instrumented_sha256'] != facts['instrumented_sha256']:
        raise ValueError('stale lock facts')
    x=Solver(facts,r)
    sides,ids,kept,filtered=[],{},[],[]
    counts=Counter()
    for idx,(pair,l,h,ov) in enumerate(r['candidates']):
        mhp=r['mhp'][pair]
        indexes=[]
        for e,n in ((mhp['left'],l),(mhp['right'],h)):
            if (e,n) not in ids:
                ids[e,n]=len(sides)
                sides.append(endpoint(x,r,e,n))
            indexes.append(ids[e,n])
            counts[sides[indexes[-1]]['status']]+=1
        evidence=prove(*(sides[i] for i in indexes))
        rows=filtered if 'proof' in evidence else kept
        rows.append(dict(candidate=idx,sides=indexes,mhp=pair,overlap=r['overlap_codes'][ov],**evidence))
    stats=dict(pre_lockset_candidates=len(r['candidates']),filtered_by_lockset=len(filtered),
               final_races=len(kept),endpoints=counts.total(),anchor_hits=counts.total()-counts['missing_anchor'],
               alignment=counts,proofs=Counter(a['proof'] for a in filtered),
               reasons=Counter(a['reason'] for a in kept),solver=x.stats)
    return dict(summary=stats,instrumented_sha256=r['instrumented_sha256'],ros2_model=r['ros2_model'],
                entrypoints=r['entrypoints'],mhp=r['mhp'],sides=sides,filtered=filtered,final_races=kept,
                lock_catalog=[dict(id=i,events=sorted(events)) for i,events in x.catalog.items()],
                lock_events=x.events,stack=facts['stack'],routes=facts.get('routes',[]))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('result',type=Path)
    p.add_argument('out',type=Path)
    args=p.parse_args()
    data=report(*extract(args.result,args.out))
    (args.out/'final_races.json').write_text(json.dumps(data,indent=2)+'\n')
    print(args.out,json.dumps(data['summary']))
