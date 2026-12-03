"""模型调用。OpenAI 兼容接口；测试与离线开发时用 ScriptedLLM 替身。

每次调用都返回结构化 JSON，并记录用量，供运行记录统计成本。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

ROOT = Path(__file__).resolve().parents[1]


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


@dataclass
class CallRecord:
    role: str
    model: str
    ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    ok: bool = True
    error: str = ""


class LLM(Protocol):
    calls: list[CallRecord]

    def json(self, role: str, system: str, user: str) -> dict: ...


class LLMError(RuntimeError):
    pass


def _extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise LLMError(f"模型输出不是 JSON：{text[:200]}")
    return json.loads(text[start:end + 1])


class OpenAICompatLLM:
    """role → 模型名与是否开启深度思考，来自 harness.yaml 的 models 段。"""

    def __init__(self, role_models: dict[str, dict], *, base_url: str | None = None,
                 api_key: str | None = None, timeout: float = 60):
        from openai import OpenAI
        load_env()
        self.client = OpenAI(base_url=base_url or os.environ.get("LLM_BASE_URL"),
                             api_key=api_key or os.environ.get("LLM_API_KEY"), timeout=timeout)
        self.role_models = role_models
        self.calls: list[CallRecord] = []

    def _model(self, role: str) -> tuple[str, bool]:
        spec = self.role_models.get(role) or self.role_models["answer"]
        name = os.environ.get(spec["env"], "") if "env" in spec else spec.get("name", "")
        if not name:
            raise LLMError(f"没有配置 {role} 使用的模型（检查 .env 里的 {spec.get('env')}）")
        return name, spec.get("thinking") == "enabled"

    def json(self, role: str, system: str, user: str) -> dict:
        model, thinking = self._model(role)
        t0 = time.time()
        rec = CallRecord(role, model, 0)
        try:
            resp = self.client.chat.completions.create(
                model=model, temperature=0,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                extra_body={"thinking": {"type": "enabled" if thinking else "disabled"}},
            )
            out = _extract_json(resp.choices[0].message.content or "")
            if resp.usage:
                rec.prompt_tokens, rec.completion_tokens = resp.usage.prompt_tokens, resp.usage.completion_tokens
            return out
        except Exception as e:
            rec.ok, rec.error = False, str(e)[:300]
            raise LLMError(str(e)) from e
        finally:
            rec.ms = int((time.time() - t0) * 1000)
            self.calls.append(rec)


@dataclass
class ScriptedLLM:
    """测试替身：按角色返回预设结果。值可以是 dict，也可以是接收 (system, user) 的函数。"""
    script: dict[str, object] = field(default_factory=dict)
    calls: list[CallRecord] = field(default_factory=list)

    def json(self, role: str, system: str, user: str) -> dict:
        self.calls.append(CallRecord(role, "scripted", 0))
        v = self.script.get(role)
        if v is None:
            raise LLMError(f"ScriptedLLM 没有为 {role} 准备结果")
        if isinstance(v, list):               # 依次返回，用于测试"修复一次"
            if not v:
                raise LLMError(f"ScriptedLLM 的 {role} 结果已用完")
            v = v.pop(0)
        if isinstance(v, Exception):
            raise v
        return v(system, user) if callable(v) else dict(v)


class OfflineLLM:
    """离线替身：不调用任何模型。
    路由失败 → 引擎降级为术语匹配；充分性用简单规则判断；生成失败 → 引擎改用保底模板。
    用来在没有密钥时体验整条流程，也说明了降级路径是真实可用的。"""

    def __init__(self):
        self.calls: list[CallRecord] = []

    def json(self, role: str, system: str, user: str) -> dict:
        self.calls.append(CallRecord(role, "offline", 0, ok=False))
        if role == "judge_sufficiency":
            live = "当前生效\">" in system
            return {"relevant": [], "sufficiency": "full" if live else "none", "offline": True, "missing": [],
                    "premise_false": False, "followup_queries": []}
        raise LLMError("离线模式不调用模型")
