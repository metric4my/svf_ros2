"""Render relationships from the same five tables published in result.json."""
import subprocess


def tree(model):
    tables = ["spins","executors","nodes","callback_groups","callbacks"]
    kinds = ["Spin","Executor","Node","CallbackGroup","Callback"]
    by_id = {row["id"]:row for t in tables for row in model[t]}
    names = sorted({r[k] for t in tables for r in model[t] for k in ("type","target") if r.get(k)})
    demangled = subprocess.run(["c++filt"],input="\n".join(names),text=True,capture_output=True,check=True)
    labels = dict(zip(names,demangled.stdout.splitlines()))
    seen, lines = set(), []
    def visit(depth,row,indent,link,groups=None):
        seen.add(row["id"])
        source=row.get("source",{})
        label=row.get("target") or row.get("type") or row.get("kind","")
        if depth==3 and row.get("implicit"): label="default "+label
        if depth==0: label="free spin" if row["free"] else "member spin"
        if depth==1: label=f'{row.get("workers")} worker(s)' + (" implicit" if row.get("implicit") else "")
        lines.append(f'{indent}{kinds[depth]} {labels.get(label,label).removeprefix("typeinfo name for ")}'
                     f' [{link}] {source.get("file","").split("/")[-1]}:{source.get("line","")}')
        if depth==4: return
        if depth<2:
            key="executor" if depth==0 else "node"
            must=[row.get("must_executor")] if depth==0 else row["must_nodes"]
            children=[(by_id[i],i in must) for i in row["may_"+key+"s"]]
            if depth==1:
                via_group = {nid for gid in row["may_groups"] for nid in by_id[gid]["may_nodes"]}
                children.extend((by_id[nid],False) for nid in sorted(via_group - set(row["may_nodes"])))
        else:
            key="node" if depth==2 else "group"
            children=[(child,child["must_"+key]==row["id"]) for child in model[tables[depth+1]]
                      if row["id"] in child["may_"+key+"s"] and
                      (depth!=2 or groups is None or child["id"] in groups)]
        for child, definite in children:
            restriction = row["may_groups"] if depth==1 and child["id"] not in row["may_nodes"] else None
            visit(depth+1,child,indent+"  ","must" if definite else "may",restriction)
        if depth==1 and row["may_groups"]:
            for gid in row["may_groups"]:
                g=by_id[gid]
                certainty="must" if gid in row["must_groups"] else "may"
                source=g.get("source",{})
                lines.append(f'{indent}  add_callback_group [{certainty}] {source.get("line","")} {gid}')

    for depth,t in enumerate(tables):
        for row in model[t]:
            if row["id"] not in seen: visit(depth,row,"","root" if depth==0 else "unbound")
    return "\n".join(lines)
