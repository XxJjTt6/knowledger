"""飞书卡片渲染：把引擎的 Reply 变成卡片 JSON 2.0。对应方案 5.20。

纯函数，不联网，所以可以脱离飞书做单元测试。卡片上的每一项内容都来自引擎已经算好的结果：
标题栏颜色 = 把握度（代码计算），依据 = 证据登记簿，裁决过程 = 决策表的依据。渲染层不做任何判断。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

from core.context.evidence import GROUP_TITLE
from core.guards.output import CITE
from core.runtime.engine import Part, Reply

# 把握度 → 标题栏颜色
TEMPLATE = {"确定": "green", "有保留": "yellow", "无法确定": "grey"}
RANK = {"确定": 0, "有保留": 1, "无法确定": 2}
BEHAVIOR_LABEL = {
    "answer": "当前生效",
    "answer_with_pending_note": "有待确认的变化",
    "answer_with_upcoming": "即将变更",
    "partial_escalate": "信息不完整",
    "conflict_surface": "说法不一致",
    "deny_permission": "无权查看",
    "correct_premise": "前提有出入",
}
# 反馈按钮：沿用"已解决 / 有帮助但不够 / 答得不对"的区分，补充"内容过期了"（触发复核）和"找负责人"
FEEDBACK = [("solved", "已解决"), ("partial", "有帮助但不够"), ("wrong", "答得不对"),
            ("stale", "内容过期了"), ("owner", "找负责人")]
FEEDBACK_LABEL = dict(FEEDBACK)
FEEDBACK_ID = "fb_row"


@dataclass
class CardContext:
    """渲染卡片需要的环境信息，由渠道提供。"""
    registry: dict
    kb_version: str = ""
    as_of: str = ""
    identity: str = ""                      # 例如"孙悦（橙果运营）"
    doc_titles: dict[str, str] = field(default_factory=dict)   # 文档编号 → 标题
    clarify_minutes: int = 10


# ---------- 基础积木 ----------

def md(text: str, *, small: bool = False) -> dict:
    el = {"tag": "markdown", "content": text}
    if small:
        el["text_size"] = "notation"
    return el


def grey(text: str) -> dict:
    return md(f"<font color='grey'>{text}</font>", small=True)


def button(label: str, value: dict, kind: str = "default", size: str = "medium") -> dict:
    return {"tag": "button", "type": kind, "size": size, "text": {"tag": "plain_text", "content": label},
            "behaviors": [{"type": "callback", "value": value}]}


def button_row(buttons: list[dict], element_id: str | None = None) -> dict:
    row = {"tag": "column_set", "flex_mode": "flow", "horizontal_spacing": "8px",
           "columns": [{"tag": "column", "width": "auto", "elements": [b]} for b in buttons]}
    if element_id:
        row["element_id"] = element_id
    return row


def shell(title: str, template: str, elements: list[dict], *, summary: str = "", tag: tuple[str, str] | None = None) -> dict:
    header = {"title": {"tag": "plain_text", "content": title}, "template": template}
    if tag:
        header["text_tag_list"] = [{"tag": "text_tag", "text": {"tag": "plain_text", "content": tag[0]}, "color": tag[1]}]
    card = {"schema": "2.0", "config": {"update_multi": True}, "header": header, "body": {"elements": elements}}
    if summary:
        card["config"]["summary"] = {"content": summary[:60]}
    return card


# ---------- 回答卡 ----------

def _label(target: list[str], registry: dict) -> str:
    names = [registry["projects"][p]["name"] for p in target if p in registry.get("projects", {})]
    return "、".join(names) if names else "团队通用"


def _numbering(p: Part) -> dict[str, int]:
    """证据编号（E3）→ 卡片上的序号（1、2、3），按在正文里第一次出现的顺序。"""
    a = p.answer
    text = "\n".join([a.conclusion, a.change_note, a.pending_note, a.reference_note])
    return {eid: i for i, eid in enumerate(dict.fromkeys(e for e in CITE.findall(text) if p.pack.get(e)), start=1)}


def _renumber(text: str, num: dict[str, int]) -> str:
    return CITE.sub(lambda m: f"[{num[m.group(1)]}]" if m.group(1) in num else "", text).strip()


def _source_line(n: int, e, ctx: CardContext) -> str:
    s = e.card.sources[0]
    title = ctx.doc_titles.get(s.doc)
    name = f"{s.doc}《{title}》" if title else s.doc
    if s.url:
        name = f"[{name}]({s.url})"
    loc = f" · {s.loc}" if s.loc else ""
    return f"**[{n}]** {name}{loc} <font color='grey'>｜{e.status_note()}｜{e.card.id}</font>"


def _part_elements(p: Part, ctx: CardContext, heading: bool) -> list[dict]:
    a, num = p.answer, _numbering(p)
    els: list[dict] = []
    if heading:
        els.append(md(f"**{_label(p.target, ctx.registry)}** · {BEHAVIOR_LABEL.get(p.decision.behavior.value, '')}"
                      f" · 把握度：{p.confidence}"))
    if a.conclusion.strip():
        els.append(md(_renumber(a.conclusion, num)))
    for label, text in (("变更说明", a.change_note), ("待确认", a.pending_note), ("仅供参考", a.reference_note)):
        if text.strip():
            els.append(md(f"**{label}**：{_renumber(text, num)}"))
    for g in a.gaps:
        els.append(md(f"**没找到的**：{_renumber(g, num)}"))     # 缺口和下一步里若夹带证据编号，同样换算或去掉
    if a.next_step.strip():
        els.append(md(f"**下一步**：{_renumber(a.next_step, num)}"))
    if num:
        els.append({"tag": "hr"})
        els.append(md("**依据**\n" + "\n".join(_source_line(n, p.pack.get(eid), ctx) for eid, n in num.items())))
    els.append(_trace_panel(p, ctx, num))
    return els


def _trace_panel(p: Part, ctx: CardContext, num: dict[str, int]) -> dict:
    """"查看裁决过程"：识别到的范围、装入了哪些证据、按哪条规则取舍。全部取自运行时已有的结果。"""
    d = p.decision
    lines = [f"**范围**：{_label(p.target, ctx.registry)}",
             f"**裁决**：{BEHAVIOR_LABEL.get(d.behavior.value, d.behavior.value)}（{d.behavior.value}）"]
    lines += [f"- {b}" for b in d.basis]
    if p.pack.items:
        lines.append("**装入的证据**")
        for e in p.pack.items:
            used = f"引用为 [{num[e.eid]}]" if e.eid in num else "未引用"
            lines.append(f"- {e.card.id}《{e.card.title}》｜{GROUP_TITLE[e.group]}｜{used}")
    else:
        lines.append("**装入的证据**：无")
    if d.governance_alerts:
        lines.append("**知识库提醒**：" + "；".join(str(x) for x in d.governance_alerts))
    if p.confirmation:
        lines.append(f"**确认单**：{p.confirmation}")
    if p.used_fallback:
        lines.append("本条由保底模板生成：模型输出未通过校验或未调用模型，改为逐条列出证据原文。")
    return {"tag": "collapsible_panel", "expanded": False,
            "header": {"title": {"tag": "markdown", "content": "**查看裁决过程**"},
                       "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "size": "16px 16px"},
                       "icon_position": "right", "icon_expanded_angle": -180},
            "border": {"color": "grey", "corner_radius": "5px"},
            "elements": [md("\n".join(lines), small=True)]}


def feedback_row(run_id: str) -> dict:
    return button_row([button(label, {"a": "fb", "run": run_id, "k": k}, size="small") for k, label in FEEDBACK],
                      element_id=FEEDBACK_ID)


def answer_card(reply: Reply, ctx: CardContext, *, prefix: str = "") -> dict:
    parts = reply.parts
    multi = len(parts) > 1
    worst = max(parts, key=lambda p: RANK[p.confidence])
    if multi:
        title, tag_text = "跨项目对比 · 各项目分别作答", f"把握度：{worst.confidence}"
    else:
        p = parts[0]
        title = f"{_label(p.target, ctx.registry)} · {BEHAVIOR_LABEL.get(p.decision.behavior.value, '')}"
        tag_text = f"把握度：{p.confidence}"
    els: list[dict] = []
    for note in (prefix, reply.note):
        if note:
            els.append(grey(note))
    for i, p in enumerate(parts):
        if i:
            els.append({"tag": "hr"})
        els.extend(_part_elements(p, ctx, heading=multi))
    els.append({"tag": "hr"})
    els.append(feedback_row(reply.run_id))
    els.append(_footer(ctx, reply.run_id))
    first = parts[0].answer
    summary = _renumber(first.conclusion or "；".join(first.gaps) or first.next_step, {})
    return shell(title, TEMPLATE[worst.confidence], els, summary=summary,
                 tag=(tag_text, {"green": "green", "yellow": "yellow", "grey": "neutral"}[TEMPLATE[worst.confidence]]))


def _footer(ctx: CardContext, run_id: str = "") -> dict:
    bits = []
    if ctx.kb_version:
        bits.append(f"知识版本 {ctx.kb_version}")
    if ctx.as_of:
        bits.append(f"按 {ctx.as_of} 计")
    if ctx.identity:
        bits.append(f"身份：{ctx.identity}")
    if run_id:
        bits.append(f"运行 {run_id}")
    return grey(" · ".join(bits))


def feedback_done(card: dict, label: str, who: str = "") -> dict:
    """点过反馈后：把按钮行换成一句回执，避免重复点击。找不到按钮行就原样返回。"""
    out = copy.deepcopy(card)
    els = out.get("body", {}).get("elements", [])
    for i, el in enumerate(els):
        if el.get("element_id") == FEEDBACK_ID:
            els[i] = grey(f"已收到反馈：{label}" + (f"（{who}）" if who else ""))
            break
    return out


# ---------- 澄清卡、提示卡 ----------

def clarify_card(reply: Reply, ctx: CardContext) -> dict:
    c = reply.clarify
    buttons = [button(o["label"], {"a": "clarify", "run": reply.run_id, "req": c["request_id"], "c": o["value"],
                                   "label": o["label"]},
                      kind="default" if o["value"] == "compare" else "primary")
               for o in c["options"]]
    els = [md(c["question"]), button_row(buttons),
           grey(f"{ctx.clarify_minutes} 分钟内有效 · 只有提问人可以选择 · 也可以直接回复项目名")]
    return shell("需要确认一下", "blue", els, summary=c["question"])


def chosen_card(label: str) -> dict:
    return shell("需要确认一下", "blue", [md(f"已选择：**{label}**"), grey("正在查找依据……")], summary=f"已选择：{label}")


def processing_card(question: str = "") -> dict:
    els = [md("正在查找依据并核对时效……")]
    if question:
        els.append(grey(f"问题：{question[:80]}"))
    return shell("处理中", "grey", els, summary="正在查找依据……")


def notice_card(title: str, text: str, template: str = "grey", ctx: CardContext | None = None) -> dict:
    els = [md(text)]
    if ctx:
        els.append(_footer(ctx))
    return shell(title, template, els, summary=text)


NOTICE_TITLE = {"refuse": ("无法回答", "grey"), "contribute_ack": ("已记为待确认", "wathet"),
                "error": ("处理出错", "red"), "duplicate": ("重复消息", "grey")}


def render(reply: Reply, ctx: CardContext, *, prefix: str = "") -> dict:
    """按回复类型选卡片。"""
    if reply.kind == "answer" and reply.parts:
        return answer_card(reply, ctx, prefix=prefix)
    if reply.kind == "clarify":
        return clarify_card(reply, ctx)
    title, template = NOTICE_TITLE.get(reply.kind, ("提示", "grey"))
    return notice_card(title, reply.message or "（无内容）", template, ctx)
