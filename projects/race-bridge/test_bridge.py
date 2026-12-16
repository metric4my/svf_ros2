import json
from pathlib import Path
import subprocess
import sys
import unittest
from bridge import SOLVER, align, decide, write


class TestBridge(unittest.TestCase):
    def test_entry_contexts(self):
        src = Path("fixtures/entries.cpp").resolve()
        dest = Path("build/contexts")
        dest.mkdir(parents=True, exist_ok=True)
        names = ["guarded", "reader", "unguarded", "maybe", "local", "manual", "helper"]
        lines = src.read_text().splitlines()
        entries = [dict(entry_id=n, function=n, file=str(src), line=next(
            i for i,l in enumerate(lines,1) if l.startswith("void "+n+"(")), **{"lambda":False})
                   for n in names]
        write(dest/"entries.json", entries)
        subprocess.run([sys.executable, "-B", SOLVER, src, "--entries", dest/"entries.json",
                        "-o", dest/"locks.json"], check=True)
        rows = json.loads((dest/"locks.json").read_text())["entries"]
        points = {n:[a for a in rows[n]["accesses"] if a["variable"]=="payload"] for n in names}
        held = {n:points[n][0]["must_locks"] for n in names}
        for n in ("helper", "unguarded", "maybe"):
            self.assertEqual(held[n], [])
        self.assertTrue(points["maybe"][0]["may_locks"])
        self.assertEqual(held["local"][0]["ownership"], "other")
        self.assertEqual(held["manual"][0]["mode"], "shared")
        self.assertFalse(points["manual"][1]["must_locks"])
        self.assertEqual(held["reader"][0]["mode"], "shared")
        self.assertEqual(held["guarded"][0]["mode"], "exclusive")
        self.assertIn("proof", decide(points["guarded"][0], points["reader"][0]))

    def test_alignment(self):
        path = str(Path("fixtures/entries.cpp").resolve())
        site = dict(function="f", kind="read", source=dict(file=path,line=6))
        lock = dict(name="gate", ownership="global_or_static", declaration=[path,3], mode="exclusive")
        rows = [dict(variable="payload", must_locks=[lock], may_locks=[lock], direct_this_member=False),
                dict(variable="other", must_locks=[], may_locks=[], direct_this_member=False)]
        def match():
            return align(site, "e", {("e",path,6,"helper",False):rows}, {"f":"helper()"}, {})
        self.assertEqual(match()["status"], "intersection")
        self.assertFalse(match()["must_locks"])
        rows[1]["must_locks"] = [lock]
        self.assertTrue(match()["must_locks"])
        rows[1]["lock_context_unknown"] = True
        self.assertFalse(match()["must_locks"])
        self.assertEqual(match()["status"], "unknown_context")
        site["source"] = {}
        self.assertEqual(match()["status"], "missing_debug")

    def test_singleton_requires_noncyclic_constructor(self):
        from bridge import stack_receivers
        root = Path("build/stack")
        if not (root/"facts.json").exists():
            self.skipTest("run bash guards.sh first")
        r = json.loads((root/"result.json").read_text())
        f = json.loads((root/"facts.json").read_text())
        from bridge import roots_and_names
        _, names = roots_and_names(r, f)
        receivers = stack_receivers(r, f, names)
        self.assertEqual(len(receivers), 2)
        keys = {v["constructor"] for v in receivers.values()}
        self.assertEqual(len(keys), 1)
        for call in f["calls"]:
            if call["ir_inst_key"] in keys:
                call["once_in_main"] = False
        self.assertFalse(stack_receivers(r, f, names))
