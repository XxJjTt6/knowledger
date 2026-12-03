"""接入流水线：原文 → 候选卡片 → 比对 → 变更提案 → 审核合入。对应方案 4.4。

分工原则：模型负责起草，代码负责把关，人负责盖章。

- 抽取（模型）：从一份材料里起草候选卡片。
- 把关（代码）：原文引句必须能在材料里找到；规则键格式与范围必须合法；群聊等 C 级来源一律降为待确认。
- 比对（代码为主）：先按规则键做确定性匹配——同键就是同一件事。只有"同键的两条结论是否相同"这一个
  问题交给模型判断。来源等级不低于旧卡且生效更晚 → 取代；否则 → 冲突，交给负责人裁定。
- 提案：像代码差异一样写清"新增哪张、哪张改成已被取代"。模型和流水线都不能直接改知识库。
- 合入：负责人通过后才写文件、提交 Git；提交信息带提案编号，知识版本就是提交号。
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import frontmatter

from core.kb.lint import lint
from core.kb.store import ROOT, KnowledgeBase, RawDoc, load_card
from core.llm import LLM, LLMError
from core.models import Card

PROMPTS = ROOT / "core" / "prompts"
AUTH_RANK = {"A": 0, "B": 1, "C": 2}
ID_PREFIX = {"general": "G"}
SPACE = re.compile(r"\s+")


@dataclass
class Candidate:
    title: str
    statement: str
    rule_key: str
    scope: str
    type: str = "rule"
    status_suggestion: str = "active"
    effective_from: date | None = None
    quote: str = ""
    loc: str = ""
    keywords: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)      # 把关环节发现的问题，展示给审核人


@dataclass
class Relation:
    kind: str                       # new | pending | duplicate | supersede | conflict
    reason: str
    existing: str | None = None     # 受影响的生效卡
    closes: list[str] = field(default_factory=list)     # 因此可以关闭的待确认卡


# ================= ③ 抽取 + 把关 =================

def _norm(s: str) -> str:
    return SPACE.sub("", s).replace("**", "").replace("“", '"').replace("”", '"')


def extract(doc: RawDoc, kb: KnowledgeBase, llm: LLM, registry: dict) -> tuple[list[Candidate], list[str]]:
    """返回（通过把关的候选, 被丢弃的原因）。"""
    meta = doc.meta
    keys = sorted(k for k in kb.by_key if k.split("/")[0] in (meta.get("project"), "general"))
    prompt = (PROMPTS / "extract.v1.md").read_text(encoding="utf-8") \
        .replace("{{meta}}", "\n".join(f"- {k}: {meta.get(k)}" for k in
                                       ("doc_id", "title", "project", "doc_type", "date", "author", "authority"))) \
        .replace("{{existing_keys}}", "\n".join(f"- {k}" for k in keys) or "（无）")
    raw = llm.json("extract", prompt, doc.text)
    out, dropped = [], []
    text = _norm(doc.text)
    projects = set(registry["projects"])
    for item in raw.get("cards") or []:
        try:
            ef = item.get("effective_from")
            c = Candidate(title=str(item["title"]).strip(), statement=str(item["statement"]).strip(),
                          rule_key="/".join(p.strip() for p in str(item["rule_key"]).split("/")),
                          scope=str(item.get("scope") or meta.get("project")).removeprefix("project:").strip(),
                          type=item.get("type") or "rule", status_suggestion=item.get("status_suggestion") or "pending",
                          effective_from=date.fromisoformat(ef) if ef else None,
                          quote=str(item.get("quote") or "").strip(), loc=str(item.get("loc") or "").strip(),
                          keywords=[str(x) for x in item.get("keywords") or []],
                          questions=[str(x) for x in item.get("questions") or []])
        except (KeyError, ValueError, TypeError) as e:
            dropped.append(f"字段不合法：{e!r}")
            continue
        # —— 把关：以下任何一条不满足都不进入提案 ——
        if not c.quote or _norm(c.quote) not in text:
            dropped.append(f"《{c.title}》原文引句在材料里找不到（疑似改写或编造）：{c.quote[:40]}")
            continue
        parts = c.rule_key.split("/")
        if len(parts) != 3 or not all(parts):
            dropped.append(f"《{c.title}》规则键格式不对：{c.rule_key}")
            continue
        if c.scope not in projects or parts[0] != c.scope:
            dropped.append(f"《{c.title}》范围不合法：scope={c.scope}，rule_key={c.rule_key}")
            continue
        if c.scope not in (meta.get("project"), "general"):
            dropped.append(f"《{c.title}》材料属于 {meta.get('project')}，不能产生 {c.scope} 的卡片（禁止隐式迁移）")
            continue
        # —— 把关：降级而不是丢弃 ——
        if meta.get("authority") == "C" and c.status_suggestion != "pending":
            c.status_suggestion = "pending"
            c.flags.append("来源为群聊或口头（C 级），已强制为待确认")
        if c.rule_key not in kb.by_key:
            c.flags.append("新的规则键，请确认不是已有主题的另一种叫法")
        out.append(c)
    return out, dropped


# ================= ④ 比对 =================

def compare(c: Candidate, kb: KnowledgeBase, doc: RawDoc, llm: LLM) -> Relation:
    same = kb.by_key.get(c.rule_key, [])
    live = sorted((x for x in same if x.status.value == "active"), key=lambda x: x.effective_from or date.min)
    pending = [x for x in same if x.status.value == "pending"]
    if c.status_suggestion == "pending":
        if any(_same_conclusion(c, p, llm) for p in pending):
            return Relation("duplicate", "已有内容相同的待确认卡")
        return Relation("pending", "待确认的变化：只作附注，不改变现行规则", existing=live[-1].id if live else None)
    for old in live:
        if _same_conclusion(c, old, llm):
            return Relation("duplicate", f"与生效卡 {old.id} 结论相同", existing=old.id)
    closes = [p.id for p in pending]
    if not live:
        return Relation("new", "知识库里没有同键的生效卡", closes=closes)
    old = live[-1]
    new_auth, new_from = doc.meta.get("authority", "B"), c.effective_from or _doc_date(doc)
    if AUTH_RANK[new_auth] <= AUTH_RANK[old.authority.value] and new_from >= (old.effective_from or date.min):
        return Relation("supersede", f"同键（{c.rule_key}）且结论不同；新来源等级 {new_auth} 不低于旧卡的 "
                        f"{old.authority.value}；生效日期 {new_from} 更晚", existing=old.id, closes=closes)
    return Relation("conflict", f"同键（{c.rule_key}）且结论不同，但新来源等级 {new_auth} 低于旧卡的 "
                    f"{old.authority.value} 或生效日期不更晚，无法自动判定谁取代谁", existing=old.id)


def _same_conclusion(c: Candidate, old: Card, llm: LLM) -> bool:
    if _norm(c.statement) == _norm(old.body):
        return True
    prompt = (PROMPTS / "compare.v1.md").read_text(encoding="utf-8") \
        .replace("{{existing}}", old.body.strip()).replace("{{candidate}}", c.statement)
    try:
        return llm.json("compare", prompt, "请判断").get("relation") == "same"
    except LLMError:
        return False            # 判断不了就当作"不同"，交给人看，宁可多一条提案


def _doc_date(doc: RawDoc) -> date:
    d = doc.meta.get("date")
    return d if isinstance(d, date) else date.fromisoformat(str(d))


# ================= ⑤ 提案 =================

def next_id(kb: KnowledgeBase, scope: str, taken: set[str]) -> str:
    prefix = f"KC-{ID_PREFIX.get(scope, scope.upper())}-"
    nums = [int(i[len(prefix):]) for i in set(kb.cards) | taken if i.startswith(prefix) and i[len(prefix):].isdigit()]
    return f"{prefix}{max(nums, default=0) + 1:03d}"


def propose(doc: RawDoc, kb: KnowledgeBase, llm: LLM, registry: dict, today: date) -> dict:
    """处理一份材料，返回 {proposals: [...], skipped: [...], dropped: [...]}。不写任何文件。"""
    cands, dropped = extract(doc, kb, llm, registry)
    proposals, skipped, taken = [], [], set()
    for c in cands:
        rel = compare(c, kb, doc, llm)
        if rel.kind == "duplicate":
            skipped.append(f"《{c.title}》{rel.reason}，不重复入库")
            continue
        cid = next_id(kb, c.scope, taken)
        taken.add(cid)
        active = rel.kind in ("new", "supersede")
        card = {
            "id": cid, "title": c.title, "rule_key": c.rule_key, "scope": c.scope, "type": c.type,
            "status": "active" if active else "pending",
            "effective_from": c.effective_from or (_doc_date(doc) if active else None), "effective_to": None,
            "recorded_at": today, "supersedes": rel.existing if rel.kind == "supersede" else None,
            "superseded_by": None, "overrides": None, "authority": doc.meta.get("authority", "B"),
            "owner": registry["projects"][c.scope]["owner"], "visibility": doc.meta.get("visibility", "team"),
            "sources": [{"doc": doc.doc_id, "loc": c.loc, "quote": c.quote}],
            "last_verified": today if active else None,
            "review_cycle_days": {"progress": 7, "case": 180, "term": 180}.get(c.type, 30),
            "questions": c.questions, "keywords": c.keywords, "body": c.statement,
        }
        updates = []
        if rel.kind == "supersede":
            updates.append({"id": rel.existing, "set": {
                "status": "superseded", "superseded_by": cid,
                "effective_to": card["effective_from"] - timedelta(days=1)}})
        if active:
            updates += [{"id": p, "set": {"status": "deprecated"}, "note": "待确认事项已由正式结论落实，关闭"}
                        for p in rel.closes]
        if rel.kind == "conflict":
            card["status"] = "pending"       # 冲突不自动生效：先作为待确认入库，由负责人裁定
            card["last_verified"] = None
            c.flags.append(f"与生效卡 {rel.existing} 冲突，需负责人裁定以谁为准")
        proposals.append({"kind": rel.kind, "doc": doc.doc_id, "doc_title": doc.meta.get("title", ""),
                          "title": c.title, "rule_key": c.rule_key, "target": [c.scope], "reason": rel.reason,
                          "flags": c.flags, "card": card, "updates": updates, "by": "ingest"})
    return {"proposals": proposals, "skipped": skipped, "dropped": dropped}


def render_diff(p: dict, kb: KnowledgeBase) -> str:
    """把一条提案写成审核人 30 秒能看完的差异。"""
    c = p["card"]
    kind = {"new": "新增", "pending": "新增（待确认）", "supersede": "取代", "conflict": "冲突，待裁定"}[p["kind"]]
    state = "生效" if c["status"] == "active" else "待确认"
    since = f"，自 {c['effective_from']} 起" if c.get("effective_from") else ""
    lines = [f"{p.get('pid', '提案')}［{kind}］来源 {p['doc']}《{p['doc_title']}》（{c['authority']} 级）",
             f"+ {c['id']}  {c['rule_key']}  {state}{since}",
             f"+   {c['body']}",
             f"+   原文（{c['sources'][0]['loc']}）：{c['sources'][0]['quote']}"]
    for u in p["updates"]:
        old = kb.cards.get(u["id"])
        for k, v in u["set"].items():
            before = getattr(old, k, None) if old else None
            before = getattr(before, "value", before)
            lines.append(f"~ {u['id']}  {k}: {before} → {v}" + (f"（{u['note']}）" if u.get("note") else ""))
    lines.append(f"理由：{p['reason']}")
    lines += [f"提醒：{f}" for f in p.get("flags", [])]
    return "\n".join(lines)


# ================= ⑥⑦ 审核通过 → 写入 → 提交 =================

def dump_card(card: Card) -> str:
    meta = card.model_dump(mode="json", exclude={"body"})
    meta["scope"] = meta["scope"][0] if len(meta["scope"]) == 1 else meta["scope"]
    meta["sources"] = [{k: v for k, v in s.items() if v not in (None, "")} for s in meta["sources"]]
    for k in ("effective_from", "effective_to", "recorded_at", "last_verified"):
        if meta.get(k):
            meta[k] = date.fromisoformat(meta[k])
    return frontmatter.dumps(frontmatter.Post(card.body, **meta), sort_keys=False) + "\n"


def _path_of(cards_dir: Path, card_id: str) -> Path:
    hits = list(cards_dir.rglob(f"{card_id}.md"))
    if len(hits) != 1:
        raise FileNotFoundError(f"找不到卡片文件 {card_id}")
    return hits[0]


def apply(p: dict, cards_dir: Path, today: date) -> list[Path]:
    """把一条已通过的提案写进卡片目录。写完做一次体检，出现新的错误就整体撤销。"""
    before = {i.code + i.card_id for i in lint(KnowledgeBase.load(cards_dir), today) if i.level == "error"}
    backup: dict[Path, str | None] = {}
    try:
        new = Card(**{k: _date(k, v) for k, v in p["card"].items()})        # 再过一遍数据模型的校验
        path = cards_dir / new.scope[0] / f"{new.id}.md"
        if path.exists():
            raise FileExistsError(f"{new.id} 已存在（提案可能已过期，请重新同步）")
        backup[path] = None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump_card(new), encoding="utf-8", newline="\n")
        for u in p["updates"]:
            op = _path_of(cards_dir, u["id"])
            backup[op] = op.read_text(encoding="utf-8")
            old = load_card(op)
            data = old.model_dump(mode="json")
            data.update({k: (str(v) if isinstance(v, date) else v) for k, v in u["set"].items()})
            op.write_text(dump_card(Card(**data)), encoding="utf-8", newline="\n")
        after = [i for i in lint(KnowledgeBase.load(cards_dir), today) if i.level == "error"
                 and i.code + i.card_id not in before]
        if after:
            raise ValueError("合入后体检出现新的错误：" + "；".join(str(i) for i in after))
    except Exception:
        for path, content in backup.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(content, encoding="utf-8", newline="\n")
        raise
    return list(backup)


def _date(k: str, v):
    if k in ("effective_from", "effective_to", "recorded_at", "last_verified") and isinstance(v, str):
        return date.fromisoformat(v)
    return v


def git_commit(paths: list[Path], message: str, tag: str | None = None, root: Path = ROOT) -> str:
    run = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
    run("add", "--", *[str(p) for p in paths])
    run("commit", "-q", "-m", message)
    if tag:
        run("tag", "-f", tag)
    return run("describe", "--tags", "--always", "--match", "kb-v*")


