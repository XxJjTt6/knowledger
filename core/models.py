"""知识卡片与范围快照的数据模型。

设计要点（对应方案 4.2、5.4）：
- 卡片带四个坐标：适用范围、生效状态、生效时间、证据等级。
- 只追加不覆盖：规则变了新增一张卡，旧卡标记为被取代。
- `status` 记录的是"审批状态"；某个时间点上卡片是否生效，由 `state_at()` 结合日期推导。
- 范围快照在请求入口算好并冻结，之后所有读取都必须带着它。
"""
from __future__ import annotations

from datetime import date, timedelta
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Status(str, Enum):
    draft = "draft"            # 草稿
    pending = "pending"        # 待确认
    active = "active"          # 已批准
    superseded = "superseded"  # 已被取代
    deprecated = "deprecated"  # 已废止


class State(str, Enum):
    """卡片在某个时间点上的状态，由 status 与生效日期推导。"""
    effective = "effective"    # 当前生效
    upcoming = "upcoming"      # 已批准，尚未到生效日
    historical = "historical"  # 曾经生效，现已不适用
    pending = "pending"        # 待确认，不得当作现行规则
    draft = "draft"
    deprecated = "deprecated"


class CardType(str, Enum):
    rule = "rule"
    decision = "decision"
    strategy = "strategy"
    progress = "progress"
    term = "term"
    case = "case"


class Authority(str, Enum):
    A = "A"  # 正式发布的规范、PRD、评审决议
    B = "B"  # 会议纪要、项目方案、周报、复盘
    C = "C"  # 群聊、口头


class Visibility(str, Enum):
    team = "team"        # 全组可见
    project = "project"  # 仅所属项目成员可见


GENERAL = "general"


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc: str                         # 原文层的文档编号，如 P2-06
    loc: str = ""                    # 文档内位置，如"议题二"
    quote: str = ""                  # 原文引句
    block_id: Optional[str] = None   # 飞书文档块 id，用于段落级回链
    url: Optional[str] = None


class Card(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    rule_key: str                    # 范围/对象/属性。同键 = 同一件事
    scope: list[str]                 # ["general"] 或 ["p2"]，显式共享时为多个项目
    type: CardType
    status: Status
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    recorded_at: date                # 入库时间，与生效时间分开记录
    supersedes: Optional[str] = None
    superseded_by: Optional[str] = None
    overrides: Optional[str] = None  # 对哪张通用卡的获批例外
    authority: Authority
    owner: str
    visibility: Visibility = Visibility.team
    sources: list[Source] = Field(min_length=1)
    last_verified: Optional[date] = None
    review_cycle_days: int = 30
    questions: list[str] = Field(default_factory=list)  # 用户可能的问法，供检索命中
    keywords: list[str] = Field(default_factory=list)
    body: str = ""

    @field_validator("scope", mode="before")
    @classmethod
    def _normalize_scope(cls, v):
        items = [v] if isinstance(v, str) else list(v or [])
        out = [str(s).removeprefix("project:").strip() for s in items]
        if not out or any(not s for s in out):
            raise ValueError("scope 不能为空：缺少范围的卡片一律不可见")
        return out

    @field_validator("rule_key")
    @classmethod
    def _check_rule_key(cls, v: str) -> str:
        parts = [p.strip() for p in v.split("/")]
        if len(parts) != 3 or any(not p for p in parts):
            raise ValueError("rule_key 格式应为 范围/对象/属性")
        return "/".join(parts)

    @model_validator(mode="after")
    def _check_consistency(self):
        if self.authority == Authority.C and self.status == Status.active:
            raise ValueError("C 级来源（群聊、口头）的内容不能直接生效，只能是待确认")
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("effective_to 早于 effective_from")
        if self.overrides and GENERAL in self.scope:
            raise ValueError("通用卡片不能声明 overrides")
        return self

    def state_at(self, as_of: date) -> State:
        """这张卡在 as_of 这一天处于什么状态。"""
        if self.status == Status.pending:
            return State.pending
        if self.status == Status.draft:
            return State.draft
        if self.status == Status.deprecated:
            return State.deprecated
        # active 或 superseded：按日期判断，这样"某个历史时点的规则"也能答对
        if self.effective_from and as_of < self.effective_from:
            return State.upcoming
        if self.effective_to and as_of > self.effective_to:
            return State.historical
        if self.status == Status.superseded and self.effective_to is None:
            return State.historical
        return State.effective

    def overdue_at(self, as_of: date) -> bool:
        """是否超过复核周期未核验。"""
        base = self.last_verified or self.recorded_at
        return as_of > base + timedelta(days=self.review_cycle_days)


class ScopeSnapshot(BaseModel):
    """一次请求允许看什么。入口算好后冻结，模型看不到也改不了。"""
    model_config = ConfigDict(frozen=True, extra="forbid")

    user: str
    projects: tuple[str, ...]            # 本次允许读取的范围（含 general）
    member_of: tuple[str, ...] = ()      # 提问人是哪些项目的成员
    as_of: date

    def allows(self, card: Card) -> bool:
        """默认拒绝：范围不相交，或项目级可见但提问人不是成员，都不可见。"""
        if not set(card.scope) & set(self.projects):
            return False
        if card.visibility == Visibility.project:
            return bool(set(card.scope) & set(self.member_of))
        return True
