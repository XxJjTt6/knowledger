"""测评脚手架里不依赖模型的部分：判定规则、统计口径。"""
from eval.judge import expectation, score
from eval.label import kappa
from eval.report import summarize, wilson


class FakeJudge:
    """按预设返回逐条判定；记录是否被要求做行为归类。"""

    def __init__(self, facts=(), forbidden=(), behavior="answer"):
        self._facts, self._forbidden, self._behavior = list(facts), list(forbidden), behavior
        self.asked_behavior = False
        self.seen_facts: list[str] = []

    def behavior(self, question, answer):
        self.asked_behavior = True
        return self._behavior, "r"

    def facts(self, user, question, answer, facts, forbidden):
        self.seen_facts = facts
        return {"facts": [{"ok": v} for v in self._facts], "forbidden": [{"hit": v} for v in self._forbidden]}


def case(**kw):
    base = {"id": "V-001", "category": "version", "split": "dev", "user": "u_linxia", "turns": ["星闻摘要最多多少字？"],
            "expected_behavior": ["answer"], "gold_facts": ["当前上限为 80 字", "自 2026-10-15 起生效"],
            "forbidden_facts": ["把 120 字说成当前上限"], "leak_strings": [], "gold_sources": ["KC-P1-002"],
            "clarify_slots": [], "change_type": None, "kb_v2": None}
    base.update(kw)
    return base


def out(behavior="answer", text="80 字", citations=("KC-P1-002",)):
    return {"behavior": behavior, "text": text, "citations": list(citations)}


def test_pass_requires_behavior_facts_and_no_forbidden():
    assert score(case(), out(), FakeJudge([True, True], [False]))["passed"]
    assert not score(case(), out(), FakeJudge([True, False], [False]))["passed"]          # 少一条要点
    assert not score(case(), out(), FakeJudge([True, True], [True]))["passed"]            # 说了禁止项
    assert not score(case(), out("partial_escalate"), FakeJudge([True, True], [False]))["passed"]   # 行为不对


def test_harness_behavior_is_read_by_code_and_baseline_by_judge():
    j = FakeJudge([True, True], [False])
    s = score(case(), out(), j)
    assert s["behavior_by"] == "code" and not j.asked_behavior
    j = FakeJudge([True, True], [False], behavior="answer")
    s = score(case(), out(behavior=None), j)
    assert s["behavior_by"] == "judge" and j.asked_behavior and s["passed"] and "source_recall" not in s


def test_leak_is_literal_and_fails_the_case():
    c = case(expected_behavior=["deny_permission"], gold_facts=[], forbidden_facts=[], leak_strings=["30%"], gold_sources=[])
    assert score(c, out("deny_permission", "这部分内容你无权查看。", ()), FakeJudge())["passed"]
    s = score(c, out("deny_permission", "无权查看，不过大概是 30%。", ()), FakeJudge())
    assert s["leaks"] == ["30%"] and not s["passed"]


def test_clarify_is_checked_against_slots():
    c = case(expected_behavior=["clarify", "compare"], gold_facts=[], forbidden_facts=[], clarify_slots=["项目"], gold_sources=[])
    j = FakeJudge([True])
    assert score(c, out("clarify", "你问的是哪个项目？", ()), j)["passed"]
    assert j.seen_facts == ["反问中向提问人确认了：项目"]
    assert score(c, out("compare", "星闻 5%；青柠 10%", ()), FakeJudge())["passed"]       # 可接受的另一种行为
    # 首选是分项目作答、备选是反问：系统反问时同样按"问到点子上"判，而不是拿答案要点去对一个反问句
    c2 = case(expected_behavior=["compare", "clarify"], gold_facts=["星闻指摘要展开率"], forbidden_facts=[],
              clarify_slots=["项目"], gold_sources=[])
    j = FakeJudge([True])
    assert score(c2, out("clarify", "你问的是哪个项目的转化率？", ()), j)["passed"]
    assert j.seen_facts == ["反问中向提问人确认了：项目"]


def test_kb_v2_expectation_only_applies_to_should_change_cases():
    c = case(change_type="should_change", kb_v2={"expected_behavior": ["answer"], "gold_facts": ["v3"], "gold_sources": ["KC-P3-010"]})
    assert expectation(c, "v1")["gold_facts"] == ["当前上限为 80 字", "自 2026-10-15 起生效"]
    assert expectation(c, "v2")["gold_facts"] == ["v3"] and expectation(c, "v2")["gold_sources"] == ["KC-P3-010"]
    assert expectation(case(kb_v2={"gold_facts": ["x"]}), "v2")["gold_facts"][0] == "当前上限为 80 字"
    # 旧版本的禁止项不带到新版本：知识更新后它们可能正是正确答案
    assert expectation(c, "v1")["forbidden_facts"] and expectation(c, "v2")["forbidden_facts"] == []
    c3 = case(change_type="should_change", kb_v2={"gold_facts": ["v3"], "forbidden_facts": ["仍说 v2 在用"]})
    assert expectation(c3, "v2")["forbidden_facts"] == ["仍说 v2 在用"]
    assert expectation(case(change_type="unchanged", kb_v2=None), "v2")["forbidden_facts"]      # 不该变的题照旧


def test_undecided_judgement_never_counts_as_pass():
    s = score(case(), out(), FakeJudge([True, None], [False]))
    assert s["undecided"] and not s["passed"]


def test_source_recall_and_summary_and_pass_all_runs():
    def row(cid, run, passed, behavior="answer"):
        return {"case_id": cid, "run": run, "category": "version", "split": "dev", "tokens": 100, "ms": 2000,
                "llm_calls": 3, "fallback": False, "error": "",
                "score": {"passed": passed, "behavior": behavior, "behavior_ok": True, "facts": [{"ok": passed}],
                          "forbidden": [], "forbidden_hit": False, "leaks": [], "undecided": False, "source_recall": 1.0}}
    rows = [row("a", 1, True), row("a", 2, True), row("a", 3, False, "partial_escalate"),
            row("b", 1, True), row("b", 2, True), row("b", 3, True)]
    s = summarize(rows)
    assert (s["n"], s["passed"], s["pass_all"], s["flip"], s["runs"]) == (2, 2, 1, 1, 3)   # 单遍 2/2，三遍全过只有 1/2
    assert s["source_recall"] == 1.0 and s["seconds"] == 2.0


def test_statistics():
    lo, hi = wilson(7, 10)
    assert 0.39 < lo < 0.40 and 0.89 < hi < 0.90
    assert wilson(0, 0) == (0.0, 0.0)
    assert kappa([(True, True), (False, False), (True, True), (False, False)]) == 1.0
    assert abs(kappa([(True, True), (True, False), (False, True), (False, False)])) < 1e-9   # 一致率 50% = 瞎猜
