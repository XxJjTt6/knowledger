"""证据包与证据登记簿。对应方案 5.9。

- 登记簿：每条展示给模型的证据分配稳定编号 E1、E2……；模型只能引用登记过的编号（借鉴 RAGFlow 1.0）。
- 证据包：按"目标项目生效 / 通用生效 / 即将生效 / 待确认 / 历史 / 其他项目"分组。
- 每条证据前写一句明白话的状态说明。研究显示，明确告诉模型"旧证据何时起不再适用"
  比按新旧排序有效得多。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from core.kb.store import KnowledgeBase
from core.models import GENERAL, Card, ScopeSnapshot, State

GROUP_ORDER = ["target_effective", "general_effective", "upcoming", "pending", "historical", "other_project"]
GROUP_TITLE = {
    "target_effective": "目标项目·当前生效",
    "general_effective": "团队通用·当前生效",
    "upcoming": "已批准·尚未生效",
    "pending": "待确认（不得当作现行规则）",
    "historical": "历史（不再适用）",
    "other_project": "其他项目（仅供参考，不能直接套用）",
}


@dataclass(frozen=True)
class Evidence:
    eid: str
    card: Card
    state: State
    group: str

    def status_note(self, kb: KnowledgeBase | None = None) -> str:
        c, parts = self.card, []
        label = {State.effective: "生效", State.upcoming: "尚未生效", State.pending: "待确认",
                 State.historical: "历史", State.draft: "草稿", State.deprecated: "已废止"}[self.state]
        parts.append(label)
        if self.state == State.upcoming and c.effective_from:
            parts.append(f"自 {c.effective_from} 起生效")
        elif self.state == State.effective and c.effective_from:
            parts.append(f"自 {c.effective_from}")
        if self.state == State.historical:
            if c.superseded_by:
                when = c.effective_to.isoformat() if c.effective_to else "此前"
                parts.append(f"已被 {c.superseded_by} 取代，{when} 之后不再适用")
            elif c.effective_to:
                parts.append(f"{c.effective_to} 之后不再适用")
        if c.overrides:
            parts.append(f"对通用规则 {c.overrides} 的获批例外")
        parts.append(f"等级 {c.authority.value}")
        if c.last_verified:
            parts.append(f"最后核验 {c.last_verified}")
        return "｜".join(parts)


@dataclass
class EvidencePack:
    question: str
    target: list[str]                       # 目标项目；空表示未限定
    as_of: str
    items: list[Evidence] = field(default_factory=list)

    def by_group(self, group: str) -> list[Evidence]:
        return [e for e in self.items if e.group == group]

    def get(self, eid: str) -> Evidence | None:
        return next((e for e in self.items if e.eid == eid), None)

    @property
    def ids(self) -> set[str]:
        return {e.eid for e in self.items}

    def render(self) -> str:
        lines = [f'<evidence question="{self.question}" scope="{",".join(self.target) or "未限定"}" as_of="{self.as_of}">']
        for g in GROUP_ORDER:
            items = self.by_group(g)
            if not items:
                continue
            lines.append(f'  <group name="{GROUP_TITLE[g]}">')
            for e in items:
                src = e.card.sources[0]
                lines.append(f"    [{e.eid}｜{e.card.id}｜{e.status_note()}]")
                lines.append(f"    {e.card.body.strip()}")
                if src.quote:
                    lines.append(f"    原文（{src.doc} {src.loc}）：{src.quote}")
            lines.append("  </group>")
        lines.append("</evidence>")
        return "\n".join(lines)


def _group_of(card: Card, state: State, target: list[str]) -> str:
    in_target = not target or bool(set(card.scope) & set(target))
    is_general = GENERAL in card.scope
    if not in_target and not is_general:
        return "other_project"
    if state == State.effective:
        return "general_effective" if is_general and not (set(card.scope) & set(target)) else "target_effective"
    if state == State.upcoming:
        return "upcoming"
    if state == State.pending:
        return "pending"
    return "historical"


def build_pack(question: str, cards: list[Card], kb: KnowledgeBase, snap: ScopeSnapshot,
               target: list[str], *, max_cards: int = 8, with_chain: bool = True) -> EvidencePack:
    """去重 → 补取代链 → 分组 → 编号 → 裁剪到预算内。只收快照允许的卡。"""
    seen: dict[str, Card] = {}
    for c in cards:
        if snap.allows(c):
            seen.setdefault(c.id, c)
            if with_chain:
                for linked in kb.chain(c, snap)[-2:]:      # 只补最近的环
                    seen.setdefault(linked.id, linked)
    # 未限定项目时，"目标"就是全部，不会出现 other_project 分组
    staged = []
    for c in seen.values():
        st = c.state_at(snap.as_of)
        if st in (State.draft, State.deprecated):
            continue
        staged.append((GROUP_ORDER.index(_group_of(c, st, target)), c, st))
    staged.sort(key=lambda t: (t[0], t[1].id))
    pack = EvidencePack(question, list(target), snap.as_of.isoformat())
    for i, (gi, c, st) in enumerate(staged[:max_cards], start=1):
        pack.items.append(Evidence(f"E{i}", c, st, GROUP_ORDER[gi]))
    return pack
