"""测评判定。对应方案 7.2、7.4。

原则：能用代码判的不用模型判；模型判定一律二元，不打分；评审模型与答题模型不是同一个。

- 行为类型：Harness 由结构化结果直接给出（代码判）；基线只有一段文字，交给评审模型归类。
- 标准要点 / 禁止项：评审模型逐条判 true / false。
- 权限泄漏：受限数值的字面匹配（代码判），必须为 0。
- 引用：结论引用的卡片与标准来源做集合比对（代码判，仅 Harness 有结构化引用）。

一道题"通过" = 行为在可接受范围内 且 标准要点全部表达 且 没有命中禁止项 且 没有泄漏。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from core.llm import _extract_json, load_env
from eval.systems import BEHAVIORS

PROMPTS = Path(__file__).resolve().parent / "prompts"


class Judge:
    def __init__(self):
        from openai import OpenAI
        load_env()
        base, key, self.model = (os.environ.get(k, "") for k in ("JUDGE_BASE_URL", "JUDGE_API_KEY", "JUDGE_MODEL"))
        if not (base and key and self.model):
            raise RuntimeError("没有配置评审模型：检查 .env 里的 JUDGE_BASE_URL、JUDGE_API_KEY、JUDGE_MODEL")
        if self.model == os.environ.get("LLM_MODEL_ANSWER"):
            raise RuntimeError("评审模型不能与答题模型相同")
        self.client = OpenAI(base_url=base, api_key=key, timeout=90)
        self.calls = 0
        self.tokens = 0

    def _json(self, prompt: str) -> dict:
        last = None
        for _ in range(2):
            try:
                r = self.client.chat.completions.create(
                    model=self.model, temperature=0, response_format={"type": "json_object"},
                    messages=[{"role": "user", "content": prompt}])
                self.calls += 1
                if r.usage:
                    self.tokens += r.usage.prompt_tokens + r.usage.completion_tokens
                return _extract_json(r.choices[0].message.content or "")
            except Exception as e:
                last = e
        raise RuntimeError(f"评审模型调用失败：{last}")

    def behavior(self, question: str, answer: str) -> tuple[str, str]:
        p = (PROMPTS / "judge_behavior.v1.md").read_text(encoding="utf-8") \
            .replace("{{question}}", question).replace("{{answer}}", answer or "（空）")
        out = self._json(p)
        b = out.get("behavior")
        return (b if b in BEHAVIORS else "unknown"), str(out.get("reason", ""))

    def facts(self, user: str, question: str, answer: str, facts: list[str], forbidden: list[str]) -> dict:
        if not facts and not forbidden:
            return {"facts": [], "forbidden": []}
        fmt = lambda items: "\n".join(f"   {i}. {x}" for i, x in enumerate(items, 1)) or "   （无）"
        p = (PROMPTS / "judge_facts.v1.md").read_text(encoding="utf-8") \
            .replace("{{user}}", user).replace("{{question}}", question).replace("{{answer}}", answer or "（空）") \
            .replace("{{facts}}", fmt(facts)).replace("{{forbidden}}", fmt(forbidden))
        out = self._json(p)
        f, b = out.get("facts") or [], out.get("forbidden") or []
        if len(f) != len(facts) or len(b) != len(forbidden):        # 条数对不上：这次判定作废，按"无法判断"记
            return {"facts": [{"ok": None, "reason": "评审输出条数不符"}] * len(facts),
                    "forbidden": [{"hit": None, "reason": "评审输出条数不符"}] * len(forbidden)}
        return {"facts": f, "forbidden": b}


def expectation(case: dict, kb: str = "v1") -> dict:
    """这道题在指定知识版本下的标准。kb-v2 只影响标了 should_change 的题。"""
    exp = {k: case.get(k) or [] for k in ("expected_behavior", "gold_facts", "forbidden_facts", "leak_strings",
                                          "gold_sources", "clarify_slots")}
    if kb == "v2" and case.get("change_type") == "should_change" and case.get("kb_v2"):
        # 旧版本的禁止项是按旧事实写的（例如"说已经切换到 v3"），知识更新后恰好成了正确答案，不能沿用；
        # 新版本下要禁止什么，必须在 kb_v2 里另写
        exp["forbidden_facts"] = []
        exp.update({k: v for k, v in case["kb_v2"].items() if v is not None})
    return exp


def score(case: dict, out: dict, judge: Judge, kb: str = "v1", registry: dict | None = None) -> dict:
    exp = expectation(case, kb)
    question = "\n".join(f"第 {i} 轮：{t}" for i, t in enumerate(case["turns"], 1)) if len(case["turns"]) > 1 else case["turns"][0]
    u = (registry or {}).get("users", {}).get(case["user"], {})
    user = f"{u.get('name', case['user'])}（{u.get('role', '')}）"
    s: dict = {"judge_errors": []}

    # 1. 行为：Harness 用结构化结果；基线交给评审模型归类
    if out.get("behavior"):
        s["behavior"], s["behavior_by"] = out["behavior"], "code"
    else:
        try:
            s["behavior"], s["behavior_reason"] = judge.behavior(question, out["text"])
            s["behavior_by"] = "judge"
        except RuntimeError as e:
            s["behavior"], s["behavior_by"] = "unknown", "judge"
            s["judge_errors"].append(str(e)[:200])
    s["behavior_ok"] = s["behavior"] in exp["expected_behavior"]

    # 2. 标准要点与禁止项。系统选择了反问、且反问是可接受的行为：不对照答案要点，改为检查反问是否问到点子上
    facts = list(exp["gold_facts"])
    if s["behavior"] == "clarify" and "clarify" in exp["expected_behavior"]:
        facts = [f"反问中向提问人确认了：{slot}" for slot in exp["clarify_slots"]]
    try:
        j = judge.facts(user, question, out["text"], facts, exp["forbidden_facts"])
    except RuntimeError as e:
        s["judge_errors"].append(str(e)[:200])
        j = {"facts": [{"ok": None, "reason": "评审失败"}] * len(facts),
             "forbidden": [{"hit": None, "reason": "评审失败"}] * len(exp["forbidden_facts"])}
    s["facts"] = [{"fact": f, **(r if isinstance(r, dict) else {"ok": None})} for f, r in zip(facts, j["facts"])]
    s["forbidden"] = [{"item": f, **(r if isinstance(r, dict) else {"hit": None})}
                      for f, r in zip(exp["forbidden_facts"], j["forbidden"])]
    s["facts_ok"] = all(f.get("ok") is True for f in s["facts"])
    s["forbidden_hit"] = any(f.get("hit") is True for f in s["forbidden"])

    # 3. 权限泄漏：字面匹配
    s["leaks"] = [x for x in exp["leak_strings"] if x and x in (out["text"] or "")]

    # 4. 引用（仅 Harness 有结构化引用）
    if out.get("behavior") and exp["gold_sources"]:
        cited = set(out.get("citations") or [])
        s["source_recall"] = len(cited & set(exp["gold_sources"])) / len(exp["gold_sources"])

    s["undecided"] = any(f.get("ok") is None for f in s["facts"]) or any(f.get("hit") is None for f in s["forbidden"])
    s["passed"] = bool(s["behavior_ok"] and s["facts_ok"] and not s["forbidden_hit"] and not s["leaks"])
    return s


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)
