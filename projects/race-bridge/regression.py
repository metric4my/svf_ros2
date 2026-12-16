from pathlib import Path
from bridge import run


ros = Path("../../benchmarks/ros2")
for case, src in [
    ("stack", Path("build/stack/stack.cpp")),
    ("guards", Path("fixtures/guards.cpp")), ("same", Path("build/same/same.cpp")),
    ("race_node_bind", ros/"data-race/race_node_bind.cpp"),
    ("case2", Path("../../experiments/svf/case2-timer-completed-x74rYu/original/case2_timer_completed_buggy.cpp")),
    ("twist_mux", ros/"real-world/twist_mux")]:
    out = Path("build")/case
    report = run(out/"result.json", src, out)
    assert set(report["summary"]["roots"].values()) == {"resolved"}
    assert len(report["filtered"]) + len(report["final_races"]) == report["summary"]["pre_lockset_candidates"]
    if case in ("guards", "same", "stack"):
        checks = {(23,37): "same_direct_this_field", (32,49): "same_scoped_declaration",
                  (25,42): "no_common_must_lock", (29,46): "both_shared",
                  (24,38): "instance_unproven"}
        if case=="stack":
            checks[24,38]="unique_main_stack_receiver"
        for lines, reason in checks.items():
            pairs = [x for x in report["filtered"]+report["final_races"]
                     if tuple(report["sides"][j]["site"]["source"]["line"] for j in x["sides"]) == lines]
            assert len(pairs)==3 and all(x.get("proof", x.get("reason"))==reason for x in pairs), (lines,pairs)
    else:
        assert not report["filtered"]
        if case=="case2":
            assert any({report["sides"][i]["site"]["source"].get("line") for i in x["sides"]}=={31,42}
                       for x in report["final_races"])
