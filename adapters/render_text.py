"""把 Reply 渲染成纯文本（命令行渠道用；飞书渠道会渲染成卡片）。"""
from __future__ import annotations

from core.guards.output import CITE
from core.runtime.engine import Part, Reply

COLOR = {"确定": "绿", "有保留": "黄", "无法确定": "灰"}


def _sources(p: Part, text: str) -> list[str]:
    out = []
    for eid in dict.fromkeys(CITE.findall(text)):
        e = p.pack.get(eid)
        if e:
            s = e.card.sources[0]
            out.append(f"  [{eid}] {s.doc} {s.loc}｜{e.card.id}｜{e.status_note()}")
    return out


def render(reply: Reply, show_basis: bool = True) -> str:
    if reply.kind == "clarify":
        opts = "  ".join(f"[{o['label']}]" for o in reply.clarify["options"])
        return f"❓ {reply.clarify['question']}\n   {opts}\n   （直接回复选项文字即可）"
    if reply.kind != "answer":
        return reply.message
    blocks = [f"（{reply.note}）"] if reply.note else []
    for p in reply.parts:
        a = p.answer
        lines = [f"━━ {a.scope_statement or '、'.join(p.target)} ｜把握度：{p.confidence}（{COLOR[p.confidence]}）"]
        if a.conclusion:
            lines.append(a.conclusion)
        for label, text in (("变更说明", a.change_note), ("待确认", a.pending_note), ("仅供参考", a.reference_note)):
            if text:
                lines.append(f"{label}：{text}")
        for g in a.gaps:
            lines.append(f"缺口：{g}")
        if a.next_step:
            lines.append(f"下一步：{a.next_step}")
        src = _sources(p, "\n".join([a.conclusion, a.change_note, a.pending_note, a.reference_note]))
        if src:
            lines.append("依据：")
            lines.extend(src)
        if show_basis:
            lines.append(f"裁决：{p.decision.behavior.value}｜" + "；".join(p.decision.basis))
            if p.confirmation:
                lines.append(f"确认单：{p.confirmation}")
            if p.used_fallback:
                lines.append("（本条为保底模板生成）")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
