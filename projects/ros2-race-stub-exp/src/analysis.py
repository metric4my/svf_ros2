"""Conditional scheduling and memory-conflict candidates. No lock filtering."""
from collections import defaultdict, deque
from execution import build_model


def synchronous_graph(edges):
    graph = defaultdict(set)
    for edge in edges:
        if not edge["is_stub_edge"] and not edge.get("is_fork_edge"):
            graph[edge["caller"]].add(edge["target"])
    return graph


def reachable(roots, graph):
    parents = dict.fromkeys(roots)
    work = deque(roots)
    while work:
        name = work.popleft()
        for target in sorted(graph.get(name, ())):
            if target not in parents:
                parents[target] = name
                work.append(target)
    return parents


def path(parents, name):
    result = []
    while name is not None:
        result.append(name)
        name = parents[name]
    return result[::-1]


def mhp(left, right):
    if left["kind"] == right["kind"] == "main":
        return "proven_serial", "SAME_MAIN"
    if left["kind"] != "callback" or right["kind"] != "callback":
        return "unknown", "UNKNOWN_LIFETIME_OR_DOMAIN"
    if left.get("group") and left["group"] == right.get("group"):
        return "proven_serial", "SAME_EXCLUSIVE_GROUP_INSTANCE"
    if left.get("serial_executor") and left["serial_executor"] == right.get("serial_executor"):
        return "proven_serial", "SAME_SINGLE_WORKER_EXECUTOR"
    if left.get("must_group") and right.get("must_group") and left["must_group"]!=right["must_group"]:
        return "unknown", "DISTINCT_GROUPS_NO_COMMON_SINGLE_WORKER"
    if left.get("group_kind")==right.get("group_kind")=="reentrant":
        return "unknown", "REENTRANT_GROUP_NO_COMMON_SINGLE_WORKER"
    return "unknown", "GROUP_OR_EXECUTOR_INSTANCE_UNRESOLVED"


LOG_GLOBALS = ("stderr", "stdout", "g_rcutils_logging_*")


def logging_symbol(a, values, patterns):
    symbol = values.get(a["base"], {}).get("global", "")
    for pattern in patterns:
        if symbol == pattern or (pattern.endswith("*") and symbol.startswith(pattern[:-1])):
            return symbol
    return None


def baseline_eligible(a, b, x, y):
    # Keep the previous fixed-storage exclusions as the counting baseline.
    if x.get("private") or y.get("private"):
        return False
    if a.get("unbounded") or b.get("unbounded"):
        return True
    if a["size"] == 0 or b["size"] == 0:
        return False
    if a["base"] != b["base"]:
        return not ((x.get("identified") and y.get("identified")) or
                    (x.get("alloca") and y.get("alloca")))
    if (x.get("identified") or x.get("alloca")) and min(a["size"], b["size"]) >= 0:
        return (a["offset"] + a["size"] > b["offset"] and
                b["offset"] + b["size"] > a["offset"])
    return True


def overlap(a, b, values, points):
    left, right = points.get(a["ptr"]), points.get(b["ptr"])
    if left and right and left.isdisjoint(right):
        return None
    if a.get("unbounded") or b.get("unbounded"):
        return "unknown assignment effect"
    if not left or not right or min(a["size"], b["size"]) < 0:
        return "unknown overlap"
    return "overlapping Andersen base candidates"


def initialization(facts, model, entries, sync, sites):
    """Only main calls proved before a unique launch can contribute early sites."""
    launches = [e for e in entries if e["kind"] in ("thread", "pthread")]
    main_calls = [c for c in facts["calls"] if c["function"] == "main" and not c["is_stub_edge"]]
    if any(not c["direct"] for c in main_calls):
        return {}, None
    if not launches and len(model["spins"]) == 1:
        spin = model["spins"][0]
        if not spin.get("must_executor"):
            return {}, None
        launch = spin["site"]
        peers = [e["id"] for e in entries if e["kind"] == "callback"]
    elif len(launches) == 1 and not model["spins"]:
        thread = launches[0]
        if thread["kind"] == "pthread":
            launch = thread["id"].removeprefix("event:")
        else:
            ctor = thread["id"].removeprefix("event:").rsplit(":bb", 1)[0]
            calls = [c["id"] for c in main_calls if c["direct"] == ctor]
            if len(calls) != 1 or any(edge["target"] == ctor and edge["caller"] != "main"
                                      for edge in facts["call_edges"]):
                return {}, None
            launch = calls[0]
        peers = [thread["id"]]
    else:
        return {}, None

    order = facts.get("main_order", {})
    if launch not in order:
        return {}, None
    before = set(order[launch])
    early, other = set(), set()
    for edge in facts["call_edges"]:
        if edge["caller"] != "main" or edge["is_stub_edge"] or edge.get("is_fork_edge"):
            continue
        roots = early if edge["callsite_key"] in before else other
        roots.add(edge["target"])
    # A helper used both before and after launch is not initialization-only.
    # Do not infer order from a single shortest entry path.
    late = reachable(other, sync)
    if "main" in late:
        return {}, None
    exclusive = set(reachable(early, sync)) - set(late) - {"main"}
    early_sites = {a["id"] for a in sites.values()
                   if a["function"] in exclusive or
                   (a["function"] == "main" and a["ir_inst_key"] in before)}
    return {peer: early_sites for peer in peers}, launch


def assignment_sites(calls, app, values):
    for c in calls:
        if not c.get("assignment") or c["direct"] in app:
            continue
        common=dict(ir_inst_key=c["ir_inst_key"],ctx=None,function=c["function"],source=c["source"],atomic=False,callee=c["direct"])
        for i,effect in enumerate(c.get("effects",())):
            ptr=c["args"][effect["argument"]]
            info=values.get(ptr,{})
            yield dict(common,effect_id=i,id=c["id"]+".effect."+str(i),kind=effect["kind"],size=effect["size"],
                       ptr=ptr,base=info.get("gep_base",ptr),offset=info.get("offset",0)+effect["offset"],
                       definition_source=effect["source"],evidence="library instruction")
        # A nested assignment may touch heap storage, invoke user code or write a global.
        # The fallback participates even when concrete field effects were found.
        yield dict(common,effect_id="unknown",id=c["id"]+".unknown",kind="read_write",size=-1,offset=0,ptr=None,
                   base=None,unbounded=True,evidence="unsummarized assignment effects",
                   receiver=c["args"][0],source_operand=c["args"][1])


def analyze(facts, metadata, log_patterns=LOG_GLOBALS):
    model, entries = build_model(facts,metadata)
    values = facts["values"]
    app = {f["name"] for f in facts["functions"] if f["app"]}
    if not app:
        raise ValueError("no application definitions in --sources")
    sync = synchronous_graph(facts["call_edges"])
    issues = list(metadata["warnings"])
    for c in facts["calls"]:
        if not c["direct"] and not c["targets"] and not c.get("virtual_kind"):
            sync[c["function"]].update(app)
            issues.append(dict(code="UNRESOLVED_INDIRECT_CALL",site=c["id"]))
    sites={a["id"]:a for a in facts["accesses"]}
    for a in assignment_sites(facts["calls"],app,values):
        sites[a["id"]]=a
    by_fn=defaultdict(list)
    for a in sites.values():
        by_fn[a["function"]].append(a["id"])
    observations={}
    evidence={}
    for e in entries:
        parents=reachable(e["roots"],sync)
        observations[e["id"]]=[site for fn in sorted(parents) for site in by_fn.get(fn,())]
        evidence[e["id"]]={fn:path(parents,fn) for fn in sorted(app.intersection(parents))}
    points = {v: frozenset(info["bases"]) for v, info in values.items()
              if info.get("points_to_status") == "resolved" and info.get("bases")
              and not info.get("has_black_hole")}
    early, launch = initialization(facts, model, entries, sync, sites)
    symbols = {k: logging_symbol(a, values, log_patterns) for k, a in sites.items()}
    removed = dict(disjoint_bases=0, before_launch=0, confined_self=0, logging_global=0)
    stats = dict(removed=removed, logging_patterns=list(log_patterns), logging_symbols={},
                 launch=launch, before=0, retained=0)

    pairs = []
    for i,left in enumerate(entries):
        for right in entries[i:]:
            status, reason = mhp(left,right)
            pairs.append(dict(left=left["id"], right=right["id"], status=status,
                              mhp_reason=dict(code=reason)))
    accesses = list(sites.values())
    indices = {a["id"]:i for i,a in enumerate(accesses)}
    def candidates():
        for pi,pair in enumerate(pairs):
            if pair["status"]=="proven_serial":
                continue
            left,right = pair["left"],pair["right"]
            rsites = observations[right]
            before_left = early.get(right, ()) if left == "main" else ()
            before_right = early.get(left, ()) if right == "main" else ()
            for n,aid in enumerate(observations[left]):
                a = sites[aid]
                for j in range(n if left==right else 0,len(rsites)):
                    bid = rsites[j]
                    b = sites[bid]
                    if (a["kind"]==b["kind"]=="read") or (a["atomic"] and b["atomic"]):
                        continue
                    x, y = values.get(a["base"], {}), values.get(b["base"], {})
                    if not baseline_eligible(a, b, x, y):
                        continue
                    stats["before"] += 1
                    why = overlap(a, b, values, points)
                    if why is None:
                        removed["disjoint_bases"] += 1
                    elif aid in before_left or bid in before_right:
                        removed["before_launch"] += 1
                    elif aid == bid and x.get("stack_confined"):
                        removed["confined_self"] += 1
                    elif symbols[aid] or symbols[bid]:
                        removed["logging_global"] += 1
                        symbol = symbols[aid] or symbols[bid]
                        counts = stats["logging_symbols"]
                        counts[symbol] = counts.get(symbol, 0) + 1
                    else:
                        stats["retained"] += 1
                        yield [pi, indices[aid], indices[bid], OVERLAP_CODES.index(why)]
    return dict(schema=3,filter_summary=stats,stage="pre-lockset",instrumented_sha256=metadata["instrumented_sha256"],
                coverage=dict(whole_program_proven=False,diagnostics=issues),
                ros2_model=model,entrypoints=entries,mhp=pairs,entry_paths=evidence,
                entry_accesses=observations,access_sites=accesses,
                candidate_columns=["mhp","left_access","right_access","overlap_code"],
                overlap_codes=OVERLAP_CODES), candidates()


OVERLAP_CODES = ["unknown overlap","overlapping Andersen base candidates","unknown assignment effect"]
