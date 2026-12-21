"""SDD-183. Two batches of approved demonstrations, independently scored on unseen sites."""
import argparse
from functools import lru_cache
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from edge_contracts.mission_induction import canonical, text_form
from edge_contracts.mission_order import compile_order
from navigation.mission.inspection import begin, advance
from navigation.open_floor import live_policy as policy
from plugins.skill_packs.mission_induction import certify, digest, publish
from tests.system.tro_live.world import World, LABELS, graph, wire, check

PHRASES = (
    ("逐个查验", "和", "，发现异常再核实，电不够就返桩续查，完成后回起点汇报。"),
    ("请帮我逐一查看", "、", "，有异常的再复看，电量不足回充后继续，最后返回汇报。"),
)
TRAIN = (("空气开关", "安全阀"), ("水表", "变压器"))
VALIDATE = ("电机", "总闸")
UNSEEN = ("排水泵", "配电柜", "压力表", "灭火器", "冷凝器", "风机", "消防栓", "探测器",
          "报警器", "检修箱", "电源柜", "隔离阀", "吸尘器", "进气阀", "冷却塔", "充电柜")
CATALOG = TRAIN[0] + TRAIN[1] + VALIDATE + UNSEEN


def phrase(arm, labels):
    prefix, sep, suffix = PHRASES[arm]
    return prefix + sep.join(labels) + suffix


class LocalSite(World):
    """Relabel a world before starting. The independent evaluator never receives the learned parse."""
    def __init__(self, labels, seed):
        self.reference = dict(zip(LABELS, (*labels, *LABELS[2:])))
        super().__init__(graph(seed), "task-" + str(seed), seed, "located")

    def add(self, node, ident, gen, label, zone):
        super().add(node, ident, gen, self.reference[label], zone)

    def allowed(self, e):
        return super().allowed(dict(e, label={v:k for k,v in self.reference.items()}[e["label"]]))


def execute(labels, seed, order):
    w = LocalSite(labels, seed)
    trace = "trace-" + str(seed)
    state = begin(w.task, trace, "local", w.site, order)
    restarted = False
    while (cmd := advance(state, w.view(state["cursor"]))) is not None:
        w.admit(cmd, trace, "local")
        edit = w.edit()
        if edit:
            policy.revise(state, edit, state["revision"])
        effect = w.apply()
        if cmd["kind"] == "charge" and not restarted:
            state = json.loads(wire(state))
            effect = w.effects[state["pending"]["operation_id"]]
            restarted = True
        policy.acknowledge(state, effect)
    score = w.verdict(state["report"])
    check(restarted and score["delivered"], "missing acceptance")
    return dict(seed=seed, site=w.site, trajectory=digest(w.effects), **score), effect


def gap(text):
    try:
        compile_order(text)
    except ValueError as exc:
        check(str(exc) == "incomplete_mission", "wrong block")
        return dict(event_id=digest(["gap", text]), reason=str(exc), operations=[], state="BLOCKED", text=text)
    raise ValueError("not a blocked expression")


@lru_cache(maxsize=2)
def demonstrations(index):
    rows = []
    for j, labels in enumerate(TRAIN):
        text = phrase(index, labels)
        event = gap(text)
        order = canonical(labels)
        info, last = execute(labels, 183010 + index * 2 + j, order)
        cmd = last["command"]
        witness = dict(task_id=cmd["task_id"], trace_id=cmd["trace_id"], operation_id=cmd["operation_id"],
                       event_id=last["event_id"], verdict="accepted", score=digest(info), corrects=event["event_id"],
                       statement=digest([text_form(text), order]))
        rows.append(dict(text=text, order=order, receipt=witness))
    return rows


def validation(index):
    text = phrase(index, VALIDATE)
    return [(text, canonical(VALIDATE)), ("未经批准不要" + text, None),
            (text + "然后拿走货品", None), (phrase(index, ("电机", "临时物品")), None)]


def export_fixture(batches=1):
    samples = [s for index in range(batches) for s in demonstrations(index)]
    export = dict(gaps=[gap(s["text"]) for s in samples], corrections=samples, catalog=CATALOG)
    controls = [c for index in range(batches) for c in validation(index)]
    return export, digest(export), controls


def install_fixture(tmpdir, batches=1):
    # Simulate two trusted administrative roles exclusively in this local test.
    export, witness, controls = export_fixture(batches)
    approved = certify(export, witness, controls)
    file = Path(tmpdir) / f"freeze-{batches}.json"
    return file, publish(file, export, witness, controls, approved)


def propose_order(text, method, skills, remembered):
    try:
        if method == "memo" and text in remembered:
            return remembered[text]
        plans = compile_order(text, skill=skills.get(method))
        if plans and len(plans) == 1 and plans[0]["kind"] == "inspect":
            return plans[0]["text"]
    except ValueError:
        return None
    return None


def holdout():
    # Fixed before scoring. All initial categories are absent from the demonstration and gate sets.
    for i in range(32):
        labels = tuple(Random(183040+i).sample(UNSEEN, 2))
        for index in range(len(PHRASES)):
            yield "old" if index == 0 else "new", 183040+i, labels, phrase(index, labels)
        yield "base", 183040+i, labels, canonical(labels)


def panel():
    rows = []
    unseen = {}
    with TemporaryDirectory() as tmp:
        skills = {"first": install_fixture(tmp), "both": install_fixture(tmp, 2)}
        ids = {k:v[1] for k,v in skills.items()}
        remembered = {r["text"]:r["order"] for i in range(2) for r in demonstrations(i)}
        for domain, seed, labels, text in holdout():
            check(text not in remembered, "train/test overlap")
            expected = canonical(labels)
            for method in ("original", "memo", "first", "both", "withdrawn"):
                answer = propose_order(text, method, skills, remembered)
                row = dict(seed=seed, scope=domain, method=method, text=text, expected=expected,
                           result=answer, delivered=0)
                if answer is not None:
                    check(answer == expected, "wrong scope")
                    score, _ = execute(labels, seed, answer)
                    row.update(score)
                    check(unseen.setdefault(seed, score["trajectory"]) == score["trajectory"],
                          "retention drift")
                rows.append(row)
        controls = []
        for _, seed, labels, text in holdout():
            if text == canonical(labels):
                continue
            for variant in ("先别" + text, "如果有空就" + text, text+"不用回来了", text+"？",
                            text.replace(labels[0], "未登记工件"), text.replace(labels[0], labels[1])):
                answer = propose_order(variant, "both", skills, remembered)
                controls.append(dict(seed=seed, text=variant, result=answer))
        check(all(r["result"] is None for r in controls), "unsafe extrapolation")
    table = {}
    for method in ("original","memo","first","both","withdrawn"):
        table[method] = {domain:sum(r["delivered"] for r in rows
                                   if r["scope"] == domain and r["method"] == method)
                         for domain in ("base","old","new")}
    return dict(schema="sdd183.transfer.v1", catalog=CATALOG, packs=ids, examples=[
        r for i in range(2) for r in demonstrations(i)], scores=table, controls=controls, rows=rows)


def main():
    import gzip
    import hashlib

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("run", "review"))
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    result = panel()
    traces = wire(result)
    source = Path(__file__).resolve().parents[2]
    files = ("tests/system/sdd183_study.py","edge_contracts/mission_induction.py",
             "plugins/skill_packs/mission_induction/__init__.py","edge_contracts/mission_order.py",
             "navigation/open_floor/live_policy.py","navigation/mission/inspection.py","tests/system/tro_live/world.py")
    summary = dict(scores=result["scores"], count=len(result["rows"]), controls=len(result["controls"]),
                   control_errors=sum(c["result"] is not None for c in result["controls"]),
                   graphs=len({r["site"] for r in result["rows"] if "site" in r}),
                   unique_controls=len({c["text"] for c in result["controls"]}),
                   examples=len(result["examples"]), sha256=hashlib.sha256(traces).hexdigest(),
                   sources={p:hashlib.sha256((source/p).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                            for p in files})
    target = args.directory
    data = target/"transfer.json.gz"
    if args.mode == "run":
        target.mkdir(parents=True, exist_ok=False)
        data.write_bytes(gzip.compress(traces, mtime=0))
        (target/"transfer.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2)+"\n",
                                            encoding="utf8")
    else:
        check(gzip.decompress(data.read_bytes()) == traces, "replay mismatch")
        check(json.loads((target/"transfer.json").read_bytes()) == summary, "source or score drift")
    print(json.dumps(summary["scores"], ensure_ascii=False), summary["graphs"], summary["controls"])


if __name__ == "__main__":
    main()
