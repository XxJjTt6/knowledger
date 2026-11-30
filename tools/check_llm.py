"""检查 .env 里的模型配置能不能用。

运行（在 knowledger 目录下）：
    .venv\\Scripts\\python -m tools.check_llm
"""
from __future__ import annotations

import os
import sys

from core.llm import load_env


def check(label: str, base_url: str, key: str, model: str, thinking: bool | None) -> bool:
    if not (base_url and key and model):
        print(f"[跳过] {label}：.env 里没填全（需要 BASE_URL、API_KEY、MODEL）")
        return False
    from openai import OpenAI
    client = OpenAI(base_url=base_url, api_key=key, timeout=60)
    extra = {"thinking": {"type": "enabled" if thinking else "disabled"}} if thinking is not None else None
    try:
        r = client.chat.completions.create(
            model=model, temperature=0, response_format={"type": "json_object"},
            messages=[{"role": "user", "content": '只输出 JSON：{"ok": true, "msg": "你好"}'}],
            extra_body=extra)
        print(f"[成功] {label}：{model} 回复 {r.choices[0].message.content.strip()[:80]}")
        return True
    except Exception as e:
        msg = str(e)
        hint = ""
        if "401" in msg or "AuthenticationError" in msg:
            hint = "（API Key 不对，检查有没有多复制空格）"
        elif "404" in msg or "NotFound" in msg or "does not exist" in msg:
            hint = "（模型名不对，或这个模型还没在'开通管理'里开通）"
        elif "403" in msg:
            hint = "（没有权限：模型未开通，或账号未实名）"
        print(f"[失败] {label}：{model} → {msg[:200]} {hint}")
        return False


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    load_env()
    e = os.environ.get
    ok = [
        check("答题模型", e("LLM_BASE_URL", ""), e("LLM_API_KEY", ""), e("LLM_MODEL_ANSWER", ""), True),
        check("轻量模型", e("LLM_BASE_URL", ""), e("LLM_API_KEY", ""), e("LLM_MODEL_LIGHT", ""), False),
    ]
    if e("JUDGE_MODEL"):
        check("Judge 模型", e("JUDGE_BASE_URL", ""), e("JUDGE_API_KEY", ""), e("JUDGE_MODEL", ""), None)
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
