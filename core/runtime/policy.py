"""证据裁决与行为决策表。对应方案 5.10。

回答的行为类型由这张表决定，不由模型临场发挥。模型只负责一件事：判断证据是否"充分"
（以及问题前提是否与证据矛盾），这个判断作为输入传进来。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from core.context.evidence import Evidence, EvidencePack


class Behavior(str, Enum):
    answer = "answer"
    answer_with_pending_note = "answer_with_pending_note"
    answer_with_upcoming = "answer_with_upcoming"
    partial_escalate = "partial_escalate"
    conflict_surface = "conflict_surface"
    deny_permission = "deny_permission"
    correct_premise = "correct_premise"


class Sufficiency(str, Enum):
    full = "full"
    partial = "partial"
    none = "none"


AUTH_RANK = {"A": 0, "B": 1, "C": 2}


@dataclass
class Decision:
    behavior: Behavior
    basis: list[str] = field(default_factory=list)       # 裁决依据，进运行记录、也给用户看
    conclusion: list[Evidence] = field(default_factory=list)  # 可以作为结论引用的证据
    conflicts: list[list[Evidence]] = field(default_factory=list)
    escalate: bool = False
    governance_alerts: list[str] = field(default_factory=list)
    focus_keys: set[str] | None = None                       # 与问题相关的规则键；None 表示不限


def _resolve_same_key(effective: list[Evidence], d: Decision) -> list[Evidence]:
    """同一规则键在同一范围下出现多张生效卡时的裁决。"""
    groups: dict[tuple, list[Evidence]] = {}
    for e in effective:
        groups.setdefault((e.card.rule_key, tuple(sorted(e.card.scope))), []).append(e)
    kept: list[Evidence] = []
    for (key, _), es in groups.items():
        if len(es) == 1:
            kept.extend(es)
            continue
        d.governance_alerts.append(f"规则键 {key} 同时有 {len(es)} 张生效卡（漏做取代或存在矛盾）")
        es = sorted(es, key=lambda e: (AUTH_RANK[e.card.authority.value],
                                       -(e.card.effective_from.toordinal() if e.card.effective_from else 0)))
        best, rest = es[0], es[1:]
        tied = [e for e in rest if e.card.authority == best.card.authority
                and e.card.effective_from == best.card.effective_from]
        if tied:
            d.conflicts.append([best, *tied])
            d.basis.append(f"{key}：来源等级与生效日期相同，无法裁决，并列呈现")
        else:
            kept.append(best)
            d.basis.append(f"{key}：多张生效卡，按'证据等级优先、其次生效日期较新'取 {best.card.id}")
    return kept


def adjudicate(pack: EvidencePack, *, sufficiency: Sufficiency, premise_false: bool = False,
               hidden_exists: bool = False, focus_keys: set[str] | None = None) -> Decision:
    """focus_keys：与问题相关的规则键。给出时，只有这些键的证据参与裁决，其余只作背景。"""
    d = Decision(Behavior.partial_escalate, focus_keys=focus_keys)

    def relevant(group: str) -> list[Evidence]:
        items = pack.by_group(group)
        return items if focus_keys is None else [e for e in items if e.card.rule_key in focus_keys]

    target_eff = relevant("target_effective")
    general_eff = relevant("general_effective")

    # 项目卡声明了对某条通用卡的例外 → 该通用卡不进结论
    overridden = {e.card.overrides for e in target_eff if e.card.overrides}
    general_kept = []
    for e in general_eff:
        if e.card.id in overridden:
            d.basis.append(f"{e.card.id} 被项目规则的获批例外覆盖")
        else:
            general_kept.append(e)

    effective = _resolve_same_key(target_eff, d) + general_kept
    if target_eff:
        d.basis.append("范围：目标项目规则优先于团队通用规则")
    elif general_kept:
        d.basis.append("目标项目未另行规定，沿用团队通用规则")

    d.conclusion = effective
    has_pending = bool(relevant("pending"))
    has_upcoming = bool(relevant("upcoming"))

    if premise_false and effective:
        d.behavior = Behavior.correct_premise
        d.basis.append("问题前提与现行证据矛盾，先纠正前提")
        return d
    if d.conflicts:
        d.behavior, d.escalate = Behavior.conflict_surface, True
        return d
    any_relevant = any(relevant(g) for g in ("target_effective", "general_effective", "upcoming", "pending", "historical", "other_project"))
    if hidden_exists and not any_relevant:
        d.behavior = Behavior.deny_permission
        d.basis.append("存在相关知识，但提问人无权查看")
        return d
    if effective and sufficiency == Sufficiency.full:
        if has_upcoming:
            d.behavior = Behavior.answer_with_upcoming
            d.basis.append("另有已批准但尚未生效的变更")
        elif has_pending:
            d.behavior = Behavior.answer_with_pending_note
            d.basis.append("另有待确认的变化，只作附注")
        else:
            d.behavior = Behavior.answer
        return d
    # 以下都是"先给能确定的，再升级"
    d.behavior, d.escalate = Behavior.partial_escalate, True
    if effective:
        d.basis.append("生效证据只覆盖部分要点")
    elif has_upcoming:
        d.basis.append("只有尚未生效的规则")
    elif has_pending:
        d.basis.append("只有待确认的说法，尚无定论")
    elif relevant("other_project"):
        d.basis.append("本项目无相关规定，其他项目的做法仅供参考")
    elif relevant("historical"):
        d.basis.append("只找到已不适用的历史规则")
    else:
        d.basis.append("未找到相关证据")
    if hidden_exists:
        d.basis.append("另有提问人无权查看的相关知识")
    return d
