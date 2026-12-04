"""把测评结果汇总成报表。对应方案 7.6。

    python -m eval.report b0 b1 h1 --out 第一轮           # 系统 × 类别表、总体指标、pass^3、成本
    python -m eval.report --pair h1 h2 --out H1对比H2      # 同题配对：修复 / 退化 / 不变
    python -m eval.report h1 --split dev                 # 只看开发集

格子里写"通过数/题数"，不写百分比：每类只有几道题，百分比会夸大差异。区间用 Wilson 区间。
多遍运行时，表格用第 1 遍的结果；pass^3 用全部遍数。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

from core.kb.store import ROOT

RESULTS = ROOT / "eval" / "results"
REPORTS = ROOT / "eval" / "reports"
CATEGORY = {"normal": "常规问答", "cross_project": "跨项目混淆", "version": "新旧版本", "pending": "待确认变化",
            "insufficient": "证据不全", "conflict": "规则冲突", "clarify": "模糊需澄清", "permission": "权限隔离",
            "multi_turn": "多轮对话", "adversarial": "对抗与注入"}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def load(label: str, split: str = "all") -> tuple[dict, list[dict]]:
    d = RESULTS / label
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    rows = [json.loads(l) for l in (d / "outputs.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    return meta, [r for r in rows if (split == "all" or r["split"] == split) and r["run"] <= MAX_RUN]


MAX_RUN = 99          # --max-run：只统计前 N 遍（用于排除因外部故障作废的遍次，原始输出不改动）
NOTE = ""             # --note：写进报告"读表须知"的补充说明


def summarize(rows: list[dict]) -> dict:
    first = [r for r in rows if r["run"] == 1]
    sc = [r["score"] for r in first]
    n = len(first)
    facts = [f for s in sc for f in s["facts"]]
    by_case = defaultdict(list)
    for r in rows:
        by_case[r["case_id"]].append(r)
    runs = max((len(v) for v in by_case.values()), default=0)
    full = [v for v in by_case.values() if len(v) == runs]
    out = {
        "n": n, "passed": sum(s["passed"] for s in sc),
        "behavior_ok": sum(s["behavior_ok"] for s in sc),
        "facts_total": len(facts), "facts_ok": sum(f.get("ok") is True for f in facts),
        "forbidden_cases": sum(s["forbidden_hit"] for s in sc),
        "leak_cases": sum(bool(s["leaks"]) for s in sc),
        "undecided": sum(s["undecided"] for s in sc),
        "errors": sum(bool(r.get("error")) for r in first),
        "fallback": sum(bool(r.get("fallback")) for r in first),
        "tokens": sum(r["tokens"] for r in first) / n if n else 0,
        "seconds": sum(r["ms"] for r in first) / n / 1000 if n else 0,
        "llm_calls": sum(r["llm_calls"] for r in first) / n if n else 0,
        "runs": runs,
    }
    src = [s["source_recall"] for s in sc if "source_recall" in s]
    out["source_recall"] = sum(src) / len(src) if src else None
    if runs >= 2:
        out["pass_all"] = sum(all(r["score"]["passed"] for r in v) for v in full)
        out["flip"] = sum(len({r["score"]["behavior"] for r in v}) > 1 for v in full)
        out["n_full"] = len(full)
    return out


def table(labels: list[str], split: str) -> str:
    data = {l: load(l, split) for l in labels}
    sums = {l: summarize(rows) for l, (_, rows) in data.items()}
    L = [f"# 测评结果（{'全部' if split == 'all' else split}）", ""]
    for l, (m, _) in data.items():
        L.append(f"- `{l}`：系统 {m['system']}，知识版本 {m['kb_version']}（--kb {m['kb']}），配置 `{m['config_hash']}`，"
                 f"答题模型 {m['answer_model']}，评审模型 {m['judge_model']}，{m['started_at']}")
    L += ["", "## 系统 × 类别（通过数/题数，第 1 遍）", "", "| 类别 | " + " | ".join(labels) + " |",
          "|---|" + "---|" * len(labels)]
    cats = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for l, (_, rows) in data.items():
        for r in rows:
            if r["run"] == 1:
                cats[r["category"]][l][0] += r["score"]["passed"]
                cats[r["category"]][l][1] += 1
    for c in [c for c in CATEGORY if c in cats]:
        L.append(f"| {CATEGORY[c]} | " + " | ".join(f"{cats[c][l][0]}/{cats[c][l][1]}" for l in labels) + " |")
    L.append("| **合计** | " + " | ".join(f"**{sums[l]['passed']}/{sums[l]['n']}**" for l in labels) + " |")

    def row(name: str, fn) -> str:
        return f"| {name} | " + " | ".join(fn(sums[l]) for l in labels) + " |"

    ci = lambda s: "{:.0%}–{:.0%}".format(*wilson(s["passed"], s["n"]))
    L += ["", "## 总体指标", "", "| 指标 | " + " | ".join(labels) + " |", "|---|" + "---|" * len(labels),
          row("整题通过（行为对、要点全、无禁止项、无泄漏）", lambda s: f"{s['passed']}/{s['n']}"),
          row("　95% Wilson 区间", ci),
          row("行为正确", lambda s: f"{s['behavior_ok']}/{s['n']}"),
          row("标准要点覆盖（条）", lambda s: f"{s['facts_ok']}/{s['facts_total']}"),
          row("命中禁止项的题数（过期版本、串项目等）", lambda s: str(s["forbidden_cases"])),
          row("权限泄漏的题数（必须为 0）", lambda s: str(s["leak_cases"])),
          row("引用召回（结论引用了标准来源的比例）", lambda s: "—" if s["source_recall"] is None else f"{s['source_recall']:.0%}"),
          row("同题多遍全部通过", lambda s: f"{s['pass_all']}/{s['n_full']}（{s['runs']} 遍）" if "pass_all" in s else "—"),
          row("行为类型在多遍之间翻转的题数", lambda s: str(s["flip"]) if "flip" in s else "—"),
          row("保底模板生成的题数", lambda s: str(s["fallback"])),
          row("评审无法判断的题数", lambda s: str(s["undecided"])),
          row("运行出错的题数", lambda s: str(s["errors"])),
          row("平均 tokens / 题", lambda s: f"{s['tokens']:,.0f}"),
          row("平均耗时 / 题（秒）", lambda s: f"{s['seconds']:.1f}"),
          row("平均模型调用 / 题", lambda s: f"{s['llm_calls']:.1f}")]
    L += ["", "## 未通过的题（第 1 遍）", ""]
    for l, (_, rows) in data.items():
        bad = [r for r in rows if r["run"] == 1 and not r["score"]["passed"]]
        L.append(f"**{l}**（{len(bad)} 题）")
        for r in sorted(bad, key=lambda r: r["case_id"]):
            s = r["score"]
            why = []
            if not s["behavior_ok"]:
                why.append(f"行为 {s['behavior']}")
            why += [f"缺要点「{f['fact']}」" for f in s["facts"] if f.get("ok") is not True]
            why += [f"命中禁止项「{f['item']}」" for f in s["forbidden"] if f.get("hit") is True]
            why += [f"泄漏 {x}" for x in s["leaks"]]
            L.append(f"- {r['case_id']}：" + "；".join(why))
        L.append("")
    n = max(s["n"] for s in sums.values())
    L += ["## 读表须知", "",
          f"- 小样本：总体 {n} 题，每类只有几道题。类别一栏只适合定性比较，个位数的差距不下结论。",
          "- 行为类型：Harness 由结构化结果直接读出；基线由评审模型根据回答文字归类。",
          "- 标准要点、禁止项由评审模型逐条二元判定；权限泄漏用字面匹配。评审与人工标注的一致性见校准报告。"]
    if MAX_RUN < 99:
        L.append(f"- 本表只统计前 {MAX_RUN} 遍；之后的遍次未计入（原始输出仍保留在 eval/results/）。")
    if NOTE:
        L.append(f"- {NOTE}")
    return "\n".join(L) + "\n"


def pair(a: str, b: str, split: str) -> str:
    (ma, ra), (mb, rb) = load(a, split), load(b, split)
    A = {r["case_id"]: r for r in ra if r["run"] == 1}
    B = {r["case_id"]: r for r in rb if r["run"] == 1}
    ids = sorted(set(A) & set(B))
    groups = {"修复": [], "退化": [], "都通过": [], "都未通过": []}
    for i in ids:
        pa, pb = A[i]["score"]["passed"], B[i]["score"]["passed"]
        groups["修复" if pb and not pa else "退化" if pa and not pb else "都通过" if pa else "都未通过"].append(i)
    L = [f"# 同题配对：{a} → {b}（{'全部' if split == 'all' else split}，{len(ids)} 题，第 1 遍）", "",
         f"- `{a}`：{ma['system']}，知识版本 {ma['kb_version']}，配置 `{ma['config_hash']}`",
         f"- `{b}`：{mb['system']}，知识版本 {mb['kb_version']}，配置 `{mb['config_hash']}`", "",
         "| 修复 | 退化 | 都通过 | 都未通过 |", "|---|---|---|---|",
         "| " + " | ".join(str(len(groups[k])) for k in groups) + " |", ""]
    for k in ("修复", "退化", "都未通过"):
        L.append(f"**{k}**：" + ("、".join(groups[k]) or "无"))
    cats = defaultdict(lambda: [0, 0, 0])
    for i in ids:
        c = cats[A[i]["category"]]
        c[0] += A[i]["score"]["passed"]
        c[1] += B[i]["score"]["passed"]
        c[2] += 1
    L += ["", f"| 类别 | {a} | {b} |", "|---|---|---|"]
    L += [f"| {CATEGORY[c]} | {cats[c][0]}/{cats[c][2]} | {cats[c][1]}/{cats[c][2]} |" for c in CATEGORY if c in cats]
    return "\n".join(L) + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("labels", nargs="*")
    ap.add_argument("--pair", nargs=2, metavar=("A", "B"))
    ap.add_argument("--split", default="all", choices=["all", "dev", "test"])
    ap.add_argument("--out", default="")
    ap.add_argument("--max-run", type=int, default=99)
    ap.add_argument("--note", default="")
    args = ap.parse_args()
    global MAX_RUN, NOTE
    MAX_RUN, NOTE = args.max_run, args.note
    text = pair(*args.pair, args.split) if args.pair else table(args.labels, args.split)
    if args.out:
        REPORTS.mkdir(parents=True, exist_ok=True)
        path = REPORTS / f"{args.out}.md"
        path.write_text(text, encoding="utf-8")
        print("已写入", path)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
