"""输出校验与保底模板。对应方案 5.13。

模型的回答是一个结构化对象。五项校验全部由代码完成；不通过时把具体错误回传给模型修复一次，
仍不通过就改用保底模板——由代码把裁决结果直接渲染成回答，不流畅但一定不会错。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.context.evidence import EvidencePack
from core.models import State
from core.runtime.policy import Behavior, Decision

CITE = re.compile(r"\[(E\d+)\]")
# 数字、百分比、日期中的数字片段；忽略证据编号里的数字
NUM = re.compile(r"(?<![E\w])\d+(?:\.\d+)?%?")
# 系统生成的编号（确认单、提案、卡片），不是业务数字，不参与数字溯源
SYSTEM_IDS = re.compile(r"(?:\bC|\bPR|KC-[A-Z0-9]+)-\d+")

# 各区块允许引用的证据状态
ALLOWED_STATES = {
    "conclusion": {State.effective, State.upcoming},
    "change_note": {State.historical, State.upcoming, State.effective},
    "pending_note": {State.pending},
    "reference_note": {State.effective, State.upcoming, State.pending, State.historical},
}


@dataclass
class Answer:
    behavior: str
    scope_statement: str = ""
    conclusion: str = ""
    change_note: str = ""
    pending_note: str = ""
    reference_note: str = ""      # 其他项目的做法，仅供参考
    gaps: list[str] = field(default_factory=list)
    next_step: str = ""

    def sections(self) -> dict[str, str]:
        return {k: getattr(self, k) for k in ALLOWED_STATES}

    @property
    def text(self) -> str:
        return "\n".join([self.scope_statement, *self.sections().values(), *self.gaps, self.next_step])


def validate(ans: Answer, pack: EvidencePack, decision: Decision) -> list[str]:
    errors: list[str] = []

    # 1. 结构完整
    if ans.behavior != decision.behavior.value:
        errors.append(f"行为类型应为 {decision.behavior.value}，实际为 {ans.behavior}")
    if not ans.scope_statement.strip():
        errors.append("缺少适用范围声明")
    if decision.behavior != Behavior.deny_permission and not (ans.conclusion.strip() or ans.gaps):
        errors.append("既没有结论也没有写明缺口")

    for section, text in ans.sections().items():
        for eid in CITE.findall(text):
            e = pack.get(eid)
            # 2. 引用存在：只能引用登记簿里有的编号
            if e is None:
                errors.append(f"{section} 引用的 {eid} 不在证据包中")
                continue
            # 3. 范围合规：其他项目的证据只能出现在"仅供参考"区块
            if e.group == "other_project" and section != "reference_note":
                errors.append(f"{section} 引用了其他项目的证据 {eid}，只能放在仅供参考区块")
            # 4. 状态一致
            if e.state not in ALLOWED_STATES[section]:
                errors.append(f"{section} 不能引用状态为 {e.state.value} 的证据 {eid}")

    # 结论中的事实性陈述必须带引用
    if ans.conclusion.strip() and decision.behavior != Behavior.deny_permission and not CITE.search(ans.conclusion):
        errors.append("结论没有引用任何证据")

    # 5. 数字溯源：每个区块里的数字必须出现在该区块所引证据的正文或原文引句里
    for section, text in ans.sections().items():
        cited = [pack.get(eid) for eid in CITE.findall(text)]
        # 可溯源的范围 = 证据正文 + 原文引句 + 展示给模型的状态说明与来源信息
        corpus = " ".join(f"{e.card.body} {e.status_note()} {e.card.effective_from or ''} {e.card.effective_to or ''} "
                          + " ".join(f"{s.quote} {s.doc} {s.loc}" for s in e.card.sources)
                          for e in cited if e)
        for n in NUM.findall(SYSTEM_IDS.sub("", CITE.sub("", text))):
            if n not in corpus:
                errors.append(f"{section} 中的数字 {n} 在所引证据中找不到")
    return errors


def fallback(pack: EvidencePack, decision: Decision, owner_name: str = "知识负责人",
             scope_label: str | None = None) -> Answer:
    """保底模板：不调用模型，逐条列出证据原文、状态与来源。"""
    scope = scope_label or ("、".join(pack.target) if pack.target else "未限定项目")

    def line(e) -> str:
        src = e.card.sources[0]
        return f"{e.card.body.strip()} [{e.eid}]（{e.status_note()}；来源 {src.doc} {src.loc}）"

    ans = Answer(behavior=decision.behavior.value, scope_statement=f"适用范围：{scope}")
    if decision.behavior == Behavior.deny_permission:
        ans.gaps = ["该问题涉及你无权查看的内容。"]
        ans.next_step = f"如需了解，请联系{owner_name}。"
        return ans
    if decision.behavior == Behavior.conflict_surface:
        for group in decision.conflicts:
            ans.conclusion += "存在不一致的说法：\n" + "\n".join("- " + line(e) for e in group) + "\n"
        ans.next_step = f"已向{owner_name}发起确认。"
    if decision.conclusion:
        ans.conclusion += "\n".join(line(e) for e in decision.conclusion)
    keys = decision.focus_keys
    rel = lambda g: [e for e in pack.by_group(g) if keys is None or e.card.rule_key in keys]
    hist = rel("historical") + rel("upcoming")
    if hist:
        ans.change_note = "\n".join(line(e) for e in hist)
    if rel("pending"):
        ans.pending_note = "\n".join(line(e) for e in rel("pending"))
    if rel("other_project"):
        ans.reference_note = "以下为其他项目的做法，仅供参考，不能直接套用：\n" + \
            "\n".join(line(e) for e in rel("other_project"))
    if decision.behavior == Behavior.partial_escalate:
        ans.gaps = [b for b in decision.basis if b.startswith(("未找到", "只有", "本项目无", "生效证据只覆盖"))] or ["现有资料不足以完整回答。"]
        ans.next_step = f"已向{owner_name}发起确认，有结论会通知你。"
    return ans
