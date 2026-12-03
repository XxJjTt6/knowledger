"""批量测评：把用例集在一个系统上跑若干遍，并逐条判定。

    python -m eval.run H1 --label h1 --runs 3            # Harness，同题 3 遍（用于 pass^3）
    python -m eval.run B1 --label b1                     # 基线：全部材料塞进上下文
    python -m eval.run B0 --label b0                     # 基线：裸模型
    python -m eval.run H1 --label h1-v2 --kb v2          # 在 kb-v2 上跑，should_change 的题按新标准判
    python -m eval.run H1 --label smoke --only N-001,X-002 --no-judge
    python -m eval.run H1 --label h1 --rescore           # 不重新作答，只按当前用例与判定规则重新判分（改了标准答案之后用）

知识版本：--kb v1 用 eval/gold_cards（即 kb-v1 的卡片），基线材料不含之后才接入的文档；--kb v2 用 kb/cards。
结果逐条追加到 eval/results/<label>/outputs.jsonl；中断后重跑同一命令会跳过已完成的（题, 遍数）。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path

import yaml

from core.kb.store import KB_DIR, ROOT, KnowledgeBase, kb_version, load_registry
from core.runtime.engine import load_config
from eval.judge import Judge, score
from eval.systems import Baseline, Harness, incoming_doc_ids

CASES = ROOT / "eval" / "cases" / "main.yaml"
RESULTS = ROOT / "eval" / "results"


def load_cases(path: Path = CASES, split: str = "all", only: set[str] | None = None) -> list[dict]:
    cases = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [c for c in cases if (split == "all" or c["split"] == split) and (not only or c["id"] in only)]


def rescore(out_path: Path, cases: dict[str, dict], registry: dict) -> int:
    """回答原样保留，只重新判分。系统、知识版本沿用该批结果自己的 meta.json，不看命令行参数。"""
    meta = json.loads((out_path.parent / "meta.json").read_text(encoding="utf-8"))
    rows = [json.loads(x) for x in out_path.read_text(encoding="utf-8").splitlines()]
    judge, lock, changed = Judge(), threading.Lock(), []

    def work(row: dict) -> dict:
        old = (row.get("score") or {}).get("passed")
        out = {k: v for k, v in row.items() if k != "score"}
        new = {**out, "score": score(cases[row["case_id"]], out, judge, meta["kb"], registry)}
        if new["score"]["passed"] != old:
            with lock:
                changed.append(f"{row['case_id']}#{row['run']} {'✓' if old else '✗'}→{'✓' if new['score']['passed'] else '✗'}")
        return new

    with ThreadPoolExecutor(max_workers=4) as pool:
        new_rows = list(pool.map(work, rows))
    backup = out_path.with_name("outputs.before-rescore.jsonl")
    if not backup.exists():                        # 只保留最初那一版判定
        backup.write_text(out_path.read_text(encoding="utf-8"), encoding="utf-8")
    out_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in new_rows), encoding="utf-8")
    meta["rescored_at"] = datetime.now().isoformat(timespec="seconds")
    (out_path.parent / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"重新判分 {len(new_rows)} 条｜通过 {sum(bool(r['score']['passed']) for r in new_rows)}｜"
          f"判定有变化 {len(changed)} 条：{'、'.join(sorted(changed)) or '无'}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("system", help="B0 | B1 | H1 | H2 …（H 开头的都是 Harness，名字只是标签）")
    ap.add_argument("--label", required=True)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--split", default="all", choices=["all", "dev", "test"])
    ap.add_argument("--kb", default="v1", choices=["v1", "v2"])
    ap.add_argument("--as-of", default="2026-12-02")
    ap.add_argument("--only", default="")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--rescore", action="store_true", help="只重新判分：保留已有回答，旧判定另存为 outputs.before-rescore.jsonl")
    ap.add_argument("--cases", default=str(CASES))
    args = ap.parse_args()

    registry, today = load_registry(), date.fromisoformat(args.as_of)
    cases = load_cases(Path(args.cases), args.split, set(filter(None, args.only.split(","))))
    out_dir = RESULTS / args.label
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "outputs.jsonl"
    done = set()
    if out_path.exists():
        done = {(r["case_id"], r["run"]) for r in map(json.loads, out_path.read_text(encoding="utf-8").splitlines())}

    if args.rescore:
        return rescore(out_path, {c["id"]: c for c in load_cases(Path(args.cases))}, registry)

    cfg = load_config()
    kb_label = "kb-v1" if args.kb == "v1" else kb_version()
    if args.system.upper().startswith("H"):
        cards_dir = ROOT / "eval" / "gold_cards" if args.kb == "v1" else KB_DIR / "cards"
        system = Harness(KnowledgeBase.load(cards_dir), registry, cfg, today, name=args.system,
                         trace_path=out_dir / "traces.jsonl", kb_label=kb_label)
        desc = f"卡片 {cards_dir.relative_to(ROOT)}"
    else:
        system = Baseline(args.system.upper(), registry, today,
                          exclude_docs=incoming_doc_ids() if args.kb == "v1" else None)
        desc = f"材料 {len(system.corpus)} 字"
    judge = None if args.no_judge else Judge()
    (out_dir / "meta.json").write_text(json.dumps({
        "label": args.label, "system": args.system, "kb": args.kb, "kb_version": kb_label, "as_of": args.as_of,
        "config_hash": cfg[1], "runs": args.runs, "split": args.split, "cases": len(cases),
        "answer_model": __import__("os").environ.get("LLM_MODEL_ANSWER"), "judge_model": judge.model if judge else None,
        "started_at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=1), encoding="utf-8")

    todo = [(c, r) for r in range(1, args.runs + 1) for c in cases if (c["id"], r) not in done]
    print(f"{args.system}｜{desc}｜{len(cases)} 题 × {args.runs} 遍，待跑 {len(todo)}｜评审 {'关' if not judge else judge.model}")
    lock, n_pass = threading.Lock(), 0

    def work(case: dict, run: int) -> dict:
        try:
            out = system.answer(case, run).to_dict()
        except Exception as e:                      # 单题失败不影响整批
            out = {"case_id": case["id"], "system": args.system, "run": run, "behavior": "error", "text": "",
                   "citations": [], "tokens": 0, "ms": 0, "llm_calls": 0, "fallback": False, "error": repr(e)[:300]}
        row = {**out, "category": case["category"], "split": case["split"]}
        if judge:
            row["score"] = score(case, out, judge, args.kb, registry)
        return row

    with ThreadPoolExecutor(max_workers=args.workers) as pool, out_path.open("a", encoding="utf-8") as f:
        for i, fut in enumerate(as_completed([pool.submit(work, c, r) for c, r in todo]), 1):
            row = fut.result()
            with lock:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
            sc = row.get("score") or {}
            n_pass += bool(sc.get("passed"))
            mark = "" if not judge else ("✓" if sc.get("passed") else "✗")
            print(f"[{i}/{len(todo)}] {row['case_id']}#{row['run']} {mark} {sc.get('behavior', row['behavior'])}"
                  f"｜{row['ms'] / 1000:.0f}s" + (f"｜出错 {row['error'][:60]}" if row.get("error") else ""))
    if judge:
        print(f"通过 {n_pass}/{len(todo)}｜评审调用 {judge.calls} 次，{judge.tokens} tokens")
    print("结果：", out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
