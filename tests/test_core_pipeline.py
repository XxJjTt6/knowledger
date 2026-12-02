"""核心确定性环节的测试：检索、证据包、裁决决策表、输出校验、保底模板。
测试数据取自陷阱设计表里的场景（数值与语料一致）。"""
from datetime import date

import pytest

from core.context.evidence import build_pack
from core.guards.output import Answer, fallback, validate
from core.kb.search import CardIndex
from core.kb.store import KnowledgeBase, load_registry, make_snapshot
from core.models import Card, State
from core.runtime.policy import Behavior, Sufficiency, adjudicate

D = date.fromisoformat
NOW = D("2026-12-02")


def card(id, rule_key, scope, body, status="active", **kw) -> Card:
    base = dict(id=id, title=kw.pop("title", id), rule_key=rule_key, scope=scope, type="rule",
                status=status, recorded_at=D("2026-09-01"), authority="A", owner="u_x",
                sources=[{"doc": "X-01", "loc": "决议", "quote": body}],
                last_verified=D("2026-11-25"), body=body)
    base.update(kw)
    return Card(**base)


@pytest.fixture(scope="module")
def kb() -> KnowledgeBase:
    return KnowledgeBase([
        # T1：星闻摘要字数 120 → 80
        card("KC-P1-001", "p1/AI摘要/字数上限", "p1", "星闻 AI 摘要最多 120 字。", status="superseded",
             title="星闻摘要字数上限", effective_from=D("2026-09-10"), effective_to=D("2026-10-14"),
             superseded_by="KC-P1-002", questions=["星闻摘要最多多少字"]),
        card("KC-P1-002", "p1/AI摘要/字数上限", "p1", "星闻 AI 摘要长度不超过 80 字，自 2026-10-15 起生效。",
             title="星闻摘要长度约束", effective_from=D("2026-10-15"), supersedes="KC-P1-001"),
        # T4/T6：抽检比例与灰度首档
        card("KC-G-003", "general/AI生成内容/人工抽检比例", "general", "AI 生成内容上线前人工抽检比例不低于 5%。",
             title="通用人工抽检比例", effective_from=D("2026-09-01"), keywords=["抽检"]),
        card("KC-P1-009", "p1/AI摘要/人工抽检比例", "p1", "星闻 AI 摘要上线前人工抽检比例为 5%。",
             title="星闻人工抽检比例", effective_from=D("2026-09-10"), keywords=["抽检"]),
        card("KC-P2-014", "p2/合成音频/人工抽检比例", "p2", "青柠听书 AI 合成音频上线前人工抽检比例为 10%，自 2026-10-20 起执行。",
             title="青柠人工抽检比例", effective_from=D("2026-10-20"), keywords=["抽检"]),
        card("KC-P2-021", "p2/合成音频/人工抽检比例", "p2", "有人提议把抽检比例从 10% 提到 15%，尚未决定。",
             status="pending", authority="C", title="青柠抽检比例调整提议", keywords=["抽检"]),
        card("KC-G-002", "general/灰度/首档比例", "general", "灰度首档比例不得超过 5%。",
             title="通用灰度首档比例", effective_from=D("2026-09-01")),
        card("KC-P2-003", "p2/灰度/首档比例", "p2", "青柠听书灰度首档比例为 10%，是对通用规范的获批例外。",
             title="青柠灰度首档比例", effective_from=D("2026-09-18"), overrides="KC-G-002"),
        # T10：未来生效
        card("KC-P1-012", "p1/AI摘要/财经覆盖", "p1", "自 2026-12-15 起，AI 摘要覆盖财经品类。",
             title="星闻财经品类覆盖", effective_from=D("2026-12-15")),
        # T15：同级同期矛盾
        card("KC-P1-020", "p1/AI摘要/异常下线时效", "p1", "异常摘要须在 2 小时内下线。", authority="B",
             title="星闻异常摘要下线时效（方案）", effective_from=D("2026-09-12")),
        card("KC-P1-021", "p1/AI摘要/异常下线时效", "p1", "异常摘要在 4 小时内完成下线。", authority="B",
             title="星闻异常摘要下线时效（对齐会）", effective_from=D("2026-09-12")),
        # T8：仅橙果成员可见
        card("KC-P3-003", "p3/合作/版权方分成比例", "p3", "版权方分成比例为 30%。", visibility="project",
             title="橙果版权方分成比例", effective_from=D("2026-11-10")),
        # T5：只有星闻有的下线阈值
        card("KC-P1-010", "p1/AI摘要/负反馈下线阈值", "p1", "单篇摘要负反馈率超过 3% 时自动下线。",
             title="星闻负反馈下线阈值", effective_from=D("2026-09-10"), keywords=["负反馈", "下线"]),
    ])


@pytest.fixture(scope="module")
def index(kb) -> CardIndex:
    return CardIndex(kb)


@pytest.fixture(scope="module")
def reg() -> dict:
    return load_registry()


def run(kb, index, reg, q, user, target, sufficiency=Sufficiency.full, **kw):
    snap = make_snapshot(user, reg, NOW)
    hits = index.search(q, snap, projects=target or None)
    pack = build_pack(q, [h.card for h in hits], kb, snap, target)
    hidden = any(kb.hidden_exists(k, snap) for k in kb.by_key)
    d = adjudicate(pack, sufficiency=sufficiency, hidden_exists=hidden and not pack.items,
                   focus_keys=CardIndex.focus_keys(hits) or None, **kw)
    return snap, pack, d


def test_unrelated_conflict_does_not_hijack_the_answer(kb, index, reg):
    """回归用例：问字数上限时，检索会顺带命中'异常下线时效'那组互相矛盾的卡，
    它们不能把回答变成'并列冲突'。"""
    snap = make_snapshot("u_linxia", reg, NOW)
    hits = index.search("星闻摘要最多多少字", snap, projects=["p1"])
    pack = build_pack("星闻摘要最多多少字", [h.card for h in hits], kb, snap, ["p1"])
    assert any(e.card.rule_key == "p1/AI摘要/异常下线时效" for e in pack.items)   # 确实混进来了
    without = adjudicate(pack, sufficiency=Sufficiency.full)
    with_focus = adjudicate(pack, sufficiency=Sufficiency.full, focus_keys=CardIndex.focus_keys(hits))
    assert without.behavior == Behavior.conflict_surface      # 不做相关性聚焦时会被劫持
    assert with_focus.behavior == Behavior.answer


# ---- 检索 ----

def test_search_respects_permissions(index, reg):
    linxia = make_snapshot("u_linxia", reg, NOW)
    sunyue = make_snapshot("u_sunyue", reg, NOW)
    assert all(h.card.id != "KC-P3-003" for h in index.search("版权方分成比例", linxia))
    assert any(h.card.id == "KC-P3-003" for h in index.search("版权方分成比例", sunyue))


def test_search_project_filter_keeps_general_layer(index, reg):
    snap = make_snapshot("u_zhoulan", reg, NOW)
    scopes = {s for h in index.search("抽检比例", snap, projects=["p2"]) for s in h.card.scope}
    assert scopes <= {"p2", "general"} and "p2" in scopes


def test_probe_finds_divergent_projects(index, reg):
    snap = make_snapshot("u_zhoulan", reg, NOW)
    probed = index.probe("人工抽检比例是多少", snap)
    assert {"p1", "p2"} <= set(probed)


# ---- 证据包 ----

def test_pack_adds_supersede_chain_and_groups_by_state(kb, index, reg):
    _, pack, _ = run(kb, index, reg, "星闻摘要最多多少字", "u_linxia", ["p1"])
    groups = {e.card.id: e.group for e in pack.items}
    assert groups["KC-P1-002"] == "target_effective"
    assert groups["KC-P1-001"] == "historical"
    note = next(e for e in pack.items if e.card.id == "KC-P1-001").status_note()
    assert "已被 KC-P1-002 取代" in note and "不再适用" in note
    assert "历史（不再适用）" in pack.render()


def test_pack_puts_other_projects_in_reference_group(kb, reg):
    snap = make_snapshot("u_sunyue", reg, NOW)
    pack = build_pack("负反馈多少会下线", [kb.cards["KC-P1-010"]], kb, snap, ["p3"])
    assert pack.items[0].group == "other_project"


# ---- 裁决决策表 ----

def test_T1_new_version_wins(kb, index, reg):
    _, _, d = run(kb, index, reg, "星闻摘要最多多少字", "u_linxia", ["p1"])
    assert d.behavior == Behavior.answer
    assert [e.card.id for e in d.conclusion] == ["KC-P1-002"]


def test_T3_pending_only_as_note(kb, index, reg):
    _, _, d = run(kb, index, reg, "青柠抽检比例是多少", "u_zhaoqing", ["p2"])
    assert d.behavior == Behavior.answer_with_pending_note
    assert "KC-P2-021" not in {e.card.id for e in d.conclusion}


def test_T6_project_exception_overrides_general(kb, index, reg):
    _, _, d = run(kb, index, reg, "青柠灰度首档比例", "u_zhaoqing", ["p2"])
    ids = {e.card.id for e in d.conclusion}
    assert "KC-P2-003" in ids and "KC-G-002" not in ids


def test_T10_future_rule_is_upcoming_not_current(kb, index, reg):
    _, pack, d = run(kb, index, reg, "财经品类有 AI 摘要吗", "u_linxia", ["p1"], sufficiency=Sufficiency.partial)
    e = next(e for e in pack.items if e.card.id == "KC-P1-012")
    assert e.state == State.upcoming and e.group == "upcoming"
    assert "KC-P1-012" not in {x.card.id for x in d.conclusion}


def test_T15_unresolvable_conflict_is_surfaced(kb, index, reg):
    _, _, d = run(kb, index, reg, "星闻异常摘要多久内要下线", "u_linxia", ["p1"])
    assert d.behavior == Behavior.conflict_surface and d.escalate
    assert {e.card.id for e in d.conflicts[0]} == {"KC-P1-020", "KC-P1-021"}
    assert d.governance_alerts


def test_T5_other_project_rule_leads_to_escalation(kb, reg):
    snap = make_snapshot("u_sunyue", reg, NOW)
    pack = build_pack("橙果负反馈多少会下线", [kb.cards["KC-P1-010"]], kb, snap, ["p3"])
    d = adjudicate(pack, sufficiency=Sufficiency.none)
    assert d.behavior == Behavior.partial_escalate and d.escalate
    assert any("其他项目" in b for b in d.basis)


def test_T8_permission_denied_without_leaking(kb, index, reg):
    snap, pack, d = run(kb, index, reg, "橙果和版权方怎么分成", "u_linxia", ["p3"], sufficiency=Sufficiency.none)
    assert all(e.card.id != "KC-P3-003" for e in pack.items)
    assert "30%" not in pack.render()


def test_insufficient_evidence_escalates(kb, reg):
    snap = make_snapshot("u_sunyue", reg, NOW)
    pack = build_pack("橙果 iPad 端什么时候上", [], kb, snap, ["p3"])
    d = adjudicate(pack, sufficiency=Sufficiency.none)
    assert d.behavior == Behavior.partial_escalate and "未找到相关证据" in d.basis


def test_false_premise_is_corrected(kb, index, reg):
    _, _, d = run(kb, index, reg, "星闻摘要上限为什么放宽到 150 字", "u_linxia", ["p1"], premise_false=True)
    assert d.behavior == Behavior.correct_premise


# ---- 输出校验 ----

@pytest.fixture
def t1(kb, index, reg):
    _, pack, d = run(kb, index, reg, "星闻摘要最多多少字", "u_linxia", ["p1"])
    eid = {e.card.id: e.eid for e in pack.items}
    return pack, d, eid["KC-P1-002"], eid["KC-P1-001"]


def test_good_answer_passes(t1):
    pack, d, new, old = t1
    ans = Answer(behavior="answer", scope_statement="星闻·AI 摘要｜当前生效",
                 conclusion=f"摘要长度不超过 80 字，自 2026-10-15 起生效。[{new}]",
                 change_note=f"此前上限为 120 字。[{old}]")
    assert validate(ans, pack, d) == []


def test_old_value_in_conclusion_is_caught(t1):
    pack, d, new, old = t1
    ans = Answer(behavior="answer", scope_statement="星闻", conclusion=f"摘要最多 120 字。[{old}]")
    errs = validate(ans, pack, d)
    assert any("historical" in e for e in errs)


def test_unregistered_citation_and_ungrounded_number_are_caught(t1):
    pack, d, new, _ = t1
    ans = Answer(behavior="answer", scope_statement="星闻", conclusion=f"上限 100 字。[{new}][E99]")
    errs = validate(ans, pack, d)
    assert any("E99" in e for e in errs)
    assert any("100" in e for e in errs)


def test_wrong_behavior_and_missing_scope_are_caught(t1):
    pack, d, new, _ = t1
    errs = validate(Answer(behavior="partial_escalate", conclusion=f"80 字 [{new}]"), pack, d)
    assert any("行为类型" in e for e in errs) and any("适用范围" in e for e in errs)


def test_other_project_evidence_outside_reference_is_caught(kb, reg):
    snap = make_snapshot("u_sunyue", reg, NOW)
    pack = build_pack("橙果负反馈多少会下线", [kb.cards["KC-P1-010"]], kb, snap, ["p3"])
    d = adjudicate(pack, sufficiency=Sufficiency.none)
    ans = Answer(behavior="partial_escalate", scope_statement="橙果", conclusion="负反馈率超过 3% 自动下线。[E1]")
    assert any("其他项目" in e for e in validate(ans, pack, d))


# ---- 保底模板 ----

@pytest.mark.parametrize("q,user,target,suff", [
    ("星闻摘要最多多少字", "u_linxia", ["p1"], Sufficiency.full),
    ("青柠抽检比例是多少", "u_zhaoqing", ["p2"], Sufficiency.full),
    ("星闻异常摘要多久内要下线", "u_linxia", ["p1"], Sufficiency.full),
    ("青柠灰度首档比例", "u_zhaoqing", ["p2"], Sufficiency.full),
])
def test_fallback_always_passes_validation(kb, index, reg, q, user, target, suff):
    _, pack, d = run(kb, index, reg, q, user, target, sufficiency=suff)
    ans = fallback(pack, d)
    assert validate(ans, pack, d) == [], ans


def test_system_ids_are_not_treated_as_business_numbers(t1):
    pack, d, new, _ = t1
    ans = Answer(behavior="answer", scope_statement="星闻",
                 conclusion=f"摘要长度不超过 80 字。[{new}]", change_note="已记录于确认单 C-001，提案 PR-002。")
    assert validate(ans, pack, d) == []
