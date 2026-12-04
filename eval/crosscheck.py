"""评审交叉核对：用第二个评审模型把同一批回答重新判一遍，逐项比较两位评审的结论。

    python -m eval.crosscheck h2 b1        # 对每个标签的第 1 遍结果做交叉核对

这一步**不能代替人工标注**：两个模型可能犯同样的错。它回答的是一个更窄的问题——
"换一个评审模型，判定结论会不会变？"一致率高说明结论对评审模型的选择不敏感；
不一致的项逐条列出，供人工复核。

第二评审：答题用的同厂商轻量模型（.env 的 LLM_MODEL_LIGHT），与主评审（JUDGE_MODEL）不同；
它不参与答题环节中的"生成"（答题模型是 LLM_MODEL_ANSWER）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import yaml

from core.kb.store import ROOT, load_registry
from core.llm import load_env
from eval.judge import Judge, score
from eval.label import kappa
from eval.report import RESULTS


class SecondJudge(Judge):
    def __init__(self):
        from openai import OpenAI
        load_env()
        self.model = os.environ["LLM_MODEL_LIGHT"]
        self.client = OpenAI(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"], timeout=90)
        self.calls = self.tokens = 0


def items(s: dict) -> list[tuple[str, str, bool | None]]:
    out = [("行为", s["behavior"], s["behavior_ok"])] if s.get("behavior_by") == "judge" else []
    out += [("要点", f["fact"], f.get("ok")) for f in s["facts"]]
    out += [("禁止项", f["item"], f.get("hit")) for f in s["forbidden"]]
    return out


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("labels", nargs="+")
    args = ap.parse_args()
    cases = {c["id"]: c for c in yaml.safe_load((ROOT / "eval" / "cases" / "main.yaml").read_text(encoding="utf-8"))}
    registry, judge2 = load_registry(), SecondJudge()
    primary_model = os.environ.get("JUDGE_MODEL")
    lines = ["# 评审交叉核对", "",
             f"主评审 `{primary_model}`，第二评审 `{judge2.model}`。对象：各系统第 1 遍的全部判定项。",
             "Harness 的行为类型由代码读出，不参与比较；基线的行为类型由评审模型归类，参与比较。", "",
             "| 系统 | 判定项 | 第二评审未给出结论 | 一致 | 一致率 | Cohen's κ | 整题通过（主 / 第二） |", "|---|---|---|---|---|---|---|"]
    detail: list[str] = []
    for label in args.labels:
        meta = json.loads((RESULTS / label / "meta.json").read_text(encoding="utf-8"))
        rows = [json.loads(x) for x in (RESULTS / label / "outputs.jsonl").read_text(encoding="utf-8").splitlines()]
        rows = sorted((r for r in rows if r["run"] == 1), key=lambda r: r["case_id"])

        def rejudge(r):
            out = {k: v for k, v in r.items() if k != "score"}
            return r, score(cases[r["case_id"]], out, judge2, meta["kb"], registry)

        with ThreadPoolExecutor(max_workers=4) as pool:
            pairs_rows = list(pool.map(rejudge, rows))
        pairs, p1, p2, missing = [], 0, 0, 0
        for r, s2 in pairs_rows:
            s1 = r["score"]
            p1 += bool(s1["passed"]); p2 += bool(s2["passed"])
            for (kind, content, a), (_, _, b) in zip(items(s1), items(s2)):
                if a is None:
                    continue
                if b is None:              # 第二评审调用失败或输出不合格式：不算一致也不算不一致，单独计数
                    missing += 1
                    continue
                pairs.append((a, b))
                if a != b:
                    detail.append(f"| {label} | {r['case_id']} | {kind} | {content} | {'成立' if a else '不成立'} | {'成立' if b else '不成立'} |")
        agree = sum(a == b for a, b in pairs)
        lines.append(f"| {label} | {len(pairs) + missing} | {missing} | {agree} | {agree / len(pairs):.0%} | {kappa(pairs):.2f} | {p1} / {p2} |")
    lines += ["", f"第二评审调用 {judge2.calls} 次，{judge2.tokens:,} tokens。", "",
              "## 两位评审结论不同的项", "", "| 系统 | 题 | 类型 | 判定内容 | 主评审 | 第二评审 |", "|---|---|---|---|---|---|"]
    lines += detail or ["| — | — | — | 无 | — | — |"]
    lines += ["", "说明：这是模型之间的一致性，不是与人工判断的一致性。κ 在 0.6–0.8 为较强一致，0.8 以上为很强一致。"]
    out = ROOT / "eval" / "reports" / "评审交叉核对.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:12 + len(args.labels)]))
    print("报告：", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
