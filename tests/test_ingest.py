"""接入流水线测试：模型用脚本替身，验证把关、比对、提案与合入。"""
import shutil
from datetime import date
from pathlib import Path

import pytest

from core.kb.store import ROOT, KnowledgeBase, RawDoc, load_registry, make_snapshot
from core.llm import ScriptedLLM
from core.models import State
from ingest import pipeline

D = date.fromisoformat
TODAY = D("2026-12-02")
GOLD = ROOT / "eval" / "gold_cards"
KEY = "p3/推荐理由/敏感词库版本"
TEXT = "## 决议\n\n橙果短剧 AI 搜的推荐理由过滤，自 2026-11-30 起由敏感词库 v2 切换为 v3，v2 同日停用。\n"


def doc(authority="A", text=TEXT, project="p3", doc_id="P3-08"):
    return RawDoc(doc_id, Path("x.md"), {"doc_id": doc_id, "title": "敏感词库安全评审纪要", "project": project,
                                         "date": D("2026-11-28"), "authority": authority, "visibility": "team"}, text)


def cand(**kw):
    base = {"title": "橙果敏感词库切换为 v3", "statement": "橙果推荐理由过滤自 2026-11-30 起使用敏感词库 v3，v2 同日停用。",
            "rule_key": KEY, "scope": "p3", "type": "rule", "status_suggestion": "active",
            "effective_from": "2026-11-30", "loc": "决议", "keywords": ["敏感词库"], "questions": ["橙果用哪版敏感词库"],
            "quote": "自 2026-11-30 起由敏感词库 v2 切换为 v3，v2 同日停用。"}
    base.update(kw)
    return base


@pytest.fixture
def cards_dir(tmp_path):
    """把标准卡片集拷到临时目录里做实验。"""
    dst = tmp_path / "cards"
    shutil.copytree(GOLD, dst)
    return dst


def llm(cards, relation="different"):
    return ScriptedLLM({"extract": {"cards": cards}, "compare": {"relation": relation, "reason": "x"}})


def test_new_decision_supersedes_old_card_and_closes_pending(cards_dir):
    kb = KnowledgeBase.load(cards_dir)
    out = pipeline.propose(doc(), kb, llm([cand()]), load_registry(), TODAY)
    (p,) = out["proposals"]
    assert p["kind"] == "supersede" and p["card"]["id"] == "KC-P3-010" and p["card"]["supersedes"] == "KC-P3-001"
    assert {u["id"]: u["set"]["status"] for u in p["updates"]} == {"KC-P3-001": "superseded", "KC-P3-002": "deprecated"}
    diff = pipeline.render_diff(p, kb)
    assert "+ KC-P3-010" in diff and "~ KC-P3-001  status: active → superseded" in diff
    assert KnowledgeBase.load(cards_dir).cards.keys() == kb.cards.keys()          # 生成提案不改知识库

    pipeline.apply(p, cards_dir, TODAY)
    kb2 = KnowledgeBase.load(cards_dir)
    snap = make_snapshot("u_sunyue", load_registry(), TODAY)
    states = {c.id: s for c, s in kb2.timeline(KEY, snap)}
    assert states["KC-P3-010"] == State.effective and states["KC-P3-001"] == State.historical
    assert states["KC-P3-002"] == State.deprecated                                # 待确认事项已落实，关闭
    assert kb2.cards["KC-P3-001"].effective_to == D("2026-11-29")
    # 问"11 月 20 日用哪版"仍然能答对：旧卡在那天是生效的
    then = make_snapshot("u_sunyue", load_registry(), D("2026-11-20"))
    assert {c.id: s for c, s in kb2.timeline(KEY, then)}["KC-P3-001"] == State.effective


def test_fabricated_quote_is_dropped():
    kb = KnowledgeBase.load(GOLD)
    out = pipeline.propose(doc(), kb, llm([cand(quote="敏感词库将在下周全面升级到 v3。")]), load_registry(), TODAY)
    assert not out["proposals"] and "原文引句在材料里找不到" in out["dropped"][0]


def test_chat_source_is_forced_to_pending():
    kb = KnowledgeBase.load(GOLD)
    out = pipeline.propose(doc(authority="C"), kb, llm([cand()]), load_registry(), TODAY)
    (p,) = out["proposals"]
    assert p["kind"] == "pending" and p["card"]["status"] == "pending" and not p["updates"]   # 不动现行规则
    assert any("强制为待确认" in f for f in p["flags"])


def test_same_conclusion_is_not_ingested_twice():
    kb = KnowledgeBase.load(GOLD)
    out = pipeline.propose(doc(), kb, llm([cand()], relation="same"), load_registry(), TODAY)
    assert not out["proposals"] and "结论相同" in out["skipped"][0]


def test_lower_authority_cannot_supersede_and_becomes_conflict():
    kb = KnowledgeBase.load(GOLD)
    key = "p2/合成音频/人工抽检比例"                                               # 现行卡是 A 级评审决议
    c = cand(rule_key=key, scope="p2", title="青柠抽检比例调整", statement="青柠抽检比例改为 15%。",
             quote="抽检比例改为 15%。", effective_from="2026-12-01")
    d = doc(authority="B", text="## 结论\n抽检比例改为 15%。\n", project="p2", doc_id="P2-99")
    (p,) = pipeline.propose(d, kb, llm([c]), load_registry(), TODAY)["proposals"]
    assert p["kind"] == "conflict" and p["card"]["status"] == "pending" and not p["updates"]
    assert any("冲突" in f for f in p["flags"])


def test_cross_project_card_is_rejected():
    kb = KnowledgeBase.load(GOLD)
    c = cand(rule_key="p1/AI摘要/敏感词库版本", scope="p1")                         # 橙果的材料不能产生星闻的卡
    out = pipeline.propose(doc(), kb, llm([c]), load_registry(), TODAY)
    assert not out["proposals"] and "禁止隐式迁移" in out["dropped"][0]


def test_apply_rolls_back_when_lint_fails(cards_dir):
    kb = KnowledgeBase.load(cards_dir)
    (p,) = pipeline.propose(doc(), kb, llm([cand()]), load_registry(), TODAY)["proposals"]
    p["updates"][0]["set"]["superseded_by"] = "KC-P3-999"                         # 人为制造一个悬空引用
    before = {f: f.read_text(encoding="utf-8") for f in cards_dir.rglob("*.md")}
    with pytest.raises(ValueError):
        pipeline.apply(p, cards_dir, TODAY)
    assert {f: f.read_text(encoding="utf-8") for f in cards_dir.rglob("*.md")} == before
