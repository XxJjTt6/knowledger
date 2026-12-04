"""一次跑通"接入—问答—反馈—更新—回归"闭环，并把全过程写成运行记录。

    python tools/loop_demo.py            # 需要 .env 里的模型密钥

为了不改动正式仓库，脚本先把仓库克隆到临时目录，在副本里：
  0. 卡片目录回到 kb-v1，原文层撤下 P3-08（还原"新纪要到来之前"的状态），并跑一遍回归作为基线
  1. 问答：橙果运营问"敏感词库现在用哪个版本"
  2. 反馈：提问人点"内容过期了"和"找负责人"（与飞书按钮回调调用同一组状态接口），负责人收到确认单
  3. 更新：负责人带来新纪要 P3-08 → 接入流水线抽取、把关、比对 → 提案 → 负责人审核通过 → Git 提交
  4. 问答：同一个人再问一次
  5. 回归：10 道回归题在更新后再跑一遍，与基线对比
记录写到正式仓库的 docs/证据/闭环演示/。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve()
QUESTION = "橙果敏感词库现在用的是哪个版本？"
ASKER = "u_sunyue"           # 橙果运营
OWNER_REVIEWER = "u_lixiang"  # 橙果负责人
AS_OF = "2026-12-02"
NEW_DOC = "kb/incoming/P3-08_敏感词库安全评审纪要.md"


def driver() -> int:
    repo = HERE.parents[1]
    out_dir = repo / "docs" / "证据" / "闭环演示"
    tmp = Path(tempfile.mkdtemp(prefix="knowledger_loop_"))
    clone = tmp / "knowledger"
    # 关掉换行符转换：副本里的文件与仓库逐字节一致，配置哈希才与正式版本相同
    subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", str(repo), str(clone)], check=True)
    for t in ("kb-v1", "kb-v2", "h2-frozen"):
        subprocess.run(["git", "fetch", "-q", "origin", f"refs/tags/{t}:refs/tags/{t}"], cwd=clone, check=False)
    shutil.copyfile(repo / ".env", clone / ".env")                       # 密钥只复制到临时副本，不提交
    shutil.copyfile(HERE, clone / "tools" / "loop_demo.py")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    rc = subprocess.run([sys.executable, "-X", "utf8", "tools/loop_demo.py", "--inside"], cwd=clone, env=env).returncode
    if rc == 0:
        out_dir.mkdir(parents=True, exist_ok=True)
        for f in (clone / "demo_out").iterdir():
            shutil.copyfile(f, out_dir / f.name)
        print("运行记录已写入", out_dir)
    shutil.rmtree(tmp, ignore_errors=True)
    return rc


def inside() -> int:
    sys.path.insert(0, str(Path.cwd()))
    from adapters.render_text import render
    from core.kb.store import KB_DIR, ROOT, KnowledgeBase, kb_version, load_registry
    from core.llm import OpenAICompatLLM, load_env
    from core.runtime.engine import Engine, Inbound, load_config
    from core.runtime.state import StateStore

    load_env()
    out = ROOT / "demo_out"
    out.mkdir(exist_ok=True)
    py = [sys.executable, "-X", "utf8"]
    git = lambda *a: subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout.strip()
    log: list[str] = []
    summary: list[tuple[str, str, str]] = []

    def sh(title: str, *args: str) -> str:
        r = subprocess.run([*py, *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        text = (r.stdout + (("\n" + r.stderr) if r.returncode else "")).strip()
        text = text.replace(str(ROOT) + os.sep, "").replace(str(ROOT), ".")      # 不在记录里留临时目录的绝对路径
        log.extend([f"`$ python {' '.join(args)}`", "", "```", text, "```", ""])
        if r.returncode:
            raise SystemExit(f"{title} 失败：{text[-500:]}")
        return text

    cfg = load_config()
    registry = load_registry()
    store = StateStore(ROOT / "runs" / "state.sqlite")
    today = date.fromisoformat(AS_OF)
    traces = out / "闭环演示_运行记录.jsonl"

    def engine() -> Engine:
        kb = KnowledgeBase.load(KB_DIR / "cards")
        return Engine(kb, registry, OpenAICompatLLM(cfg[0]["models"]), store, config=cfg,
                      clock=lambda: datetime.combine(today, datetime.now().time()), trace_path=traces)

    def ask(step: str) -> dict:
        eng = engine()
        r = eng.handle(Inbound(ASKER, QUESTION, session_key=f"demo:{step}", can_wait=False))
        p = r.parts[0] if r.parts else None
        info = {"run_id": r.run_id, "kind": r.kind, "kb_version": eng.kb_ver, "cards": len(eng.kb.cards),
                "behavior": p.decision.behavior.value if p else r.kind,
                "conclusion_cards": sorted(e.card.id for e in p.decision.conclusion) if p else [],
                "confirmation": p.confirmation if p else None, "target": p.target if p else []}
        log.extend([f"提问人 `{ASKER}`（橙果运营）：**{QUESTION}**", "",
                    f"运行 `{info['run_id']}`｜知识版本 {info['kb_version']}（{info['cards']} 张卡）｜"
                    f"行为 {info['behavior']}｜结论引用 {', '.join(info['conclusion_cards']) or '无'}"
                    + (f"｜确认单 {info['confirmation']}" if info["confirmation"] else ""), "",
                    "```", render(r), "```", ""])
        return info

    started = datetime.now().isoformat(timespec="seconds")
    log += ["# 闭环演示记录：接入—问答—反馈—更新—回归", "",
            f"- 运行时间：{started}；\"今天\"按 {AS_OF} 计",
            f"- 模型：答题与抽取 {os.environ.get(cfg[0]['models']['answer']['env'])}，"
            f"路由、充分性与比对 {os.environ.get(cfg[0]['models']['router']['env'])}",
            f"- Harness 配置 `{cfg[1]}`（{cfg[0].get('harness_version')}）",
            "- 在仓库的临时副本中运行（`tools/loop_demo.py`），不改动正式知识库；以下输出均为程序原样输出，未经编辑。", ""]

    # ---------- 0. 准备与基线 ----------
    log += ["## 0　准备：回到新纪要到来之前的状态", ""]
    sh("回退", "-m", "ingest.cli", "rollback", "kb-v1", "--by", "u_linxia")
    raw = ROOT / "kb" / "raw" / "p3" / Path(NEW_DOC).name
    if raw.exists():
        raw.unlink()
        git("add", "-A", "kb/raw")
        git("commit", "-q", "-m", "demo: 原文层撤下 P3-08，还原新纪要到来之前的状态")
    log += [f"卡片目录已恢复为 kb-v1（{len(list((KB_DIR / 'cards').rglob('*.md')))} 张卡）；原文层中没有 P3-08。", "",
            "更新前先跑一遍 10 道回归题，作为基线：", ""]
    sh("基线回归", "-m", "eval.regression", "run", "demo-before", "--as-of", AS_OF)

    # ---------- 1. 问答 ----------
    log += ["## 1　问答（更新前）", ""]
    before = ask("before")
    summary.append(("问答（更新前）", before["run_id"], f"{before['behavior']}；结论引用 {', '.join(before['conclusion_cards'])}"))

    # ---------- 2. 反馈 ----------
    log += ["## 2　反馈", "",
            "提问人在回答卡上先点\"内容过期了\"，再点\"找负责人\"。下面两步调用的是飞书按钮回调所用的同一组状态接口"
            "（`adapters/feishu_channel.py` 的 `_act_feedback`）：", ""]
    run = store.load_run(before["run_id"])
    meta = {"question": run.question if run else QUESTION, "target": before["target"], "behavior": before["behavior"]}
    f1 = store.add_feedback(before["run_id"], ASKER, "stale", meta)
    owner_uid, owner_name = engine()._owner(before["target"])
    cid, _ = store.open_confirmation(f"feedback|{before['run_id']}", {
        "question": meta["question"], "asker": ASKER, "watchers": [ASKER], "owner": owner_uid,
        "target": before["target"], "basis": ["提问人在回答卡片上点了'内容过期了'与'找负责人'"], "run_id": before["run_id"]})
    fb = [x for x in store.feedbacks() if x["run_id"] == before["run_id"]]
    conf = [c for c in store.confirmations() if c.get("run_id") == before["run_id"] or c.get("cid") == cid]
    log += ["反馈表：", "", "```", json.dumps(fb, ensure_ascii=False, indent=1), "```", "",
            f"确认单（发给 {owner_name} `{owner_uid}`）：", "", "```", json.dumps(conf, ensure_ascii=False, indent=1), "```", ""]
    summary.append(("反馈", f1, f"\"内容过期了\"写入反馈表；确认单 {cid} 发给 {owner_name}"))

    # ---------- 3. 更新 ----------
    log += ["## 3　更新", "", f"{owner_name}处理确认单：带来 11-28 的安全评审纪要（P3-08），走接入流水线。", "",
            "**抽取 → 把关 → 比对 → 生成提案**（真实模型抽取；知识库此时未改动）：", ""]
    sync_out = sh("接入", "-m", "ingest.cli", "sync", NEW_DOC)
    pids = [ln.split("｜")[0].strip() for ln in sh("提案列表", "-m", "ingest.cli", "list").splitlines()
            if ln.startswith("PR-") and "pending_review" in ln]
    log += [f"**负责人审核**（只有项目负责人、知识管理员或团队负责人有权通过）：", ""]
    for pid in pids:
        sh("审核", "-m", "ingest.cli", "approve", pid, "--by", OWNER_REVIEWER, "--tag", "kb-v2-demo")
    log += ["Git 记录（副本）：", "", "```", git("log", "--oneline", "-4"), "```", ""]
    summary.append(("更新", ", ".join(pids) or "无", f"负责人 {OWNER_REVIEWER} 审核通过并提交；知识版本 {kb_version()}"))

    # ---------- 4. 问答 ----------
    log += ["## 4　问答（更新后）", ""]
    after = ask("after")
    summary.append(("问答（更新后）", after["run_id"], f"{after['behavior']}；结论引用 {', '.join(after['conclusion_cards'])}"))

    # ---------- 5. 回归 ----------
    log += ["## 5　回归", "", "同样 10 道回归题在更新后再跑一遍，与基线逐题对比（比较行为类型与结论引用的卡片，不比较措辞）：", ""]
    sh("更新后回归", "-m", "eval.regression", "run", "demo-after", "--as-of", AS_OF)
    sh("对比", "-m", "eval.regression", "diff", "demo-before", "demo-after")
    reports = ROOT / "eval" / "reports" / "regression"
    diff_md = next((p for p in sorted(reports.glob("*demo-before*demo-after*.md"))), None)
    if diff_md:
        shutil.copyfile(diff_md, out / "闭环演示_回归对比.md")
    for lab in ("demo-before", "demo-after"):
        if (reports / f"{lab}.json").exists():
            shutil.copyfile(reports / f"{lab}.json", out / f"闭环演示_回归_{lab}.json")
    summary.append(("回归", "10 题", f"见对比表（{diff_md.name if diff_md else '未生成'}）"))

    head = ["## 一览", "", "| 环节 | 编号 | 结果 |", "|---|---|---|"] + [f"| {a} | `{b}` | {c} |" for a, b, c in summary] + [""]
    i = log.index("## 0　准备：回到新纪要到来之前的状态")
    log[i:i] = head
    (out / "闭环演示记录.md").write_text("\n".join(log) + "\n", encoding="utf-8")
    print("\n".join(head))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(inside() if "--inside" in sys.argv else driver())
