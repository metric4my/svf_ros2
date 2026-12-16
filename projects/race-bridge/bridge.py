"""Bridge schema-3 pre-lockset reports to the optional Cppcheck entry mode."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import linecache
from pathlib import Path
import re
import subprocess
import sys

SOLVER = Path(__file__).resolve().parents[1] / "lockset-entry/src/lockset_analysis.py"


def write(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def canonical(name):
    # Keep namespaces/classes. Source ranges disambiguate overloads and lambdas.
    lam = bool(re.search(r'::(?:\{lambda|\$_\d+::operator)', name))
    name = name.split("(")[0]
    while re.search(r"<[^<>]*>", name):
        name = re.sub(r"<[^<>]*>", "", name)
    return name.split()[-1] if name.split() else "", lam


def roots_and_names(r, facts):
    locs = defaultdict(list)
    for a in r["access_sites"] + facts.get("calls", []):
        loc = a.get("source") or {}
        if loc.get("file") and loc.get("line"):
            locs[a["function"]].append((str(Path(loc["file"]).resolve()), loc["line"]))
    symbols = set(locs)
    symbols.update(c["direct"] for c in facts.get("calls", [])
                   if c["function"]=="main" and c.get("direct"))
    for e in r["entrypoints"]:
        symbols.update(e["roots"])
        symbols.update(r["entry_paths"][e["id"]])
    symbols = sorted(symbols)
    result = subprocess.run(["c++filt"], input="\n".join(symbols)+"\n", text=True,
                            capture_output=True, check=True)
    names = dict(zip(symbols, result.stdout.splitlines(), strict=True))
    entries = []
    for e in r["entrypoints"]:
        roots = e["roots"]
        paths = r["entry_paths"][e["id"]]
        if e["kind"] == "thread" and paths:
            roots = [k for k in paths if len(paths[k]) == min(map(len, paths.values()))]
        key = roots[0] if len(roots)==1 else ""
        file, line = min(locs[key], default=("", 0))
        name = names.get(key, "<unresolved>")
        fn, lam = canonical(name)
        entries.append({"entry_id": e["id"], "demangled": name, "function": fn,
                        "lambda": lam, "file": file, "line": line, "root": key})
    return entries, names


def stack_receivers(r, facts, names):
    """Prove identity only for the callback's own this, never for callee receivers."""
    values = facts.get("values", {})
    functions = {f["name"]:f for f in facts.get("functions", [])}
    receivers = {}
    for entry in r["entrypoints"]:
        if entry["kind"] != "callback" or len(entry["roots"]) != 1:
            continue
        root, = entry["roots"]
        fn, lam = canonical(names[root])
        cls = fn.rpartition("::")[0]
        if not cls or lam:
            continue
        formals = functions.get(root, {}).get("formals", [])
        this = next((values.get(f["value"], {}) for f in formals if f["index"]==0), {})
        bases = this.get("bases", [])
        if len(bases)!=1 or this.get("objects")!=bases or this.get("points_to_status")!="resolved":
            continue
        slots = [k for k,v in values.items() if v.get("alloca")=="main" and v.get("once_in_main")
                 and v.get("objects")==bases and v.get("bases")==bases
                 and v.get("allocated_type") in ("class."+cls, "struct."+cls)]
        if len(slots)!=1:
            continue
        ctor = cls+"::"+cls.split("::")[-1]
        calls = [c for c in facts["calls"] if c["function"]=="main" and c["args"][:1]==slots
                 and c.get("direct") and canonical(names[c["direct"]])[0]==ctor]
        if len(calls)==1 and calls[0].get("once_in_main"):
            receivers[entry["id"], root] = dict(slot=slots[0], object=bases[0], owner=cls,
                                                 constructor=calls[0]["ir_inst_key"])
    return receivers


def lock_id(lock):
    return lock["ownership"], lock["name"], tuple(lock["declaration"])


def merge(rows, must):
    sets = [{lock_id(x): x for x in row["must_locks" if must else "may_locks"]} for row in rows]
    if not sets:
        return []
    ids = (set.intersection if must else set.union)(*(set(s) for s in sets))
    result = []
    for k in sorted(ids, key=str):
        locks = [s[k] for s in sets if k in s]
        modes = {x["mode"] for x in locks}
        if must:
            result.append(dict(locks[0], mode="exclusive" if modes=={"exclusive"} else "shared"))
        else:
            result.extend(dict(locks[0], mode=m) for m in sorted(modes))
    return result


def align(site, entry, index, names, facts):
    loc = site.get("source") or {}
    line, file = loc.get("line"), loc.get("file")
    out = dict(entry_id=entry, site=site, must_locks=[], may_locks=[], variables=[], field=None)
    if not line or not file:
        return dict(out, status="missing_debug")
    file = str(Path(file).resolve())
    fn, lam = canonical(names[site["function"]])
    rows = index.get((entry, file, line, fn, lam), [])
    out.update(function=fn)
    if not rows:
        return dict(out, status="no_match")
    text = linecache.getline(file, line)
    col = loc.get("column", 0)
    token = re.match(r'(?:\+\+|--)?(?:this->)?([a-zA-Z_]\w*)', text[col-1:]) if col else None
    symbol = facts.get("values", {}).get(site.get("base"), {}).get("global")
    hint = symbol or (token.group(1) if token else None)
    matched = [x for x in rows if x["variable"].split("::")[-1]==hint]
    if symbol and not matched:
        return dict(out, status="symbol_mismatch")
    if len(matched)==1:
        rows = matched
    out.update(variables=sorted({x["variable"] for x in rows}), may_locks=merge(rows, False))
    if any(x.get("lock_context_unknown") for x in rows):
        return dict(out, status="unknown_context")
    if not text or re.search(r'\b[A-Z_][A-Z_0-9]+\s*\(', text):
        return dict(out, status="source_uncertain")
    status = "exact" if len(rows)==1 else "intersection"
    out.update(status=status, must_locks=merge(rows, True),
               source_columns=[row.get("column") for row in rows])
    # Reject implicit calls through other objects and pointer/container dereferences.
    # LLVM often marks the assignment operator instead of the LHS identifier.
    field_name = re.escape(rows[0]["variable"].split("::")[-1])
    member = r"(?:this\s*->\s*)?" + field_name
    statement = (r"(?:(?:\+\+|--)\s*" + member + "|" + member + r"\s*(?:\+\+|--))")
    if site["kind"] == "write":
        statement += "|" + member + r"\s*[-+*/]?=\s*[-+]?\w+"
    elif site["kind"] == "read" and hint == rows[0]["variable"].split("::")[-1]:
        statement += r"|(?:return\s+|(?:\w+\s+)?\w+\s*=\s*)" + member
    statement = "(?:" + statement + ")"
    # A field token alone cannot prove the address of a pointee or a summary effect.
    if (len(rows)==1 and rows[0]["direct_this_member"] and not symbol
            and site.get("access_role") in ("read","write")
            and re.fullmatch(r"\s*" + statement + r"\s*;\s*(?://.*)?", text)):
        out["field"] = rows[0]["variable"]
    return out


def decide(a, b):
    reason = "no_common_must_lock"
    for left in a["must_locks"]:
        for right in b["must_locks"]:
            if lock_id(left) != lock_id(right):
                continue
            if "exclusive" not in (left["mode"], right["mode"]):
                reason = "both_shared"
                continue
            if left["ownership"] == "global_or_static":
                proof = "same_scoped_declaration"
            elif (left["ownership"] == "member_of_this" and a["field"] and a["field"]==b["field"]
                  and left["name"].rpartition("::")[0]==a["field"].rpartition("::")[0]):
                proof = "same_direct_this_field"
            elif (left["ownership"] == "member_of_this" and a.get("receiver")
                  and a["receiver"] == b.get("receiver")
                  and a["receiver"]["owner"] == left["name"].rpartition("::")[0]):
                proof = "unique_main_stack_receiver"
            else:
                reason = "instance_unproven"
                continue
            return dict(proof=proof, lock=left["name"], declaration=left["declaration"],
                        modes=[left["mode"], right["mode"]])
    if any(x["status"] not in ("exact","intersection") for x in [a,b]):
        reason = "alignment_or_context_incomplete"
    return dict(reason=reason)


def join(r, facts, entries, names, locks):
    receivers = stack_receivers(r, facts, names)
    index = defaultdict(list)
    for entry, data in locks["entries"].items():
        for row in data["accesses"]:
            loc = row["location"]
            index[entry, loc["file"], loc["line"], row["function"], bool(row["lambda_ranges"])].append(row)
    counts = Counter(dict.fromkeys(["exact","intersection","no_match","missing_debug",
                                    "unknown_context","source_uncertain","symbol_mismatch"], 0))
    sides, cache = [], {}
    filtered, kept = [], []
    for i, (pair, l, h, ov) in enumerate(r["candidates"]):
        mhp = r["mhp"][pair]
        ids = []
        for entry, n in [(mhp["left"], l), (mhp["right"], h)]:
            if (entry,n) not in cache:
                cache[entry,n] = len(sides)
                side = align(r["access_sites"][n], entry, index, names, facts)
                side["receiver"] = receivers.get((entry, side["site"]["function"]))
                side["path"] = r["entry_paths"][entry].get(side["site"]["function"], [])
                sides.append(side)
            ids.append(cache[entry,n])
            counts[sides[ids[-1]]["status"]] += 1
        evidence = decide(*(sides[k] for k in ids))
        target = filtered if "proof" in evidence else kept
        target.append(dict(candidate=i, sides=ids, mhp=pair, overlap=r["overlap_codes"][ov], **evidence))
    stats = dict(pre_lockset_candidates=len(r["candidates"]), filtered_by_lockset=len(filtered),
                 final_races=len(kept), alignment=dict(counts),
                 alignment_pct={k: round(100*v/counts.total(), 3) for k,v in counts.items()} if counts.total() else {},
                 reasons=dict(Counter(x["reason"] for x in kept)),
                 proofs=dict(Counter(x["proof"] for x in filtered)),
                 roots={k:v["status"] for k,v in locks["entries"].items()})
    return dict(summary=stats, instrumented_sha256=r["instrumented_sha256"], ros2_model=r["ros2_model"],
                entrypoints=r["entrypoints"], source_roots=entries, mhp=r["mhp"],
                sides=sides, filtered=filtered, final_races=kept)


def run(result, source, out):
    out.mkdir(parents=True, exist_ok=True)
    r = json.loads(result.read_text())
    bc = result.with_name("instrumented.bc")
    if bc.exists():
        with bc.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest()!=r["instrumented_sha256"]:
                raise ValueError("instrumented.bc digest mismatch")
    path = result.with_name("facts.json")
    facts = json.loads(path.read_text()) if path.exists() else {}
    entries, names = roots_and_names(r, facts)
    write(out/"entries.json", entries)
    subprocess.run([sys.executable, "-B", SOLVER, source, "--entries", out/"entries.json",
                    "-o", out/"locks.json"], check=True)
    report = join(r, facts, entries, names, json.loads((out/"locks.json").read_text()))
    write(out/"final_races.json", report)
    print(out, {k:v for k,v in report["summary"].items() if k!="roots"})
    return report


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    for arg in ["result", "source", "out"]:
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    run(args.result, args.source, args.out)
