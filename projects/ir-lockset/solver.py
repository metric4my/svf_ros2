"""Forward, entry-local dataflow with callsite-sensitive, input-sensitive summaries."""
from collections import defaultdict, deque, Counter
from dataclasses import dataclass, replace

MAX_DEPTH = 32


@dataclass(frozen=True)
class State:
    # Each token is (lock identity, mode). Bindings and predicates are frame-local.
    must: frozenset = frozenset()
    may: frozenset = frozenset()
    bindings: frozenset = frozenset()
    pending: frozenset = frozenset()
    uncertain: bool = False
    scratch: int = 0  # byte extent of an isolated result buffer passed as arg0

    def invalidate(self):
        # The external function may have released any reachable mutex.
        return State(may=self.may, uncertain=True)

    def clear_must(self):
        return replace(self, must=frozenset(), pending=frozenset(), uncertain=True)

    def forget(self, tokens):
        ids = {i for i,_ in tokens}
        return replace(self, must=frozenset(t for t in self.must if t[0] not in ids),
                       may=frozenset(t for t in self.may if t[0] not in ids), pending=frozenset())


def join(a,b):
    if a is None:
        return b
    if b is None:
        return a
    if a == b:
        return a
    # Join ownership separately from the immutable guard-to-mutex binding.
    # A conditionally owning destructor removes the may acquisition too.
    bindings = {}
    right = dict(b.bindings)
    for slot,(tokens,owned,verified) in a.bindings:
        if slot in right and tokens == right[slot][0]:
            other = right[slot][2]
            valid = None if verified is None or other is None else verified and other
            bindings[slot] = tokens, owned or right[slot][1], valid
    # If the lock is mandatory but its mode varies, it can only serve as MustAny.
    common = a.must & b.must
    both = {i for i,_ in a.must} & {i for i,_ in b.must}
    common |= frozenset((i,"any") for i in both-{i for i,_ in common})
    return State(common, a.may | b.may, frozenset(bindings.items()),
                 a.pending & b.pending, a.uncertain or b.uncertain, min(a.scratch,b.scratch))


def object_id(pts):
    bases = pts.get('bases', [])
    if (pts.get('status')=='resolved' and len(bases)==1 and pts['objects']==bases
            and pts['base_kinds']==['stack']):
        return bases[0]


def successors(op):
    if 'call' not in op or op['stub'] or 'event' in op:
        return ()
    return (op['call'],) if op['call'] else op.get('targets', [])


class Solver:
    def __init__(self, facts, report):
        self.functions = facts['functions']
        self.unlock_summary = {}
        self.extents = {}
        # Even a singleton points-to result is insufficient without the
        # registration-specific, dominating main -> receiver SSA chain.
        routes = defaultdict(list)
        for route in facts.get('routes',[]):
            routes[route['event'],route['target']].append(route['slot'])
        self.stack = {}
        for event,slots in routes.items():
            if len(slots)!=1:
                continue
            alloc = facts['stack'][slots[0]]
            obj = object_id(alloc['pts'])
            if alloc['once'] and obj is not None:
                self.stack[event] = (obj,alloc['class'],alloc['ctor'])
        self.anchors = {}
        self.events = {}
        self.graph = defaultdict(set)
        self.stats = Counter()
        self.wanted = {s['ir_inst_key'] for s in report['access_sites']}
        # Reverse slice. With an empty state a subgraph containing neither a
        # lock event nor a requested key cannot affect the solution.
        relevant = set()
        reverse = defaultdict(set)
        for fn, body in self.functions.items():
            for idx, block in enumerate(body['blocks']):
                for op in block['ops']:
                    key = op['key']
                    if key:
                        if key in self.anchors:
                            raise ValueError('duplicate IR anchor '+key)
                        self.anchors[key] = fn, idx, op
                    if key in self.wanted or 'event' in op:
                        relevant.add(fn)
                    if 'event' in op:
                        self.events[key] = op['event']
                        for addr in op['event'].get('locks', ()):
                            if addr.get('origin')=='this' and 'extent' in addr:
                                pair = addr['class'], addr['offset']
                                self.extents[pair] = max(addr['extent'],self.extents.get(pair,0))
                    for t in successors(op):
                        if t in self.functions:
                            self.graph[fn].add(t)
                            reverse[t].add(fn)
        work = list(relevant)
        while work:
            f = work.pop()
            for p in reverse[f]-relevant:
                relevant.add(p)
                work.append(p)
        self.relevant = relevant
        self.samples = {}
        self.cut = defaultdict(set)
        self.catalog = defaultdict(set)
        for e in report['entrypoints']:
            self.entry = e['id']
            self.memo = {}
            self.truncated_frames = set()
            self.active = set()
            for f in e['roots']:
                if f in self.functions:
                    self.run(f, State(), (), ())

    def identity(self, fn, key, addr):
        src = addr['origin']
        off = addr.get('offset')
        if src=='global':
            ident = ('global',addr['name'],off)
        elif src=='this':
            cls = addr['class']
            rx = object_id(self.functions[fn].get('receiver',{}))
            route = self.stack.get((self.entry,fn))
            if (route and route[:2]==(rx,cls) and addr['pts']['bases']==[rx]
                    and addr['pts']['base_kinds']==['stack']):
                ctor = route[2]
                ident = ('singleton',cls,off,ctor)
            else:
                # fn is essential: a callee's this need not be the caller's.
                ident = ('this',cls,off,fn)
        elif src=='stack':
            ident = ('stack',fn,off,addr['slot'])
        else:
            ident = ('other',key,off)
        self.catalog[ident].add(key)
        return ident

    def transfer(self, fn, op, s):
        e = op['event']
        key = op['key']
        kind = e['op']
        # release() detaches rather than physically unlocking. Once detached
        # we no longer track the owner. Never use this as continuing proof.
        if kind in ('unknown','detach','transfer'):
            return s.invalidate()
        bindings = dict(s.bindings)
        g = e.get('guard')
        slot = None
        if g is not None:
            if g['origin']!='stack':
                return s.invalidate()
            slot = (g['slot'],g['offset'])
        if slot is not None and not e.get('construct'):
            if slot not in bindings:
                return s.invalidate()
            tokens, owned, verified = bindings[slot]
            if verified is None and kind!='destroy':
                return s.invalidate()
        else:
            tokens = frozenset((self.identity(fn,key,a),e['mode']) for a in e['locks'])
            owned = False
            # adopt_lock assumes ownership. An owns_lock() query on this
            # binding cannot certify the success of a prior try_lock.
            verified = kind!='adopt'
        if not tokens:
            return s.invalidate()
        if kind in ('unlock','destroy'):
            if kind=='unlock' or owned:
                s = s.forget(tokens)
                # An imprecise unlock may alias another held instance.
                if any(i[0]=='other' for i,_ in tokens):
                    s = s.invalidate()
                elif any(i[0]=='this' for i,_ in tokens):
                    # A receiver passed by pointer could itself live in a global.
                    s = s.clear_must()
                elif any(i[0]=='global' for i,_ in tokens):
                    s = replace(s,must=frozenset(t for t in s.must if t[0][0]!='this'))
            owned = False
        elif kind=='lock':
            s = replace(s,must=s.must|tokens, may=s.may|tokens, pending=frozenset())
            owned = True
        elif kind=='try':
            # Only the success successor upgrades a conditional acquisition.
            s = replace(s, may=s.may|tokens, pending=frozenset([(key,tokens)]))
            owned = True  # may own; a destructor kills only the possibly owned tokens
        elif kind=='adopt':
            owned = True  # a precondition, not evidence of acquisition
        elif kind=='owns' and owned and verified and tokens <= s.may:
            s = replace(s,pending=frozenset([(key,tokens)]))
        if slot is not None:
            if kind=='destroy':
                bindings.pop(slot,None)
            else:
                bindings[slot] = tokens, owned, verified
        return replace(s,bindings=frozenset(bindings.items()))

    def truncate(self, fn):
        self.truncated_frames.update(self.active)
        work = [fn]
        seen = self.cut[self.entry]
        while work:
            f = work.pop()
            if f not in seen:
                seen.add(f)
                work.extend(self.graph[f]-seen)
        self.stats['truncated'] += 1

    def disjoint_write(self, dest, identity):
        if 'slot' in dest:
            return True  # caller frames cannot overlap fresh callee allocas
        if not identity:
            return False
        kind, cls, offset = identity[:3]
        if kind=='global':
            return 'global' in dest and dest['global']!=cls
        if kind in ('this','singleton') and dest.get('scalar'):
            return True
        if kind not in ('this','singleton') or dest.get('class')!=cls:
            return False
        width = self.extents.get((cls,offset))
        return bool(width and (dest['offset'] >= offset+width or
                               dest['offset']+dest['width'] <= offset))

    @staticmethod
    def result_buffer(op, scratch, state=None):
        if op.get('forward_arg0'):
            return scratch
        if 'return_slot' not in op:
            return 0
        slot = op['return_slot']
        if state and (any(g[0]==slot for g,_ in state.bindings) or
                      any(i[0]=='other' or (i[0]=='stack' and i[3]==slot) for i,_ in state.may)):
            return 0
        return op['return_size']

    @staticmethod
    def writes_result(op, scratch):
        end = op.get('write',{}).get('arg0_end')
        return bool(scratch and end is not None and 0<=end<=scratch)

    def safe_return(self, target, remaining, identity=None, scratch=0):
        """NoMayUnlock for a particular member range, including transitive calls."""
        key = target, remaining, identity, scratch
        if key in self.unlock_summary:
            return self.unlock_summary[key]
        body = self.functions.get(target)
        safe = bool(remaining > 0 and body and body.get('local_no_may_unlock'))
        if safe:
            for block in body['blocks']:
                for op in block['ops']:
                    writes = 'write' in op and not self.writes_result(op,scratch)
                    if (op.get('barrier') or op.get('stub') or 'event' in op or
                            (writes and (op.get('publish') or not self.disjoint_write(op['write'],identity)))):
                        safe = False
                        break
                    if 'call' not in op or op.get('intrinsic'):
                        continue
                    callee = op['call']
                    child = self.result_buffer(op,scratch)
                    if not callee or not (self.safe_return(callee,remaining-1,identity,child)
                                          if callee in self.functions else op.get('pure')):
                        safe = False
                        break
                if not safe:
                    break
        self.unlock_summary[key] = safe
        return safe

    def write_state(self, op, s):
        if self.writes_result(op,s.scratch) and not op.get('barrier'):
            return s
        if op.get('barrier') or op.get('publish'):
            return s.invalidate()
        dest = op.get('write')
        if not dest or not (s.must or s.bindings or s.pending):
            return s
        if 'slot' in dest:
            slot = dest['slot']
            if (any(g[0]==slot for g,_ in s.bindings) or
                    any(i[0]=='stack' and i[3]==slot for i,_ in s.may)):
                return s.invalidate()
        elif dest.get('unknown') or any(not self.disjoint_write(dest,i) for i,_ in s.must):
            return s.invalidate()
        elif op.get('intrinsic') and (not s.may or any(
                not self.disjoint_write(dest,i) for i,_ in s.may)):
            return s.invalidate()
        return s

    def call(self, fn, op, s, path, context):
        if op['stub']:
            self.stats['stub_skipped'] += 1
            return s,s
        if 'event' in op:
            # A throwing constructor has not acquired ownership on its unwind edge.
            return self.transfer(fn,op,s), s.clear_must()
        target = op['call']
        if op.get('intrinsic') or op.get('barrier'):
            normal = self.write_state(op,s)
            return normal,normal.invalidate()
        if not target:
            self.stats['indirect'] += 1
            for t in successors(op):
                if t in self.relevant:
                    self.run(t,s.invalidate(),path,(op['key'],))
            return s.invalidate(),s.invalidate()
        if target not in self.functions:
            if op['pure']:
                return s,s.clear_must()
            self.stats['unknown_external'] += 1
            # Only frame-private receivers with a complete use proof survive.
            # nosync alone permits arbitrary writes, including guard stomps.
            if self.functions[fn].get('closed_receiver'):
                private = frozenset(t for t in s.must if t[0][0]=='this' and t[0][3]==fn)
                if (private and private==s.must and not s.pending and
                        all(tokens<=private for _,(tokens,_,_) in s.bindings)):
                    return s,s.invalidate()
            return s.invalidate(),s.invalidate()
        if target not in self.relevant and not s.may:
            # A deferred guard still contains a mutable mutex pointer. A
            # sliced-out wrapper can change that binding without taking a lock.
            # Even an empty intermediate frame can forward a reference
            # to an ancestor's guard. Propagate the clobber back up.
            if not op['pure']:
                return s.invalidate(),s.invalidate()
            return s,s
        # Rebind only a direct call on the identical receiver. The caller
        # token remains in may for checking the normal-return proof.
        inherited = frozenset((('this',i[1],i[2],target),m) for i,m in s.must
                              if op.get('same_receiver') and i[0]=='this' and i[3]==fn)
        if inherited:
            self.stats['same_receiver'] += 1
        entry = State(frozenset(t for t in s.must if t[0][0]!='this') | inherited,
                      s.may | inherited, scratch=self.result_buffer(op,s.scratch,s))
        normal, exceptional = self.run(target,entry,path,(op['key'],))

        def back(result, *, normal_edge):
            if target in self.truncated_frames:
                return s.invalidate()
            if result is None:
                # A throw can exit via __cxa_throw without a resume block.
                # Preserve destructor cleanup only, never re-use the binding
                # to acquire or to refine an owns_lock predicate.
                cleanup = frozenset((slot,(tokens,owned,None))
                                    for slot,(tokens,owned,_) in s.bindings)
                return State(may=s.may,bindings=cleanup,uncertain=True)
            # No callee-relative proof escapes. Only this activation's
            # pre-call tokens can be reattached, and only on normal return.
            must = frozenset(t for t in result.must if t[0][0]!='this')
            saved = frozenset(t for t in s.must if t[0][0]=='this' and t[0][3]==fn)
            if normal_edge and not result.uncertain:
                restored = frozenset(t for t in saved & result.may
                                     if self.safe_return(target,MAX_DEPTH-len(path),t[0][:3],entry.scratch))
                if restored:
                    must |= restored
                    self.stats['relative_restored'] += 1
            return replace(result,must=must,scratch=s.scratch,bindings=s.bindings if not result.uncertain else frozenset(),
                           pending=frozenset(), uncertain=s.uncertain or result.uncertain)
        return back(normal,normal_edge=True),back(exceptional,normal_edge=False)

    def run(self, fn, initial, path, context):
        if fn in self.active or len(path)>=MAX_DEPTH:
            self.truncate(fn)
            return initial.invalidate(),initial.invalidate()
        cache_key = fn,initial,context,len(path)
        if cache_key in self.memo:
            if fn in self.truncated_frames:
                self.truncated_frames.update(self.active)
            return self.memo[cache_key]
        self.active.add(fn)
        path = path+(fn,)
        blocks = self.functions[fn]['blocks']
        incoming = {0:initial}
        work = deque([0])
        normal = exceptional = None
        while work:
            n = work.popleft()
            b = blocks[n]
            s = incoming[n]
            unwind = None
            for op in b['ops']:
                key = op['key']
                if key in self.wanted:
                    contexts = self.samples.setdefault((self.entry,key),{})
                    prior = contexts.get(context)
                    contexts[context] = (join(prior[0] if prior else None,s),path)
                if 'call' in op:
                    s, unwind = self.call(fn,op,s,path,context)
                else:
                    s = self.write_state(op,s)
            if b['exit']=='ret':
                normal = join(normal,s)
            if b['exit']=='resume':
                exceptional = join(exceptional,s)
            for pos,dst in enumerate(b['succ']):
                edge = s
                if 'unwind' in b and dst==b['unwind']:
                    edge = unwind if unwind is not None else s.invalidate()
                test = b.get('test')
                tokens = dict(s.pending).get(test)
                if tokens:
                    success = (pos==0)==(b['nonzero'] != self.events[test].get('zero_success',False))
                    edge = replace(s,must=s.must|tokens,pending=frozenset()) if success else s.forget(tokens)
                merged = join(incoming.get(dst),edge)
                if merged!=incoming.get(dst):
                    incoming[dst] = merged
                    work.append(dst)
        self.active.remove(fn)
        self.memo[cache_key] = normal,exceptional
        return normal,exceptional
