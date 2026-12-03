"""接入流水线的命令行。

    python -m ingest.cli init                         # 用审核过的卡片集建立 kb-v1
    python -m ingest.cli sync kb/incoming/某文档.md    # 登记一份新材料 → 抽取 → 比对 → 生成提案（不改知识库）
    python -m ingest.cli list                         # 查看提案
    python -m ingest.cli approve PR-001 --by u_lixiang --tag kb-v2    # 负责人通过 → 写入 → 提交 → 新的知识版本
    python -m ingest.cli reject PR-001 --by u_lixiang --reason "..."
    python -m ingest.cli rollback kb-v1 --by u_linxia  # 把卡片恢复成某个知识版本（新提交，不改写历史）
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import date
from pathlib import Path

import frontmatter

from core.kb.store import KB_DIR, ROOT, KnowledgeBase, RawDoc, load_registry
from core.llm import OpenAICompatLLM
from core.runtime.engine import load_config
from core.runtime.state import StateStore
from ingest import pipeline

CARDS = KB_DIR / "cards"


def _store() -> StateStore:
    return StateStore(ROOT / "runs" / "state.sqlite")


def cmd_init(args) -> int:
    if any(CARDS.rglob("*.md")):
        print("kb/cards 已有卡片，不重复初始化。")
        return 1
    src = ROOT / "eval" / "gold_cards"
    for f in sorted(src.rglob("*.md")):
        dst = CARDS / f.relative_to(src)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, dst)
    n = len(list(CARDS.rglob("*.md")))
    ver = pipeline.git_commit([CARDS], f"kb-v1：首批 {n} 张卡片入库（审核后的卡片集）", tag="kb-v1")
    print(f"已建立知识库：{n} 张卡片，知识版本 {ver}")
    return 0


def cmd_sync(args) -> int:
    path = Path(args.path).resolve()
    post = frontmatter.load(path)
    doc = RawDoc(post.metadata["doc_id"], path, dict(post.metadata), post.content)
    store, registry = _store(), load_registry()
    if any(p.get("doc") == doc.doc_id and p["status"] == "pending_review" for p in store.proposals()):
        print(f"{doc.doc_id} 已有待审核的提案，先处理完再同步。用 list 查看。")
        return 1
    kb = KnowledgeBase.load(CARDS)
    llm = OpenAICompatLLM(load_config()[0]["models"])
    out = pipeline.propose(doc, kb, llm, registry, date.fromisoformat(args.as_of))
    registered = None
    if KB_DIR / "incoming" in path.parents:                    # ① 登记：新材料进入原文层
        registered = KB_DIR / "raw" / str(doc.meta["project"]) / path.name
        shutil.copyfile(path, registered)
    print(f"材料：{doc.doc_id}《{doc.meta.get('title')}》｜{doc.meta.get('authority')} 级｜{doc.meta.get('date')}")
    for p in out["proposals"]:
        p["registered"] = str(registered.relative_to(ROOT)) if registered else None
        p["pid"] = store.add_proposal(p)
        store.set_proposal(p["pid"], "pending_review", {"pid": p["pid"]})
        print("\n" + pipeline.render_diff(p, kb))
    for label, items in (("未入库（重复）", out["skipped"]), ("被把关环节丢弃", out["dropped"])):
        for s in items:
            print(f"\n{label}：{s}")
    calls = llm.calls
    print(f"\n共 {len(out['proposals'])} 条提案，待负责人审核。模型调用 {len(calls)} 次，"
          f"{sum(c.prompt_tokens + c.completion_tokens for c in calls)} tokens。知识库未改动。")
    return 0


def cmd_list(args) -> int:
    kb = KnowledgeBase.load(CARDS)
    for p in _store().proposals():
        if p.get("by") != "ingest":
            print(f"{p['pid']}［群聊沉淀］{p['status']}｜{p.get('text', '')[:50]}")
            continue
        print(f"{p['pid']}｜{p['status']}｜{p.get('kb_version', '')}")
        if args.diff or p["status"] == "pending_review":
            print(pipeline.render_diff(p, kb) + "\n")
    return 0


def _reviewer_ok(p: dict, by: str, registry: dict) -> bool:
    owners = {registry["projects"][t]["owner"] for t in p.get("target", []) if t in registry["projects"]}
    return by in owners | {registry["team"]["knowledge_admin"], registry["team"]["general_owner"]}


def cmd_approve(args) -> int:
    store, registry = _store(), load_registry()
    p = store.get_proposal(args.pid)
    if not p or p["status"] != "pending_review" or p.get("by") != "ingest":
        print("没有这条待审核的接入提案。")
        return 1
    if not _reviewer_ok(p, args.by, registry):
        print(f"{args.by} 不是该项目的知识负责人，无权审核。")
        return 1
    today = date.fromisoformat(args.as_of)
    changed = pipeline.apply(p, CARDS, today)
    paths = changed + ([ROOT / p["registered"]] if p.get("registered") else [])
    msg = f"kb: {p['pid']} {p['kind']} {p['card']['id']}｜{p['title']}（来源 {p['doc']}，审核 {args.by}）"
    ver = pipeline.git_commit(paths, msg, tag=args.tag)
    store.set_proposal(args.pid, "approved", {"reviewed_by": args.by, "kb_version": ver})
    print(f"{args.pid} 已通过并合入。改动文件 {len(changed)} 个，知识版本 {ver}")
    return 0


def cmd_reject(args) -> int:
    store = _store()
    p = store.get_proposal(args.pid)
    if not p or p["status"] != "pending_review":
        print("没有这条待审核的提案。")
        return 1
    if not _reviewer_ok(p, args.by, load_registry()):
        print(f"{args.by} 不是该项目的知识负责人，无权审核。")
        return 1
    store.set_proposal(args.pid, "rejected", {"reviewed_by": args.by, "review_note": args.reason})
    print(f"{args.pid} 已驳回。知识库未改动。")
    return 0


def cmd_rollback(args) -> int:
    """把卡片目录恢复成某个知识版本的样子，作为一次新的提交（历史不改写，随时可以再恢复回来）。"""
    import subprocess
    git = lambda *a: subprocess.run(["git", *a], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()
    rel = str(CARDS.relative_to(ROOT)).replace("\\", "/")
    if git("status", "--porcelain", "--", rel):
        print("kb/cards 有未提交的改动，先处理完再回退。")
        return 1
    git("rm", "-r", "-q", "--", rel)                 # 先清空，再取出目标版本，这样目标版本之后新增的卡片也会消失
    git("checkout", args.version, "--", rel)
    if not git("status", "--porcelain", "--", rel):
        print(f"卡片目录已经与 {args.version} 一致，无需回退。")
        return 0
    git("commit", "-q", "-m", f"kb: 卡片目录恢复为 {args.version}（操作人 {args.by}）")
    print(f"已恢复为 {args.version} 的卡片。当前提交 {git('rev-parse', '--short', 'HEAD')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="ingest")
    ap.add_argument("--as-of", default="2026-12-02")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(fn=cmd_init)
    s = sub.add_parser("sync")
    s.add_argument("path")
    s.set_defaults(fn=cmd_sync)
    s = sub.add_parser("list")
    s.add_argument("--diff", action="store_true")
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("approve")
    s.add_argument("pid")
    s.add_argument("--by", required=True)
    s.add_argument("--tag")
    s.set_defaults(fn=cmd_approve)
    s = sub.add_parser("reject")
    s.add_argument("pid")
    s.add_argument("--by", required=True)
    s.add_argument("--reason", default="")
    s.set_defaults(fn=cmd_reject)
    s = sub.add_parser("rollback")
    s.add_argument("version", help="知识版本标签或提交号，如 kb-v1")
    s.add_argument("--by", required=True)
    s.set_defaults(fn=cmd_rollback)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
