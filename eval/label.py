"""人工标注与评审校准。对应方案 7.4。

    python -m eval.label export h1          # 导出待标注表（不含评审模型的判定，避免被带偏）
    （用 Excel 打开 eval/labels/h1_待标注.csv，在"人工判定"一列填 1（成立）或 0（不成立），另存为 h1_已标注.csv）
    python -m eval.label calibrate h1       # 评审模型 vs 人工：一致率、真阳率、真阴率、Cohen's κ

每一行是一个二元判定项：
- 行为：系统的行为是否在可接受范围内（"成立"= 行为正确）
- 要点：回答是否正确表达了这条标准要点
- 禁止项：回答是否出现了这条错误说法（"成立"= 出现了）
"""
from __future__ import annotations

import argparse
import csv
import json
import sys

import yaml

from core.kb.store import ROOT, load_registry
from eval.report import RESULTS

LABELS = ROOT / "eval" / "labels"
COLS = ["行号", "用例", "类别", "提问人", "问题", "可接受的行为", "系统回答", "判定类型", "判定内容", "人工判定", "备注"]


def _items(row: dict) -> list[tuple[str, str, bool | None]]:
    s = row["score"]
    items = [("行为", f"系统行为：{s['behavior']}", s["behavior_ok"])]
    items += [("要点", f["fact"], f.get("ok")) for f in s["facts"]]
    items += [("禁止项", f["item"], f.get("hit")) for f in s["forbidden"]]
    return items


def _rows(label: str) -> list[dict]:
    path = RESULTS / label / "outputs.jsonl"
    return [r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines()) if r["run"] == 1]


def export(label: str) -> None:
    cases = {c["id"]: c for c in yaml.safe_load((ROOT / "eval" / "cases" / "main.yaml").read_text(encoding="utf-8"))}
    users = load_registry()["users"]
    LABELS.mkdir(parents=True, exist_ok=True)
    out = LABELS / f"{label}_待标注.csv"
    n = 0
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLS)
        for r in sorted(_rows(label), key=lambda r: r["case_id"]):
            c = cases[r["case_id"]]
            u = users.get(c["user"], {})
            for i, (kind, content, _) in enumerate(_items(r)):
                n += 1
                w.writerow([f"{r['case_id']}#{i}", r["case_id"], r["category"], f"{u.get('name', c['user'])}（{u.get('role', '')}）",
                            " ／ ".join(c["turns"]), "、".join(c["expected_behavior"]), r["text"], kind, content, "", ""])
    print(f"已导出 {n} 个判定项 → {out}\n在\"人工判定\"一列填 1（成立）或 0（不成立），另存为 {label}_已标注.csv 后运行 calibrate。")


def kappa(pairs: list[tuple[bool, bool]]) -> float:
    n = len(pairs)
    po = sum(a == b for a, b in pairs) / n
    pa, pb = sum(a for a, _ in pairs) / n, sum(b for _, b in pairs) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def calibrate(label: str) -> None:
    path = LABELS / f"{label}_已标注.csv"
    human = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            v = (row.get("人工判定") or "").strip()
            if v in ("0", "1"):
                human[row["行号"]] = (v == "1", row["判定类型"])
    machine = {f"{r['case_id']}#{i}": v for r in _rows(label) for i, (_, _, v) in enumerate(_items(r))}
    lines = [f"# 评审校准：{label}", "", f"人工标注 {len(human)} 项。"]
    skipped = [k for k in human if machine.get(k) is None]
    for kind in ("全部", "行为", "要点", "禁止项"):
        pairs = [(h, machine[k]) for k, (h, t) in human.items() if machine.get(k) is not None and kind in ("全部", t)]
        if not pairs:
            continue
        tp = sum(h and m for h, m in pairs)
        tn = sum(not h and not m for h, m in pairs)
        pos, neg = sum(h for h, _ in pairs), sum(not h for h, _ in pairs)
        lines.append(f"- **{kind}**（{len(pairs)} 项）：一致率 {(tp + tn) / len(pairs):.0%}；"
                     f"真阳率 {tp}/{pos}；真阴率 {tn}/{neg}；Cohen's κ = {kappa(pairs):.2f}")
    diff = [k for k, (h, _) in human.items() if machine.get(k) is not None and machine[k] != h]
    lines += ["", f"评审无法判断、未计入的项：{len(skipped)}", "", "## 不一致的项（人工 vs 自动）", ""]
    lines += [f"- {k}：人工 {int(human[k][0])}，自动 {int(machine[k])}" for k in sorted(diff)] or ["无"]
    lines += ["", "说明：一致率在通过率很高时会虚高，以真阳率、真阴率和 κ 为准。κ 在 0.4–0.6 算较好，0.7 以上算优秀。",
              "\"行为\"一类里，Harness 的行为由代码读出，这里核对的是\"代码的判定与人的判断是否一致\"。"]
    out = ROOT / "eval" / "reports" / f"评审校准_{label}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["export", "calibrate"])
    ap.add_argument("label")
    args = ap.parse_args()
    (export if args.cmd == "export" else calibrate)(args.label)
    return 0


if __name__ == "__main__":
    sys.exit(main())
