"""知识库体检：只做确定性检查，不调用模型。

用法：
    python -m core.kb.lint --as-of 2026-12-02
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import date

from core.kb.store import KnowledgeBase, load_raw_docs
from core.models import GENERAL, Card, State


@dataclass(frozen=True)
class Issue:
    level: str      # error | warn
    code: str
    card_id: str
    message: str

    def __str__(self) -> str:
        return f"[{self.level}] {self.code} {self.card_id}: {self.message}"


def lint(kb: KnowledgeBase, as_of: date, raw_doc_ids: set[str] | None = None) -> list[Issue]:
    issues: list[Issue] = []
    cards = kb.cards

    def add(level: str, code: str, card: Card, msg: str) -> None:
        issues.append(Issue(level, code, card.id, msg))

    for c in cards.values():
        # 引用的卡片必须存在
        for field in ("supersedes", "superseded_by", "overrides"):
            ref = getattr(c, field)
            if ref and ref not in cards:
                add("error", "dangling_ref", c, f"{field} 指向不存在的卡片 {ref}")

        # 取代关系必须双向一致，且两张卡说的是同一件事
        if c.supersedes and c.supersedes in cards:
            old = cards[c.supersedes]
            if old.superseded_by != c.id:
                add("error", "supersede_mismatch", c, f"声明取代 {old.id}，但 {old.id} 的 superseded_by 不是它")
            if old.rule_key != c.rule_key:
                add("error", "supersede_key_mismatch", c, f"与被取代的 {old.id} 规则键不同")
        if c.status.value == "superseded" and not c.superseded_by:
            add("error", "superseded_without_successor", c, "状态为已被取代，但没有写明被谁取代")

        # 例外只能针对通用卡
        if c.overrides and c.overrides in cards and GENERAL not in cards[c.overrides].scope:
            add("error", "override_non_general", c, f"overrides 的 {c.overrides} 不是通用卡片")

        # 来源文档必须在原文层
        if raw_doc_ids is not None:
            for s in c.sources:
                if s.doc not in raw_doc_ids:
                    add("error", "source_missing", c, f"来源文档 {s.doc} 不在原文层")

        # 超期未核验
        if c.state_at(as_of) == State.effective and c.overdue_at(as_of):
            add("warn", "overdue_review", c, f"已超过 {c.review_cycle_days} 天复核周期未核验")

        # 生效的规则应当写明生效日期
        if c.state_at(as_of) == State.effective and c.type.value in ("rule", "decision") and not c.effective_from:
            add("warn", "no_effective_date", c, "生效的规则没有写生效日期")

    # 同一个键在同一范围内，同一时点只应有一张生效卡
    for key, group in kb.by_key.items():
        effective = [c for c in group if c.state_at(as_of) == State.effective]
        by_scope: dict[tuple[str, ...], list[Card]] = {}
        for c in effective:
            by_scope.setdefault(tuple(sorted(c.scope)), []).append(c)
        for scope, cs in by_scope.items():
            if len(cs) > 1:
                ids = "、".join(c.id for c in cs)
                issues.append(Issue("error", "multi_effective_same_key", cs[0].id,
                                    f"规则键 {key} 在范围 {list(scope)} 下同时有多张生效卡：{ids}（漏做取代，或存在未裁决的矛盾）"))

    return issues


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="知识库体检")
    ap.add_argument("--as-of", default=date.today().isoformat())
    args = ap.parse_args(argv)
    as_of = date.fromisoformat(args.as_of)
    if hasattr(sys.stdout, "reconfigure"):   # Windows 下输出重定向时默认不是 UTF-8
        sys.stdout.reconfigure(encoding="utf-8")

    kb = KnowledgeBase.load()
    raw_ids = set(load_raw_docs())
    issues = lint(kb, as_of, raw_ids)
    for i in issues:
        print(i)
    errors = sum(1 for i in issues if i.level == "error")
    print(f"卡片 {len(kb.cards)} 张，原文 {len(raw_ids)} 篇，错误 {errors} 个，提醒 {len(issues) - errors} 个（as_of={as_of}）")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
