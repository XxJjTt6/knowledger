"""知识库的加载与按范围读取。知识文件是唯一事实源，这里的内存结构随时可重建。"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import frontmatter
import yaml

from core.models import GENERAL, Card, ScopeSnapshot, State

ROOT = Path(__file__).resolve().parents[2]
KB_DIR = ROOT / "kb"


@dataclass(frozen=True)
class RawDoc:
    doc_id: str
    path: Path
    meta: dict
    text: str


def load_raw_docs(raw_dir: Path | None = None) -> dict[str, RawDoc]:
    """加载原文层。文档编号重复时报错。"""
    raw_dir = raw_dir or KB_DIR / "raw"
    docs: dict[str, RawDoc] = {}
    for path in sorted(raw_dir.rglob("*.md")):
        post = frontmatter.load(path)
        doc_id = post.metadata.get("doc_id")
        if not doc_id:
            raise ValueError(f"{path} 缺少 doc_id")
        if doc_id in docs:
            raise ValueError(f"文档编号重复：{doc_id}")
        docs[doc_id] = RawDoc(doc_id, path, dict(post.metadata), post.content)
    return docs


def load_card(path: Path) -> Card:
    post = frontmatter.load(path)
    return Card(**post.metadata, body=post.content.strip())


def load_registry(path: Path | None = None) -> dict:
    return yaml.safe_load((path or KB_DIR / "registry.yaml").read_text(encoding="utf-8"))


def kb_version(root: Path = ROOT) -> str:
    """知识版本按卡片内容认定，与代码提交无关。

    卡片目录的内容与某个 kb-v* 标签一致 → 返回该标签（改代码、回退再恢复都不影响）；
    不与任何标签一致 → 返回卡片目录的内容哈希；卡片还没入库 → 返回提交号；没有提交 → uncommitted。
    """
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()

    try:
        try:
            tree = git("rev-parse", "HEAD:kb/cards")
        except Exception:
            return git("rev-parse", "--short", "HEAD")
        for tag in sorted(git("tag", "-l", "kb-v*").split(), reverse=True):
            try:
                if git("rev-parse", f"{tag}:kb/cards") == tree:
                    return tag
            except Exception:
                continue
        return "kb-" + tree[:7]
    except Exception:
        return "uncommitted"


class KnowledgeBase:
    def __init__(self, cards: list[Card]):
        self.cards: dict[str, Card] = {}
        for c in cards:
            if c.id in self.cards:
                raise ValueError(f"卡片编号重复：{c.id}")
            self.cards[c.id] = c
        self.by_key: dict[str, list[Card]] = {}
        for c in cards:
            self.by_key.setdefault(c.rule_key, []).append(c)

    @classmethod
    def load(cls, cards_dir: Path | None = None) -> "KnowledgeBase":
        cards_dir = cards_dir or KB_DIR / "cards"
        return cls([load_card(p) for p in sorted(cards_dir.rglob("*.md"))])

    # ---- 以下读取接口都强制要求范围快照，不存在"不带身份的读取" ----

    def visible(self, snap: ScopeSnapshot) -> list[Card]:
        return [c for c in self.cards.values() if snap.allows(c)]

    def get(self, card_id: str, snap: ScopeSnapshot) -> Card | None:
        c = self.cards.get(card_id)
        return c if c and snap.allows(c) else None

    def lookup(self, rule_key: str, snap: ScopeSnapshot) -> list[Card]:
        """精确键查询：返回该键下可见的全部版本，按生效日期排序。"""
        cards = [c for c in self.by_key.get(rule_key, []) if snap.allows(c)]
        return sorted(cards, key=lambda c: (c.effective_from or date.min, c.recorded_at))

    def timeline(self, rule_key: str, snap: ScopeSnapshot) -> list[tuple[Card, State]]:
        return [(c, c.state_at(snap.as_of)) for c in self.lookup(rule_key, snap)]

    def chain(self, card: Card, snap: ScopeSnapshot) -> list[Card]:
        """取代链：它取代了谁、谁取代了它。只返回可见的卡。"""
        seen, out = {card.id}, []
        prev = card.supersedes
        while prev and prev not in seen:
            seen.add(prev)
            c = self.get(prev, snap)
            if not c:
                break
            out.insert(0, c)
            prev = c.supersedes
        nxt = card.superseded_by
        while nxt and nxt not in seen:
            seen.add(nxt)
            c = self.get(nxt, snap)
            if not c:
                break
            out.append(c)
            nxt = c.superseded_by
        return out

    def hidden_exists(self, rule_key: str, snap: ScopeSnapshot) -> bool:
        """该键下是否存在提问人无权看到的卡片。只返回是或否，不返回内容。"""
        return any(not snap.allows(c) for c in self.by_key.get(rule_key, []))


def make_snapshot(user: str, registry: dict, as_of: date,
                  restrict_to: list[str] | None = None) -> ScopeSnapshot:
    """由登记表算出范围快照。身份不明时只开放通用层。"""
    info = (registry.get("users") or {}).get(user)
    member_of = tuple(info["projects"]) if info else ()
    all_projects = [p for p in registry.get("projects", {}) if p != GENERAL]
    # 项目级卡片默认全组可见，所以可读范围是全部项目；项目内受限内容再由 member_of 过滤
    projects = [GENERAL] + (all_projects if info else [])
    if restrict_to is not None:
        projects = [p for p in projects if p in set(restrict_to) | {GENERAL}]
    return ScopeSnapshot(user=user, projects=tuple(projects), member_of=member_of, as_of=as_of)
