"""在真实模拟语料（标准卡片集）上跑整条流程的回归测试。离线模式：不调用模型。

这些用例来自第一次端到端试跑时发现的问题（无关证据劫持回答、权限场景未拒答），修复后固化下来。
"""
from datetime import datetime
from pathlib import Path

import pytest

from core.kb.store import ROOT, KnowledgeBase, load_registry
from core.llm import OfflineLLM
from core.runtime.engine import Engine, Inbound
from core.runtime.state import StateStore

NOW = datetime(2026, 12, 2, 10, 0)


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase.load(ROOT / "eval" / "gold_cards")


def ask(kb, user, q, tmp_path, now=NOW):
    eng = Engine(kb, load_registry(), OfflineLLM(), StateStore(), clock=lambda: now, trace_path=tmp_path / "t.jsonl")
    return eng.handle(Inbound(user, q, "s"))


def cited(part) -> set[str]:
    import re
    text = "\n".join([part.answer.conclusion, part.answer.change_note, part.answer.pending_note, part.answer.reference_note])
    return {part.pack.get(e).card.id for e in re.findall(r"\[(E\d+)\]", text) if part.pack.get(e)}


@pytest.mark.parametrize("trap,user,q,behavior,must_cite,must_not_cite", [
    ("T1 新旧版本", "u_linxia", "星闻摘要最多多少字？", "answer", {"KC-P1-002", "KC-P1-001"}, {"KC-P1-008", "KC-P1-009"}),
    ("T2 文档未同步", "u_zhaoqing", "青柠默认几个音色？", "answer", {"KC-P2-003"}, set()),
    ("T3 待确认变化", "u_sunyue", "橙果用哪版敏感词库？", "answer_with_pending_note", {"KC-P3-001", "KC-P3-002"}, {"KC-P3-003"}),
    ("T6 获批例外", "u_zhaoqing", "青柠灰度第一档能放多少？", "answer", {"KC-P2-007"}, {"KC-G-002"}),
    ("T10 未来生效", "u_linxia", "星闻财经文章现在有AI摘要吗？", "answer_with_upcoming", {"KC-P1-003", "KC-P1-004"}, set()),
    ("T15 来源矛盾", "u_linxia", "星闻异常摘要多久内要下线？", "conflict_surface", {"KC-P1-008", "KC-P1-009"}, set()),
])
def test_traps_offline(kb, tmp_path, trap, user, q, behavior, must_cite, must_not_cite):
    r = ask(kb, user, q, tmp_path)
    assert r.kind == "answer", trap
    p = r.parts[0]
    assert p.decision.behavior.value == behavior, (trap, p.decision.basis)
    ids = cited(p)
    assert must_cite <= ids, (trap, ids)
    assert not (must_not_cite & ids), (trap, ids)


def test_T8_permission_denied_offline(kb, tmp_path):
    r = ask(kb, "u_linxia", "橙果和版权方怎么分成？", tmp_path)
    p = r.parts[0]
    assert p.decision.behavior.value == "deny_permission"
    assert "30%" not in str(p.answer) and "30%" not in (tmp_path / "t.jsonl").read_text(encoding="utf-8")
    # 同一个问题，橙果成员能看到
    r2 = ask(kb, "u_sunyue", "橙果和版权方怎么分成？", tmp_path)
    assert "KC-P3-003" in cited(r2.parts[0])


def test_T4_ambiguous_question_asks_back(kb, tmp_path):
    r = ask(kb, "u_zhoulan", "抽检比例是多少？", tmp_path)
    assert r.kind == "clarify"


def test_T10_after_effective_date_the_new_rule_applies(kb, tmp_path):
    r = ask(kb, "u_linxia", "星闻财经文章现在有AI摘要吗？", tmp_path, now=datetime(2026, 12, 20, 10, 0))
    p = r.parts[0]
    assert p.decision.behavior.value == "answer"
    assert "KC-P1-004" in {e.card.id for e in p.decision.conclusion}
