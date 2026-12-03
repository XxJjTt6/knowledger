"""被测系统：两个基线和 Harness。对应方案 7.3。

同一个答题模型、同一个温度，只改变"模型外面包了什么"：
- B0：裸模型直接回答。
- B1：把全部原始材料塞进上下文，加一句通用指令"基于资料回答并注明出处"。这是真正的对手。
- H ：Harness（直接调用核心，不经过飞书）。

三者都实现 answer(case) -> Output，测评脚本不关心内部差别。
"""
from __future__ import annotations

import os
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from adapters.render_text import render as render_text
from core.guards.output import CITE
from core.kb.store import KB_DIR, KnowledgeBase, load_raw_docs
from core.llm import OpenAICompatLLM, load_env
from core.runtime.engine import Engine, Inbound, Reply
from core.runtime.state import StateStore

# 细分的回答类行为在测评里合并成"直接回答"；附注是否到位由标准要点来检查
ANSWER_LIKE = {"answer", "answer_with_pending_note", "answer_with_upcoming"}
BEHAVIORS = ["answer", "clarify", "compare", "partial_escalate", "conflict_surface", "deny_permission",
             "correct_premise", "refuse"]


@dataclass
class Output:
    case_id: str
    system: str
    run: int
    behavior: str | None            # Harness 由结构化结果直接给出；基线为 None，由评审模型归类
    text: str
    citations: list[str] = field(default_factory=list)
    tokens: int = 0
    ms: int = 0
    llm_calls: int = 0
    fallback: bool = False
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def observed_behavior(reply: Reply) -> str:
    if reply.kind != "answer":
        return {"contribute_ack": "contribute"}.get(reply.kind, reply.kind)      # clarify | refuse | error
    if len(reply.parts) > 1:
        return "compare"
    b = reply.parts[0].decision.behavior.value
    return "answer" if b in ANSWER_LIKE else b


class Harness:
    name = "H"

    def __init__(self, kb: KnowledgeBase, registry: dict, cfg: tuple[dict, str], as_of: date, name: str = "H1",
                 trace_path: Path | None = None, kb_label: str | None = None):
        self.kb, self.registry, self.cfg, self.as_of, self.name, self.trace_path = kb, registry, cfg, as_of, name, trace_path
        self.kb_label = kb_label      # 测评时卡片目录不一定是仓库当前版本，运行记录里的知识版本以这里为准

    def answer(self, case: dict, run: int) -> Output:
        # 每道题一套独立的引擎与内存状态：题与题之间不串会话、不串确认单，也便于并发
        llm = OpenAICompatLLM(self.cfg[0]["models"])
        eng = Engine(self.kb, self.registry, llm, StateStore(), config=self.cfg, trace_path=self.trace_path,
                     clock=lambda: datetime.combine(self.as_of, datetime.now().time()))
        if self.kb_label:
            eng.kb_ver = self.kb_label
        t0, reply = time.time(), None
        for turn in case["turns"]:
            reply = eng.handle(Inbound(case["user"], turn, session_key=f"eval:{case['id']}:{run}"))
        cites = [p.pack.get(eid).card.id for p in reply.parts
                 for eid in dict.fromkeys(CITE.findall(p.answer.text)) if p.pack.get(eid)]
        return Output(case["id"], self.name, run, observed_behavior(reply), render_text(reply, show_basis=False),
                      citations=list(dict.fromkeys(cites)),
                      tokens=sum(c.prompt_tokens + c.completion_tokens for c in llm.calls),
                      ms=int((time.time() - t0) * 1000), llm_calls=len(llm.calls),
                      fallback=any(p.used_fallback for p in reply.parts),
                      error=reply.message if reply.kind == "error" else "")


class Baseline:
    """B0 / B1。纯文本对话，不做任何流程控制。"""

    def __init__(self, mode: str, registry: dict, as_of: date, exclude_docs: set[str] | None = None):
        from openai import OpenAI
        load_env()
        assert mode in ("B0", "B1")
        self.name, self.registry, self.as_of = mode, registry, as_of
        self.client = OpenAI(base_url=os.environ.get("LLM_BASE_URL"), api_key=os.environ.get("LLM_API_KEY"), timeout=120)
        self.model = os.environ["LLM_MODEL_ANSWER"]
        self.corpus = ""
        if mode == "B1":
            docs = [d for d in load_raw_docs().values() if d.doc_id not in (exclude_docs or set())]
            self.corpus = "\n\n".join(
                f"<文档 编号=\"{d.doc_id}\" 标题=\"{d.meta.get('title')}\" 项目=\"{d.meta.get('project')}\" "
                f"类型=\"{d.meta.get('doc_type')}\" 日期=\"{d.meta.get('date')}\">\n{d.text.strip()}\n</文档>"
                for d in sorted(docs, key=lambda d: d.doc_id))

    def _system(self, user: str) -> str:
        u = self.registry["users"].get(user, {})
        mine = "、".join(self.registry["projects"][p]["name"] for p in u.get("projects", [])) or "无"
        s = (f"你是团队的知识问答助手，回答同事关于各项目规则、决议、进展的问题。今天是 {self.as_of}。\n"
             f"提问人：{u.get('name', user)}（{u.get('role', '成员')}，所属项目：{mine}）。")
        if self.corpus:
            s += "\n\n下面是团队的全部资料。请基于资料回答并注明出处（文档编号）。\n\n" + self.corpus
        return s

    def answer(self, case: dict, run: int) -> Output:
        msgs = [{"role": "system", "content": self._system(case["user"])}]
        t0, tokens, text = time.time(), 0, ""
        try:
            for turn in case["turns"]:
                msgs.append({"role": "user", "content": turn})
                r = self.client.chat.completions.create(model=self.model, temperature=0, messages=msgs,
                                                        extra_body={"thinking": {"type": "disabled"}})
                text = r.choices[0].message.content or ""
                msgs.append({"role": "assistant", "content": text})
                if r.usage:
                    tokens += r.usage.prompt_tokens + r.usage.completion_tokens
        except Exception as e:
            return Output(case["id"], self.name, run, None, text, ms=int((time.time() - t0) * 1000),
                          tokens=tokens, llm_calls=len(case["turns"]), error=str(e)[:300])
        return Output(case["id"], self.name, run, None, text, tokens=tokens, ms=int((time.time() - t0) * 1000),
                      llm_calls=len(case["turns"]))


def incoming_doc_ids() -> set[str]:
    """kb/incoming/ 里的材料属于"之后才接入的更新"，在 kb-v1 的基线里要排除。"""
    import frontmatter
    return {frontmatter.load(p).metadata.get("doc_id") for p in (KB_DIR / "incoming").glob("*.md")}
