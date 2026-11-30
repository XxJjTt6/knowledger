"""卡片检索：元数据过滤 + 关键词（BM25）。对应方案 5.8 检索阶梯的第 1、2 级。

- 索引对全部卡片建一次；每次查询先用范围快照过滤，再排序。不存在"不带身份的检索"。
- 检索字段除了标题和正文，还包括入库时生成的"用户可能的问法"和关键词（借鉴 Uber 的做法）。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import jieba
from rank_bm25 import BM25Okapi

from core.kb.store import KnowledgeBase
from core.models import GENERAL, Card, ScopeSnapshot, State

jieba.setLogLevel(logging.WARNING)

_PUNCT = re.compile(r"[\s，。！？、；：“”‘’（）()\[\]【】《》<>\-—_/·,.!?;:'\"%*#|]+")
_STOP = {"的", "了", "是", "吗", "呢", "啊", "在", "有", "和", "与", "多少", "什么", "怎么", "现在", "目前", "一下", "请问"}


def tokenize(text: str) -> list[str]:
    toks = [t.strip().lower() for t in jieba.lcut(_PUNCT.sub(" ", text))]
    return [t for t in toks if t and t not in _STOP]


def _doc_text(c: Card) -> str:
    # 标题与问法重复一次，相当于提高权重
    return " ".join([c.title, c.title, c.rule_key.replace("/", " "), c.body,
                     " ".join(c.questions) * 2, " ".join(c.keywords) * 2,
                     " ".join(s.quote for s in c.sources)])


@dataclass(frozen=True)
class Hit:
    card: Card
    score: float
    state: State


class CardIndex:
    def __init__(self, kb: KnowledgeBase):
        self.kb = kb
        self.ids = list(kb.cards)
        corpus = [tokenize(_doc_text(kb.cards[i])) for i in self.ids]
        self.bm25 = BM25Okapi(corpus) if corpus else None

    def search(self, query: str, snap: ScopeSnapshot, *, projects: list[str] | None = None,
               states: set[State] | None = None, top_k: int = 8) -> list[Hit]:
        """projects 为空表示在快照允许的全部范围内检索；否则只取这些项目 + 通用层。"""
        if not self.bm25:
            return []
        q = tokenize(query)
        if not q:
            return []
        scores = self.bm25.get_scores(q)
        want = set(projects) | {GENERAL} if projects else None
        hits = []
        for cid, score in zip(self.ids, scores):
            if score <= 0:
                continue
            c = self.kb.cards[cid]
            if not snap.allows(c):
                continue
            if want is not None and not set(c.scope) & want:
                continue
            st = c.state_at(snap.as_of)
            if states is not None and st not in states:
                continue
            hits.append(Hit(c, float(score), st))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:top_k]

    @staticmethod
    def focus_keys(hits: list[Hit], ratio: float = 0.6) -> set[str]:
        """和问题最相关的规则键：分数不低于最高分一定比例的命中所属的键。

        裁决只针对这些键，避免无关证据里的矛盾劫持整个回答。
        完整流程中由充分性判断那一步（模型）给出相关证据，这里是不调用模型时的确定性默认值。
        """
        if not hits:
            return set()
        top = hits[0].score
        return {h.card.rule_key for h in hits if h.score >= top * ratio}

    def probe(self, query: str, snap: ScopeSnapshot, top_k: int = 3) -> dict[str, list[Hit]]:
        """先探后问：范围不明时，看每个项目各自命中了什么（只看当前有效与待确认的卡）。"""
        live = {State.effective, State.upcoming, State.pending}
        out: dict[str, list[Hit]] = {}
        for p in snap.projects:
            if p == GENERAL:
                continue
            hits = [h for h in self.search(query, snap, projects=[p], states=live, top_k=top_k * 2)
                    if p in h.card.scope]
            if hits:
                out[p] = hits[:top_k]
        return out
