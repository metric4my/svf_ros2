"""Flow-insensitive Jazzy/Linux x86-64 registration facts; IDs denote sites."""
from collections import defaultdict

NODE = "_ZN6rclcpp4Node"
GROUP = NODE + "21create_callback_groupE"
TIMER = NODE + "17create_wall_timerI"
FREE_TIMER = ("_ZN6rclcpp12create_timerI", "_ZN6rclcpp17create_wall_timerI")
SUB = NODE + "19create_subscriptionI"
GPTR = "_ZNSt10shared_ptrIN6rclcpp13CallbackGroupEE"
EXEC = "_ZN6rclcpp9executors"
MULTI = EXEC + "21MultiThreadedExecutor"
SINGLE = EXEC + "22SingleThreadedExecutor"


STATIC = EXEC + "28StaticSingleThreadedExecutor"

def spin(fn):
    return fn.startswith(("_ZN6rclcpp4spinE", "_ZN6rclcpp4spinI", "_ZN6rclcpp9spin_some",
                          "_ZN6rclcpp26spin_until_future_complete")) or (
        fn.startswith(("_ZN6rclcpp8Executor", MULTI, SINGLE)) and
        any(marker in fn for marker in ("4spinE", "9spin_some", "9spin_once", "8spin_all",
                                        "26spin_until_future_complete")))


def build_model(facts, metadata):
    values = facts["values"]
    calls = facts["calls"]
    indexed = {c["id"]: c for c in calls + facts["library_calls"]}
    app = sorted(f["name"] for f in facts["functions"] if f["app"])
    def bases(v, field="bases"):
        return set(values.get(v, {}).get(field, ()))

    def key(v):
        info = values.get(v, {})
        return info.get("gep_base", v), info.get("offset", 0)

    groups, registrations, executors, associations, spins, entries = [], [], [], [], [], []
    by_storage, copies = defaultdict(list), defaultdict(set)
    for c in calls:
        fn, a = c["direct"], c["args"]
        if fn.startswith(GROUP) and c["sret"] and len(a) == 4:
            g = dict(site=c["id"], once_in_main=c["once_in_main"], source=c["source"], storage=a[0], node=a[1], kind={"#0":"exclusive","#1":"reentrant"}.get(a[2],"unknown"),
                     auto_add={"#0":False,"#1":True}.get(a[3]))
            groups.append(g)
            by_storage[key(a[0])].append(g)
        elif fn.startswith(GPTR) and len(a) == 2 and ("C2ERK" in fn or "C1ERK" in fn or "aSEO" in fn or "aSERK" in fn):
            copies[key(a[0])].add(key(a[1]))
        elif fn.startswith((SINGLE+"C1E", SINGLE+"C2E", MULTI+"C1E", MULTI+"C2E",STATIC+"C1E",STATIC+"C2E")):
            count = 1 if fn.startswith((SINGLE,STATIC)) else None
            if fn.startswith(MULTI) and len(a)>2 and a[2].startswith("#"):
                count = int(a[2][1:]) or "hardware (at least two)"
            executors.append(dict(site=c["id"], source=c["source"], receiver=a[0], workers=count))
        elif c.get("virtual_kind") in ("add_node","add_callback_group") or fn.startswith(("_ZN6rclcpp8Executor8add_nodeE","_ZN6rclcpp8Executor18add_callback_groupE")):
            associations.append(dict(site=c["id"], api=c.get("virtual_kind",fn), executor=a[0], argument=a[1]))
        elif c.get("virtual_kind")=="spin" or spin(fn):
            spins.append(dict(site=c["id"], operand=a[0], free=not c.get("virtual_kind") and not fn.startswith((MULTI,SINGLE,"_ZN6rclcpp8Executor"))))
        elif fn.startswith(GPTR) and (len(a)==1 and ("C1Ev" in fn or "C2Ev" in fn)
                or len(a)==2 and a[1]=="null" and fn.endswith(("C1EDn","C2EDn"))):
            by_storage[key(a[0])].append(dict(site="default",kind="exclusive"))

    def group_origins(v, seen):
        if v in seen:
            return []
        result = list(by_storage[v])
        for src in copies.get(v,()):
            result.extend(group_origins(src, seen | {v}))
        return result

    def immutable_group(v, records):
        # Proof limited to a single main-local factory result, never reassigned,
        # and one private by-value copy passed to the timer API.
        if len(records)!=1 or not records[0].get("once_in_main"):
            return None
        origin=records[0].get("storage")
        original=values.get(origin,{})
        if not original.get("once_in_main") or copies[key(origin)]:
            return None
        allowed_copy=lambda fn:fn.startswith((GPTR+"C1ERK",GPTR+"C2ERK"))
        for use in original["uses"]:
            fn,arg=use.get("fn",""),use.get("arg")
            if not ((fn.startswith(GROUP) and arg==0) or (allowed_copy(fn) and arg==1)
                    or (fn.startswith(GPTR+"D") and arg==0)):
                return None
        temp=values.get(v,{})
        if not temp.get("alloca") or copies[key(v)]!={key(origin)}:
            return None
        for use in temp["uses"]:
            fn,arg=use.get("fn",""),use.get("arg")
            if not ((allowed_copy(fn) and arg==0) or (fn.startswith(TIMER) and arg==4)
                    or (fn.startswith(GPTR+"D") and arg==0)):
                return None
        return records[0]["site"]

    nodes = [dict(id=c["id"], source=c["source"], receiver=c["args"][0],
                  type=c.get("node_type_symbol", "rclcpp::Node"))
             for c in indexed.values() if c.get("node_constructor") and not c.get("delegating_node_constructor")]

    def node_links(operand, managed=False):
        field = "pointee_contents_bases" if managed else "bases"
        pts = bases(operand, field)
        matches = [n for n in nodes if (not managed and operand == n["receiver"])
                   or pts & bases(n["receiver"])]
        must = None
        if len(matches) == 1:
            n = matches[0]
            if (not managed and operand == n["receiver"]) or (len(pts)==1 and pts==bases(n["receiver"])):
                must = n["id"]
        return must, [n["id"] for n in matches or nodes]

    def unique(seq):
        return next(iter(seq)) if len(seq)==1 else None

    for g in groups:
        g["id"] = g["site"]
        g["must_node"], g["may_nodes"] = node_links(g["node"])
    default = [dict(id="default@"+n["id"],kind="exclusive",source=n["source"],must_node=n["id"],
                    may_nodes=[n["id"]],implicit=True,auto_add=True) for n in nodes]
    group_ids = {g["id"]:g for g in groups + default}
    for e in executors:
        e.update(id=e["site"], must_nodes=[], may_nodes=[], must_groups=[], may_groups=[])
    for a in associations:
        for e in executors:
            if a["executor"] != e["receiver"] and not bases(a["executor"]) & bases(e["receiver"]):
                continue
            if a["api"]=="add_node" or "8add_nodeE" in a["api"]:
                must, may = node_links(a["argument"], True)
                field = "nodes"
            else:
                origins = group_origins(key(a["argument"]), set())
                may = sorted({g["site"] for g in origins if g["site"] != "default"} |
                             {g["id"] for g in groups if key(a["argument"]) == key(g["storage"]) or
                              bases(a["argument"]) & bases(g["storage"])})
                must = unique([g["id"] for g in groups if a["argument"]==g["storage"]])
                if not may:
                    may = sorted(group_ids)
                field = "groups"
            e["may_"+field] = sorted(set(e["may_"+field]) | set(may))
            if must and a["executor"]==e["receiver"] and must not in e["must_"+field]:
                e["must_"+field].append(must)

    for s in spins:
        c = indexed[s["site"]]
        s.update(id=s["site"],source=c["source"])
        if s["free"] and c["direct"].startswith(("_ZN6rclcpp4spinE","_ZN6rclcpp4spinI")):
            must, may = node_links(s["operand"], True)
            eid = "implicit@"+s["site"]
            executors.append(dict(id=eid,site=eid,source=c["source"],workers=1,implicit=True,
                                  must_nodes=[must] if must else [],may_nodes=may,must_groups=[],may_groups=[]))
            s.update(must_executor=eid, may_executors=[eid])
        else:
            owners = [e["id"] for e in executors if e.get("receiver")==s["operand"]]
            may = owners or [e["id"] for e in executors if bases(e.get("receiver")) & bases(s["operand"])]
            s.update(must_executor=unique(owners),may_executors=may or [e["id"] for e in executors])

    for event in metadata["events"]:
        c = indexed[event["registration_key"]]
        kind = event["kind"]
        roots = [event["target"]] if event.get("target") else app
        entry = dict(id=event["event_id"],kind=kind,roots=roots,source=c["source"],group=None,
                     domain="UNKNOWN" if kind=="external" else kind)
        entries.append(entry)
        if kind not in ("timer","service","subscription"):
            continue
        entry["kind"]="callback"
        a, fn = c["args"],c["direct"]
        roles = c.get("parameters",{})
        def arg(role):
            index = roles.get(role)
            return a[index] if index is not None and index<len(a) else None
        node = a[1] if fn.startswith(NODE) and c["sret"] else arg("node_base") or arg("node")
        group = arg("group")
        if fn.startswith(TIMER) and len(a)==6: group=a[4]
        if kind=="service" and fn.startswith(NODE) and len(a)==6: group=a[5]
        origins = group_origins(key(group),set()) if group else []
        if kind=="subscription":
            options = arg("options") or (a[5] if fn.startswith(SUB) and len(a)==7 else None)
            uses = values.get(options,{}).get("uses",[])
            ctor="_ZN6rclcpp32SubscriptionOptionsWithAllocator"
            if any(u.get("fn","").startswith(ctor) and u["fn"].endswith(("C1Ev","C2Ev")) for u in uses) and all(
                (u.get("fn")==fn and u.get("arg")==5) or (u.get("fn","").startswith(ctor) and
                u["fn"].endswith(("C1Ev","C2Ev","D1Ev","D2Ev"))) for u in uses):
                origins=[dict(site="default")]
            else:
                origins=[g for field in copies if field[0]==options for g in group_origins(field,set())]
        must_node, may_nodes = node_links(node)
        origins_ids={g["site"] for g in origins}
        possible={i for i in origins_ids if i!="default"}
        if "default" in origins_ids: possible.update("default@"+n for n in may_nodes)
        proof=immutable_group(group,origins) if group else None
        must_group=proof or ("default@"+must_node if origins_ids=={"default"} and must_node else None)
        if not possible:
            possible={g["id"] for g in group_ids.values() if set(g["may_nodes"]) & set(may_nodes)}
        cb=dict(id=entry["id"],kind=kind,source=c["source"],registration_key=c["id"],
                target=event.get("target"),must_node=must_node,may_nodes=may_nodes,
                must_group=must_group,may_groups=sorted(possible))
        registrations.append(cb)
        entry["group"]=proof if proof and group_ids[proof]["kind"]=="exclusive" else None
        entry["must_group"]=must_group
        entry["group_kind"]=group_ids[must_group]["kind"] if must_group else "unknown"
        # A global single-worker proof requires a unique servicing executor, observed
        # membership and a single dynamic main-local spin, without unresolved dispatch.
        if (len(spins)==1 and len(executors)==1 and not any(
            (not other["direct"] and (not other["targets"] or any(spin(t) for t in other["targets"]))) or
            "remove_callback_group" in other["direct"] or "remove_node" in other["direct"]
            for other in calls)):
            s,e=spins[0],executors[0]
            auto=must_group and group_ids[must_group]["auto_add"] is True
            member = (must_group and must_group in e["must_groups"]) or (auto and must_node in e["must_nodes"])
            if member and s["must_executor"]==e["id"] and e["workers"]==1 and indexed[s["site"]]["once_in_main"]:
                entry["serial_executor"]=e["id"]

    if "main" in app: entries.append(dict(id="main",kind="main",roots=["main"],domain="main"))
    return dict(nodes=nodes,callback_groups=groups+default,callbacks=registrations,
                executors=executors,spins=spins),entries
