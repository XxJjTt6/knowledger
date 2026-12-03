"""地基测试：卡片模型、范围快照、知识库读取、体检、语料完整性。全部是确定性测试，不调用模型。"""
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.kb.lint import lint
from core.kb.store import KB_DIR, KnowledgeBase, load_card, load_raw_docs, load_registry, make_snapshot
from core.models import Card, State

D = date.fromisoformat
NOW = D("2026-12-02")
FIXTURES = Path(__file__).parent / "fixtures" / "cards"


def card(id, rule_key, scope, status="active", **kw) -> Card:
    base = dict(id=id, title=id, rule_key=rule_key, scope=scope, type="rule", status=status,
                recorded_at=D("2026-09-01"), authority="A", owner="u_x",
                sources=[{"doc": "P1-01"}], last_verified=D("2026-11-25"))
    base.update(kw)
    return Card(**base)


@pytest.fixture
def cards() -> list[Card]:
    return [
        card("KC-P1-001", "p1/AI摘要/字数上限", "p1", status="superseded",
             effective_from=D("2026-09-10"), effective_to=D("2026-10-14"), superseded_by="KC-P1-002"),
        card("KC-P1-002", "p1/AI摘要/字数上限", "p1",
             effective_from=D("2026-10-15"), supersedes="KC-P1-001"),
        card("KC-P1-003", "p1/AI摘要/覆盖品类", "p1",
             effective_from=D("2026-09-10"), effective_to=D("2026-12-14"), superseded_by="KC-P1-004"),
        card("KC-P1-004", "p1/AI摘要/覆盖品类", "p1",
             effective_from=D("2026-12-15"), supersedes="KC-P1-003"),
        card("KC-P2-021", "p2/合成音频/人工抽检比例", "p2", status="pending", authority="C"),
        card("KC-P3-003", "p3/合作/版权方分成比例", "p3", visibility="project",
             effective_from=D("2026-11-10")),
        card("KC-G-003", "general/AI生成内容/人工抽检比例", "general", effective_from=D("2026-09-01")),
    ]


@pytest.fixture
def kb(cards) -> KnowledgeBase:
    return KnowledgeBase(cards)


@pytest.fixture(scope="module")
def registry() -> dict:
    return load_registry()


# ---- 卡片在某个时间点的状态 ----

def test_superseded_rule_is_historical_now_but_effective_back_then(kb):
    old, new = kb.cards["KC-P1-001"], kb.cards["KC-P1-002"]
    assert old.state_at(NOW) == State.historical
    assert new.state_at(NOW) == State.effective
    # 问"10 月 1 日的规则"时，旧卡才是当时生效的
    assert old.state_at(D("2026-10-01")) == State.effective
    assert new.state_at(D("2026-10-01")) == State.upcoming


def test_future_effective_rule_is_upcoming_until_its_date(kb):
    current, future = kb.cards["KC-P1-003"], kb.cards["KC-P1-004"]
    assert current.state_at(NOW) == State.effective
    assert future.state_at(NOW) == State.upcoming
    assert current.state_at(D("2026-12-20")) == State.historical
    assert future.state_at(D("2026-12-20")) == State.effective


def test_pending_is_never_effective(kb):
    assert kb.cards["KC-P2-021"].state_at(NOW) == State.pending


# ---- 模型层的硬约束 ----

def test_chat_sourced_content_cannot_be_active():
    with pytest.raises(ValidationError):
        card("X", "p2/a/b", "p2", status="active", authority="C")


def test_card_without_scope_is_rejected():
    with pytest.raises(ValidationError):
        card("X", "p2/a/b", [])


def test_rule_key_must_have_three_parts():
    with pytest.raises(ValidationError):
        card("X", "p2/只有两段", "p2")


def test_scope_prefix_is_normalized():
    assert card("X", "p2/a/b", "project:p2").scope == ["p2"]


# ---- 范围快照与权限 ----

def test_non_member_cannot_see_project_restricted_card(kb, registry):
    linxia = make_snapshot("u_linxia", registry, NOW)   # 星闻成员
    sunyue = make_snapshot("u_sunyue", registry, NOW)   # 橙果成员
    assert kb.get("KC-P3-003", linxia) is None
    assert kb.get("KC-P3-003", sunyue) is not None
    # 只告知"存在但无权限"，不返回内容
    assert kb.hidden_exists("p3/合作/版权方分成比例", linxia) is True
    assert kb.lookup("p3/合作/版权方分成比例", linxia) == []


def test_team_visible_project_cards_are_readable_across_projects(kb, registry):
    sunyue = make_snapshot("u_sunyue", registry, NOW)
    assert kb.get("KC-P1-002", sunyue) is not None


def test_unknown_user_only_gets_general_layer(kb, registry):
    snap = make_snapshot("u_nobody", registry, NOW)
    assert {c.id for c in kb.visible(snap)} == {"KC-G-003"}


def test_restrict_to_narrows_scope_but_keeps_general(kb, registry):
    snap = make_snapshot("u_zhoulan", registry, NOW, restrict_to=["p1"])
    scopes = {s for c in kb.visible(snap) for s in c.scope}
    assert scopes == {"general", "p1"}


def test_snapshot_is_frozen(registry):
    snap = make_snapshot("u_linxia", registry, NOW)
    with pytest.raises(ValidationError):
        snap.projects = ("general", "p1", "p2", "p3", "secret")


# ---- 读取接口 ----

def test_lookup_returns_versions_in_time_order(kb, registry):
    snap = make_snapshot("u_linxia", registry, NOW)
    assert [c.id for c in kb.lookup("p1/AI摘要/字数上限", snap)] == ["KC-P1-001", "KC-P1-002"]
    states = [s for _, s in kb.timeline("p1/AI摘要/字数上限", snap)]
    assert states == [State.historical, State.effective]


def test_chain_gives_what_it_replaced(kb, registry):
    snap = make_snapshot("u_linxia", registry, NOW)
    assert [c.id for c in kb.chain(kb.cards["KC-P1-002"], snap)] == ["KC-P1-001"]
    assert [c.id for c in kb.chain(kb.cards["KC-P1-003"], snap)] == ["KC-P1-004"]


# ---- 体检 ----

def test_lint_passes_on_consistent_kb(kb):
    assert [i for i in lint(kb, NOW, {"P1-01"}) if i.level == "error"] == []


def test_lint_flags_two_effective_cards_with_same_key(cards):
    cards.append(card("KC-P1-099", "p1/AI摘要/字数上限", "p1", effective_from=D("2026-11-01")))
    codes = {i.code for i in lint(KnowledgeBase(cards), NOW)}
    assert "multi_effective_same_key" in codes


def test_lint_flags_broken_supersede_links(cards):
    cards.append(card("KC-P2-050", "p2/a/b", "p2", supersedes="KC-NOT-EXIST"))
    cards.append(card("KC-P2-051", "p2/c/d", "p2", status="superseded"))
    codes = {i.code for i in lint(KnowledgeBase(cards), NOW)}
    assert {"dangling_ref", "superseded_without_successor"} <= codes


def test_lint_flags_missing_source_and_overdue_review(cards):
    cards.append(card("KC-P2-060", "p2/e/f", "p2", effective_from=D("2026-09-01"),
                      sources=[{"doc": "NOPE"}], last_verified=D("2026-09-01")))
    issues = lint(KnowledgeBase(cards), NOW, {"P1-01"})
    codes = {(i.code, i.card_id) for i in issues}
    assert ("source_missing", "KC-P2-060") in codes
    assert ("overdue_review", "KC-P2-060") in codes


# ---- 卡片文件格式 ----

def test_card_markdown_file_loads():
    c = load_card(FIXTURES / "KC-P2-014.md")
    assert c.id == "KC-P2-014" and c.scope == ["p2"]
    assert c.effective_from == D("2026-10-20")
    assert c.sources[0].doc == "P2-06"
    assert "10%" in c.body
    assert c.state_at(NOW) == State.effective


# ---- 语料完整性 ----

def test_raw_corpus_is_complete_and_well_formed():
    docs = load_raw_docs()
    # 首批 32 篇。kb/incoming/ 里的材料在闭环演示时才登记进原文层，登记后会多出来，不计入首批
    incoming = {p.name for p in (KB_DIR / "incoming").glob("*.md")}
    assert len([d for d in docs.values() if d.path.name not in incoming]) == 32
    required = {"doc_id", "title", "project", "doc_type", "date", "author", "authority", "visibility", "simulated"}
    for d in docs.values():
        assert required <= set(d.meta), f"{d.doc_id} 缺少元数据"
        assert d.meta["authority"] in {"A", "B", "C"}
        assert d.meta["simulated"] is True
        assert d.path.parent.name == d.meta["project"], f"{d.doc_id} 放错目录"
        if d.meta["doc_type"] == "群聊摘录":
            assert d.meta["authority"] == "C"
    assert docs["P3-03"].meta["visibility"] == "project"
