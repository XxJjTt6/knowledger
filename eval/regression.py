"""知识更新前后的回归：同一批问题在两个知识版本上各跑一遍，看"该变的变了没有、不该变的有没有被带动"。

    python -m eval.regression run kb-v1            # 在当前知识库上跑一遍，结果存为 kb-v1
    （合入一条知识更新）
    python -m eval.regression run kb-v2
    python -m eval.regression diff kb-v1 kb-v2     # 生成对比表

判断"变没变"不看措辞，看两样由代码确定的东西：行为类型，以及结论引用了哪些卡片。
用例在 eval/cases/regression.yaml，每条写明预期是 change 还是 same。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

import yaml

from core.guards.output import CITE
from core.kb.store import KB_DIR, ROOT, KnowledgeBase, kb_version, load_registry
from core.llm import OfflineLLM, OpenAICompatLLM
from core.runtime.engine import Engine, Inbound, load_config
from core.runtime.state import StateStore

CASES = ROOT / "eval" / "cases" / "regression.yaml"
OUT = ROOT / "eval" / "reports" / "regression"


def run(label: str, as_of: str, offline: bool = False, only: set[str] | None = None) -> Path:
    cards_dir = KB_DIR / "cards"
    if not any(cards_dir.rglob("*.md")):
        cards_dir = ROOT / "eval" / "gold_cards"
    cfg = load_config()
    today = date.fromisoformat(as_of)
    llm = OfflineLLM() if offline else OpenAICompatLLM(cfg[0]["models"])
    # 每次回归用独立的内存状态：不继承会话焦点，也不往正式的确认单里写东西
    eng = Engine(KnowledgeBase.load(cards_dir), load_registry(), llm, StateStore(), config=cfg,
                 clock=lambda: datetime.combine(today, datetime.now().time()),
                 trace_path=ROOT / "eval" / "results" / f"regression_{label}.jsonl")
    rows = []
    for case in yaml.safe_load(CASES.read_text(encoding="utf-8")):
        if only and case["id"] not in only:
            continue
        r = eng.handle(Inbound(case["user"], case["question"], session_key=f"reg:{case['id']}", can_wait=False))
        parts = [{"target": p.target, "behavior": p.decision.behavior.value, "confidence": p.confidence,
                  "conclusion_cards": sorted(e.card.id for e in p.decision.conclusion),
                  "fallback": p.used_fallback,
                  "text": CITE.sub("", p.answer.conclusion or "；".join(p.answer.gaps)).strip()} for p in r.parts]
        rows.append({**case, "kind": r.kind, "parts": parts, "message": r.message})
        print(f"{case['id']} {parts[0]['behavior'] if parts else r.kind:<26} {case['question']}")
    out = OUT / f"{label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"label": label, "kb_version": kb_version(), "config_hash": cfg[1], "as_of": as_of,
                               "cards": str(cards_dir.relative_to(ROOT)), "mode": "offline" if offline else "online",
                               "ran_at": datetime.now().isoformat(timespec="seconds"), "rows": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def _sig(row: dict) -> list:
    return [row["kind"]] + [[p["behavior"], p["conclusion_cards"]] for p in row["parts"]]


def _brief(row: dict) -> str:
    if not row["parts"]:
        return row["kind"]
    p = row["parts"][0]
    text = p["text"].replace("\n", " ").replace("|", "｜")
    return f"{p['behavior']}｜{'、'.join(p['conclusion_cards']) or '无结论卡'}<br>{text[:70]}"


def diff(a: str, b: str, all_same: bool = False) -> Path:
    A, B = (json.loads((OUT / f"{x}.json").read_text(encoding="utf-8")) for x in (a, b))
    rows_b = {r["id"]: r for r in B["rows"]}
    lines = [f"# 回归对比：{a} → {b}", "",
             f"- {a}：知识版本 `{A['kb_version']}`，{A['ran_at']}",
             f"- {b}：知识版本 `{B['kb_version']}`，{B['ran_at']}",
             f"- 配置哈希：`{A['config_hash']}` → `{B['config_hash']}`；当前日期按 {B['as_of']} 计；模式 {B['mode']}",
             "- 判断标准：行为类型与结论所引用的卡片集合是否一致（由代码比较，不看措辞）", "",
             f"| 用例 | 问题（提问人） | 预期 | {a} | {b} | 结果 |", "|---|---|---|---|---|---|"]
    ok = {"change": [0, 0], "same": [0, 0]}
    for ra in A["rows"]:
        rb = rows_b.get(ra["id"])
        if not rb:
            continue
        changed = _sig(ra) != _sig(rb)
        expect = "same" if all_same else ra["expect"]          # 回退验证：两边卡片相同，全部应不变
        passed = changed == (expect == "change")
        ok[expect][0] += passed
        ok[expect][1] += 1
        lines.append(f"| {ra['id']} | {ra['question']}（{ra['user']}） | {'应变' if expect == 'change' else '应不变'} "
                     f"| {_brief(ra)} | {_brief(rb)} | {'✅' if passed else '❌'} {'变' if changed else '不变'} |")
    lines += ["", f"**应变用例**：{ok['change'][0]}/{ok['change'][1]} 按预期变化。"
                  f"**应不变用例（更新隔离性）**：{ok['same'][0]}/{ok['same'][1]} 保持不变。"]
    out = OUT / f"{a}_vs_{b}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("label")
    r.add_argument("--as-of", default="2026-12-02")
    r.add_argument("--offline", action="store_true")
    r.add_argument("--only", default="")
    d = sub.add_parser("diff")
    d.add_argument("a")
    d.add_argument("b")
    d.add_argument("--all-same", action="store_true", help="两个版本的卡片相同（如回退验证），全部用例应不变")
    args = ap.parse_args()
    if args.cmd == "run":
        print("已保存", run(args.label, args.as_of, args.offline, set(filter(None, args.only.split(",")))))
    else:
        out = diff(args.a, args.b, args.all_same)
        print(out.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
