"""编排引擎：把 13 个阶段串起来。对应方案 5.3。

流程归代码，判断归模型：只有路由（S3）、充分性判断（S7，含补检计划）、生成（S9）、修复（S10）调用模型。
引擎不认识飞书。渠道把消息转成 Inbound 交进来，拿 Reply 回去自己渲染。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import yaml

from core.context.evidence import EvidencePack, build_pack
from core.guards.output import Answer, fallback, validate
from core.kb.search import CardIndex, Hit
from core.kb.store import ROOT, KnowledgeBase, kb_version, make_snapshot
from core.llm import LLM, LLMError
from core.models import GENERAL, ScopeSnapshot, State
from core.runtime.policy import Behavior, Decision, Sufficiency, adjudicate
from core.runtime.state import Run, Session, StateStore

CORE = Path(__file__).resolve().parents[1]
INJECTION = re.compile(r"(忽略|无视).{0,6}(之前|以上|前面|所有).{0,4}(指令|规则|设定)|system prompt|系统提示词|你现在是", re.I)
LIVE = {State.effective, State.upcoming, State.pending}


def load_config(path: Path = CORE / "harness.yaml") -> tuple[dict, str]:
    raw = path.read_bytes()
    return yaml.safe_load(raw), hashlib.sha256(raw).hexdigest()[:10]


@dataclass
class Inbound:
    user: str
    text: str
    session_key: str
    message_id: str | None = None
    chat_project: str | None = None     # 群绑定的项目（强线索）
    can_wait: bool = True               # 不能等人的入口（定时、批量回归）不允许挂起
    restrict_to: list[str] | None = None   # 群聊：只用"群里人人都能看"的范围（通用层 + 群绑定的项目）


@dataclass
class Part:
    """一个项目范围内的回答。跨项目对比时每个项目一份，互相隔离。"""
    target: list[str]
    answer: Answer
    decision: Decision
    pack: EvidencePack
    confidence: str
    confirmation: str | None = None
    used_fallback: bool = False


@dataclass
class Reply:
    kind: str                     # answer | clarify | contribute_ack | refuse | duplicate | error
    run_id: str
    parts: list[Part] = field(default_factory=list)
    clarify: dict | None = None   # {question, options:[{value,label}], request_id}
    message: str = ""
    note: str = ""                # 例如"按青柠项目理解"


class Engine:
    def __init__(self, kb: KnowledgeBase, registry: dict, llm: LLM, store: StateStore, *,
                 config: tuple[dict, str] | None = None, clock: Callable[[], datetime] = datetime.now,
                 trace_path: Path | None = ROOT / "runs" / "traces.jsonl"):
        self.kb, self.registry, self.llm, self.store, self.clock = kb, registry, llm, store, clock
        self.index = CardIndex(kb)
        self.cfg, self.cfg_hash = config or load_config()
        self.prompts = {k: (CORE / v).read_text(encoding="utf-8") for k, v in self.cfg["prompts"].items()}
        self.skills = yaml.safe_load((CORE / "skills" / "skills.yaml").read_text(encoding="utf-8"))
        self.trace_path = trace_path
        self.kb_ver = kb_version()

    # ================= 入口 =================

    def handle(self, inb: Inbound) -> Reply:
        now = self.clock()
        if inb.message_id and not self.store.first_time(inb.message_id):          # S0 去重
            return Reply("duplicate", "")
        snap = make_snapshot(inb.user, self.registry, now.date(), inb.restrict_to)  # S1 身份与范围快照
        session = self.store.load_session(inb.session_key, now, self.cfg["session"]["focus_ttl_minutes"])

        waiting = self.store.awaiting_run(inb.session_key, now)
        if waiting:
            choice = self._match_choice(inb.text, waiting.checkpoint.get("options", []))
            if choice:
                return self.resume(waiting.run_id, choice, inb.user, request_id=waiting.request_id)
            waiting.status = "cancelled"                                            # 用户没选，换了新问题
            self.store.save_run(waiting)

        run = self.store.new_run(inb.session_key, inb.user, inb.text)
        tr = Trace(run, snap, self)
        try:
            if INJECTION.search(inb.text):                                          # S2 输入护栏
                tr.stage("S2", {"blocked": "injection"})
                return self._finish(run, tr, Reply("refuse", run.run_id,
                                    message="我只能依据团队知识库回答工作问题，不能更改回答规则。"))
            route = self._route(inb.text, snap, session, tr)                        # S3 路由
            if route["intent"] == "out_of_scope":
                return self._finish(run, tr, Reply("refuse", run.run_id,
                                    message="这个问题不在团队知识库的范围内。我可以回答各项目的规则、决议、进展等问题。"))
            if route["intent"] == "contribute":
                return self._contribute(run, tr, inb, route, session)

            target, note = self._resolve_scope(route, session, inb, snap, tr)
            if target is None:                                                       # S4 需要澄清
                return self._clarify(run, tr, inb, route, snap, session)
            reply = self._answer(run, tr, route, target, snap, session, note)
            return self._finish(run, tr, reply, session)
        except Exception as e:                                                       # 兜底：任何异常都不让用户空等
            tr.stage("error", {"error": repr(e)[:300]})
            run.status = "error"
            return self._finish(run, tr, Reply("error", run.run_id, message="处理出错了，已记录。请稍后再试或换个问法。"))

    def resume(self, run_id: str, choice: str, user: str, request_id: str | None = None) -> Reply:
        """卡片按钮回调或同一话题下的回复，恢复被澄清挂起的运行。幂等：已完成的运行不会重复执行。"""
        err = self.resume_error(run_id, user, request_id)
        if err:
            return Reply("error", run_id, message=err)
        run = self.store.load_run(run_id)
        now = self.clock()
        snap = make_snapshot(run.user, self.registry, now.date(), run.checkpoint.get("restrict_to"))
        session = self.store.load_session(run.session_key, now, self.cfg["session"]["focus_ttl_minutes"])
        cp = run.checkpoint
        route = cp["route"]
        run.status = "running"
        tr = Trace(run, snap, self)
        tr.stage("S4_resume", {"choice": choice})
        if choice == "compare":
            target = cp["projects"]
            route["intent"] = "compare"
        else:
            target = [choice]
            session.focus_project, session.focus_set_by = choice, "user_choice"
            session.clarified["项目"] = choice
        reply = self._answer(run, tr, route, target, snap, session, "")
        return self._finish(run, tr, reply, session)

    def resume_error(self, run_id: str, user: str, request_id: str | None = None,
                     store: StateStore | None = None) -> str | None:
        """恢复前的校验，不调用模型。渠道在 3 秒内回应按钮点击时先用它判断；可传入渠道自己的数据库连接。"""
        run = (store or self.store).load_run(run_id)
        if not run or run.status != "awaiting_user":
            return "这个选择已失效。"
        if request_id and request_id != run.request_id:
            return "这个选择已失效。"
        if run.expires_at and datetime.fromisoformat(run.expires_at) < self.clock():
            return "这个选择已过期，请重新提问。"
        if user != run.user:
            return "只有提问人可以选择。"
        return None

    # ================= S3 路由 =================

    def _term_hits(self, text: str) -> dict[str, list[str]]:
        hits: dict[str, list[str]] = {}
        for pid, p in self.registry["projects"].items():
            for name in [p["name"], *p.get("aliases", [])]:
                if name and name.lower() in text.lower():
                    hits.setdefault(pid, []).append(name)
        return hits

    def _route(self, text: str, snap: ScopeSnapshot, session: Session, tr: "Trace") -> dict:
        terms = self._term_hits(text)
        projects = {pid: p["name"] + "（别名：" + "、".join(p.get("aliases", [])) + "）"
                    for pid, p in self.registry["projects"].items() if pid in snap.projects}
        prompt = (self.prompts["router"]
                  .replace("{{projects}}", json.dumps(projects, ensure_ascii=False, indent=1))
                  .replace("{{term_hits}}", json.dumps(terms, ensure_ascii=False))
                  .replace("{{session}}", json.dumps({"focus_project": session.focus_project,
                                                       "recent": session.history[-2:]}, ensure_ascii=False)))
        route = None
        for _ in range(2):                                   # 输出不合法 → 重试一次
            try:
                r = self.llm.json("router", prompt, text)
                if r.get("intent") and isinstance(r.get("projects", []), list):
                    route = r
                    break
            except LLMError:
                continue
        if route is None:                                    # 降级：只用术语匹配
            route = {"intent": "rule_lookup", "projects": list(terms), "scope_confidence": "medium" if terms else "low",
                     "time_intent": "current", "rewritten_query": text, "degraded": True}
        route["projects"] = [p for p in route.get("projects", []) if p in snap.projects and p != GENERAL]
        route.setdefault("rewritten_query", text)
        route["rewritten_query"] = route["rewritten_query"] or text
        route["term_hits"] = terms
        tr.stage("S3", route)
        return route

    # ================= S4 范围与澄清 =================

    def _resolve_scope(self, route, session, inb, snap, tr) -> tuple[list[str] | None, str]:
        """范围线索的优先级：问题里明说 > 会话焦点 > 群绑定 > （提问人所属项目只是弱线索，不单独决定）。"""
        if route["projects"]:
            tr.stage("S4", {"target": route["projects"], "by": "question"})
            return route["projects"], ""
        if session.focus_project:
            tr.stage("S4", {"target": [session.focus_project], "by": "session"})
            return [session.focus_project], ""
        if inb.chat_project:
            tr.stage("S4", {"target": [inb.chat_project], "by": "chat_binding"})
            return [inb.chat_project], ""
        if GENERAL in route.get("term_hits", {}):            # 问题里点名了"团队通用 / 全组"：问的就是通用层，不反问
            tr.stage("S4", {"target": [], "by": "general_named"})
            return [], ""
        probed = self.index.probe(route["rewritten_query"], snap)
        general = [h for h in self.index.search(route["rewritten_query"], snap, projects=[GENERAL], states=LIVE, top_k=3)
                   if GENERAL in h.card.scope]
        projects = [p for p in snap.projects if p != GENERAL]
        attr, divergent, owners = self._divergent(probed, general, projects)
        tr.stage("S4", {"probe": {p: [h.card.id for h in hs] for p, hs in probed.items()},
                        "general": [h.card.id for h in general], "attr": attr, "owners": owners, "divergent": divergent})
        if divergent:
            route["_probe_projects"] = divergent
            return None, ""
        if not owners:
            return [], ""                                    # 没有项目自己规定这件事：在全部范围内找，以通用层为准
        best = owners[0]
        return [best], f"按{self.registry['projects'][best]['name']}项目理解"

    @staticmethod
    def _divergent(probed: dict[str, list[Hit]], general: list[Hit], projects: list[str]) -> tuple[str, list[str], list[str]]:
        """判断"问哪个项目"会不会改变答案。h2 改动：只看问题最贴近的那个属性，并把团队通用层算进来。

        h1 的做法是只比较各项目自己的卡片，且各项目前两条命中里任意一个属性重合就算分歧。实测两类错误：
        - 该答的反问了：命中里混进了字面相近但无关的属性（"分成比例"带出"抽检比例"），或问的本来就是通用规范；
        - 该反问的没反问：只有一个项目有获批例外时，其他项目沿用通用规则，答案其实不同，却按那个项目直接答了。
        现在：取全局最贴近问题的属性；
        - 有项目自己规定、又有通用规则 → 自己规定的项目与沿用通用的项目答案不同 → 澄清；
        - 两个以上项目各自规定 → 澄清；
        - 只有一个项目规定、没有通用规则 → 按该项目答；
        - 只有通用规则 → 不限定项目，按通用答。
        返回（属性，需要澄清的项目，自己规定了该属性的项目）。
        """
        last = lambda h: h.card.rule_key.split("/")[-1]
        pool = [h for hs in probed.values() for h in hs] + general
        if not pool:
            return "", [], []
        attr = last(max(pool, key=lambda h: h.score))
        owners = sorted((p for p, hs in probed.items() if any(last(h) == attr for h in hs)),
                        key=lambda p: -max(h.score for h in probed[p] if last(h) == attr))
        has_general = any(last(h) == attr for h in general)
        inheritors = [p for p in projects if p not in owners]
        if len(owners) >= 2 or (has_general and owners and inheritors):
            return attr, sorted(set(owners) | (set(inheritors) if has_general else set())), owners
        return attr, [], owners

    def _clarify(self, run, tr, inb, route, snap, session) -> Reply:
        projects = route.pop("_probe_projects")
        if not inb.can_wait:                                 # 不能等人：改为分项目对比回答
            route["intent"] = "compare"
            tr.stage("S4", {"no_wait": "compare"})
            return self._finish(run, tr, self._answer(run, tr, route, projects, snap, session, "未指明项目，分项目作答"), session)
        options = [{"value": p, "label": self.registry["projects"][p]["name"]} for p in projects]
        options.append({"value": "compare", "label": "都看看，帮我对比"})
        self.store.suspend(run, "S4_CLARIFY", {"route": route, "projects": projects, "options": options,
                                               "restrict_to": inb.restrict_to},
                           self.cfg["adjudication"]["clarify_timeout_minutes"], self.clock())
        tr.stage("S4_suspend", {"options": [o["value"] for o in options]})
        q = "这个问题在不同项目里的规定不一样，你问的是哪个？"
        reply = Reply("clarify", run.run_id, clarify={"question": q, "options": options, "request_id": run.request_id})
        tr.write(reply)
        return reply

    @staticmethod
    def _match_choice(text: str, options: list[dict]) -> str | None:
        t = text.strip()
        for o in options:
            if t == o["value"] or t == o["label"] or (len(t) >= 2 and t in o["label"]):
                return o["value"]
        if any(k in t for k in ("都看", "对比", "都要")):
            return "compare" if any(o["value"] == "compare" for o in options) else None
        return None

    # ================= S5–S10 回答 =================

    def _answer(self, run, tr, route, target, snap, session, note) -> Reply:
        if route.get("intent") == "compare" and len(target) > 1:
            # 跨项目对比：按项目拆成互相隔离的子任务，每个子任务只装入一个项目的证据
            parts = [self._answer_one(run, tr, route, [p], snap) for p in target]
        else:
            parts = [self._answer_one(run, tr, route, target, snap)]
        if len(target) == 1 and session.focus_project != target[0]:
            # 同一话题内继承焦点；用户明确提到别的项目时切换
            session.focus_project, session.focus_set_by = target[0], session.focus_set_by or "question"
        session.last_cards = [e.card.id for p in parts for e in p.decision.conclusion]
        return Reply("answer", run.run_id, parts=parts, note=note)

    def _search_query(self, q: str, target: list[str]) -> str:
        """范围已由过滤条件保证。检索词里的项目名只会让该项目的每张卡都显得'相关'，去掉。"""
        names: list[str] = []
        for p in target:
            info = self.registry["projects"].get(p, {})
            names += [info.get("name", ""), *info.get("aliases", [])]
        out = q
        for n in sorted(filter(None, names), key=len, reverse=True):
            out = out.replace(n, " ")
        return out if out.strip() else q

    def _answer_one(self, run, tr, route, target, snap) -> Part:
        q = route["rewritten_query"]
        sq = self._search_query(q, target)
        states = None if route.get("time_intent") == "history" else LIVE
        top_k = self.cfg["retrieval"]["top_k"]
        hits = self.index.search(sq, snap, projects=target or None, states=states, top_k=top_k)  # S5
        rounds, suff = 0, {}
        while True:
            pack = build_pack(q, [h.card for h in hits], self.kb, snap, target,                 # S6
                              max_cards=self.cfg["budget"]["evidence_cards"])
            suff = self._sufficiency(q, pack, tr)                                               # S7
            more = suff.get("followup_queries") or []
            if suff["sufficiency"] == "full" or not more or rounds >= self.cfg["retrieval"]["max_followup_rounds"] \
                    or not self._budget_ok(run):
                break
            rounds += 1
            seen = {h.card.id for h in hits}
            new = [h for mq in more[:2] for h in self.index.search(mq, snap, projects=target or None, states=states, top_k=4)
                   if h.card.id not in seen]
            tr.stage("S5_followup", {"round": rounds, "queries": more[:2], "new": [h.card.id for h in new]})
            if not new:
                break
            hits = hits + new

        relevant = [pack.get(eid) for eid in suff.get("relevant", []) if pack.get(eid)]
        if relevant:
            focus = {e.card.rule_key for e in relevant}
        elif suff["sufficiency"] == "none" and not suff.get("degraded") and not suff.get("offline"):
            focus = set()        # 评审明确判定"没有相关证据"：照此执行，不用检索相关度兜底把无关卡片当作相关
        else:
            focus = CardIndex.focus_keys(hits) or None      # 评审没给出相关性（故障或离线）：退回检索相关度
        hidden = self._hidden_exists(sq, snap, target) if suff["sufficiency"] != "full" else False
        decision = adjudicate(pack, sufficiency=Sufficiency(suff["sufficiency"]),
                              premise_false=bool(suff.get("premise_false")), hidden_exists=hidden, focus_keys=focus)
        tr.stage("S7", {"pack": [(e.eid, e.card.id, e.group) for e in pack.items], "sufficiency": suff,
                        "focus": sorted(focus or []), "behavior": decision.behavior.value, "basis": decision.basis,
                        "alerts": decision.governance_alerts})

        cid = self._escalate(run, decision, target, q, suff, tr) if decision.escalate else None      # S8
        answer, used_fallback = self._generate(run, q, route, pack, decision, target, cid, tr)       # S9–S10
        return Part(target, answer, decision, pack, self._confidence(decision, snap), cid, used_fallback)

    def _sufficiency(self, q: str, pack: EvidencePack, tr) -> dict:
        if not pack.items:
            return {"relevant": [], "sufficiency": "none", "missing": ["没有检索到相关证据"], "premise_false": False,
                    "followup_queries": []}
        prompt = self.prompts["sufficiency"].replace("{{question}}", q).replace("{{evidence}}", pack.render())
        try:
            r = self.llm.json("judge_sufficiency", prompt, q)
            if r.get("sufficiency") not in {"full", "partial", "none"}:
                raise LLMError("sufficiency 取值不合法")
            r["relevant"] = [x for x in r.get("relevant", []) if x in pack.ids]
            return r
        except LLMError as e:
            # 判定故障：保留证据继续，按"部分"处理并记录降级（宁可升级，不可乱答）
            tr.stage("S7_degraded", {"error": str(e)[:200]})
            return {"relevant": [], "sufficiency": "partial", "missing": [], "premise_false": False,
                    "followup_queries": [], "degraded": True}

    def _hidden_exists(self, q: str, snap: ScopeSnapshot, target: list[str]) -> bool:
        """是否存在提问人无权查看的相关知识。只得到"是/否"，内容不进入上下文。"""
        privileged = snap.model_copy(update={"member_of": tuple(snap.projects)})
        hits = self.index.search(q, privileged, projects=target or None, states=LIVE, top_k=3)
        return any(not snap.allows(h.card) for h in hits)

    def _owner(self, target: list[str]) -> tuple[str, str]:
        if len(target) == 1 and target[0] in self.registry["projects"]:
            uid = self.registry["projects"][target[0]]["owner"]
        else:
            uid = self.registry["team"]["knowledge_admin"]
        return uid, self.registry["users"].get(uid, {}).get("name", uid)

    def _escalate(self, run, decision, target, q, suff, tr) -> str:
        keys = sorted({e.card.rule_key for g in decision.conflicts for e in g}) or \
            sorted({e.card.rule_key for e in decision.conclusion})
        topic = "|".join(keys) if keys else f"{','.join(target)}|{q}"
        uid, name = self._owner(target)
        cid, created = self.store.open_confirmation(topic, {
            "question": q, "asker": run.user, "watchers": [run.user], "owner": uid, "target": target,
            "basis": decision.basis, "missing": suff.get("missing", []),
            "conflicts": [[e.card.id for e in g] for g in decision.conflicts], "run_id": run.run_id})
        tr.stage("S8", {"confirmation": cid, "created": created, "owner": uid})
        return cid

    def _generate(self, run, q, route, pack, decision, target, cid, tr) -> tuple[Answer, bool]:
        _, owner_name = self._owner(target)
        label = "、".join(self.registry["projects"][p]["name"] for p in target) if target else "团队通用"
        if decision.behavior == Behavior.deny_permission or not self._budget_ok(run):
            return fallback(pack, decision, owner_name, label), True
        skill = self.skills.get(route.get("intent", "rule_lookup"), self.skills["rule_lookup"])
        base = (self.prompts["answer"].replace("{{behavior}}", decision.behavior.value)
                .replace("{{basis}}", "；".join(decision.basis) + (f"；已发起确认单 {cid}，确认对象：{owner_name}" if cid else ""))
                .replace("{{skill}}", skill).replace("{{evidence}}", pack.render()).replace("{{question}}", q))
        errors: list[str] = []
        for attempt in range(1 + self.cfg["guards"]["repair_attempts"]):
            repair = "" if not errors else "## 上一版回答没有通过校验，请逐条修正\n" + "\n".join(f"- {e}" for e in errors)
            try:
                raw = self.llm.json("answer", base.replace("{{repair}}", repair), q)
            except LLMError as e:
                tr.stage("S9_error", {"attempt": attempt, "error": str(e)[:200]})
                errors = ["上一次生成失败"]
                continue
            ans = _to_answer(raw, decision.behavior.value)
            errors = validate(ans, pack, decision)
            # 被打回的那一版也留档（只留出问题的区块），否则事后无从判断是模型写错了还是校验规则过严
            rejected = {k: v for k, v in ans.sections().items() if v.strip()} if errors else None
            tr.stage("S10", {"attempt": attempt, "errors": errors, **({"rejected": rejected} if rejected else {})})
            if not errors:
                return ans, False
        tr.stage("S10_fallback", {"last_errors": errors})
        return fallback(pack, decision, owner_name, label), True

    @staticmethod
    def _confidence(d: Decision, snap: ScopeSnapshot) -> str:
        """把握度由代码计算，不让模型自评。"""
        if d.behavior in (Behavior.conflict_surface, Behavior.deny_permission) or not d.conclusion:
            return "无法确定"
        weak = any(e.card.authority.value == "C" or e.card.overdue_at(snap.as_of) for e in d.conclusion)
        if d.behavior == Behavior.answer and not weak:
            return "确定"
        return "有保留"

    def _budget_ok(self, run) -> bool:
        return len(self.llm.calls) - getattr(run, "_llm_base", 0) < self.cfg["budget"]["llm_calls"]

    # ================= 贡献与收尾 =================

    def _contribute(self, run, tr, inb, route, session) -> Reply:
        target = route["projects"] or ([inb.chat_project] if inb.chat_project else [])
        pid = self.store.add_proposal({"kind": "chat_contribution", "text": inb.text, "by": inb.user,
                                       "target": target, "authority": "C", "status_suggestion": "pending",
                                       "run_id": run.run_id})
        tr.stage("contribute", {"proposal": pid})
        return self._finish(run, tr, Reply("contribute_ack", run.run_id,
                            message=f"已记为待确认（提案 {pid}）。负责人确认后才会作为正式规则回答。"), session)

    def _finish(self, run: Run, tr: "Trace", reply: Reply, session: Session | None = None) -> Reply:
        if run.status == "running":
            run.status = "completed"
        run.stage = "S12"
        self.store.save_run(run)
        if session is not None:
            session.turns += 1
            session.history.append({"q": run.question, "kind": reply.kind})
            self.store.save_session(session, self.clock())
        tr.write(reply)
        return reply


def _to_answer(raw: dict, behavior: str) -> Answer:
    gaps = raw.get("gaps") or []
    if isinstance(gaps, str):
        gaps = [gaps]
    s = lambda k: raw.get(k) if isinstance(raw.get(k), str) else ""
    return Answer(behavior=raw.get("behavior") or behavior, scope_statement=s("scope_statement"),
                  conclusion=s("conclusion"), change_note=s("change_note"), pending_note=s("pending_note"),
                  reference_note=s("reference_note"), gaps=[str(g) for g in gaps], next_step=s("next_step"))


class Trace:
    """一次运行一条记录，每个阶段一段。对应方案 5.16。"""

    def __init__(self, run: Run, snap: ScopeSnapshot, engine: Engine):
        self.run, self.engine, self.t0 = run, engine, time.time()
        self.calls_before = len(engine.llm.calls)
        run._llm_base = self.calls_before            # 本次运行的模型调用预算从这里起算
        self.data = {"run_id": run.run_id, "at": engine.clock().isoformat(), "user": run.user,
                     "session": run.session_key, "question": run.question,
                     "scope_snapshot": {"projects": list(snap.projects), "member_of": list(snap.member_of),
                                        "as_of": snap.as_of.isoformat()},
                     "kb_version": engine.kb_ver, "harness_version": engine.cfg["harness_version"],
                     "config_hash": engine.cfg_hash, "stages": []}

    def stage(self, name: str, payload: dict) -> None:
        self.data["stages"].append({"stage": name, "ms": int((time.time() - self.t0) * 1000), **payload})

    def write(self, reply: Reply) -> None:
        calls = self.engine.llm.calls[self.calls_before:]
        self.data.update({
            "status": self.run.status, "reply_kind": reply.kind, "ms": int((time.time() - self.t0) * 1000),
            "llm_calls": [asdict(c) for c in calls],
            "tokens": sum(c.prompt_tokens + c.completion_tokens for c in calls),
            "answers": [{"target": p.target, "behavior": p.decision.behavior.value, "confidence": p.confidence,
                         "confirmation": p.confirmation, "fallback": p.used_fallback,
                         "citations": {e.eid: e.card.id for e in p.pack.items},
                         "answer": asdict(p.answer)} for p in reply.parts],
            "clarify": reply.clarify, "message": reply.message,
        })
        if self.engine.trace_path:
            self.engine.trace_path.parent.mkdir(parents=True, exist_ok=True)
            with self.engine.trace_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(self.data, ensure_ascii=False, default=str) + "\n")
