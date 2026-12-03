"""运行状态的持久化：运行对象、会话、已处理消息、确认单、提案。对应方案 5.4、5.11、5.14。

状态存在 SQLite 里，而不是进程内存或对话历史里，所以澄清、确认这类"中断"可以停下来，
等对方回应后从断点继续，进程重启也不丢。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, session_key TEXT, status TEXT, stage TEXT,
  data TEXT, created_at TEXT, expires_at TEXT);
CREATE INDEX IF NOT EXISTS runs_session ON runs(session_key, status);
CREATE TABLE IF NOT EXISTS sessions (session_key TEXT PRIMARY KEY, data TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS seen (message_id TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS confirmations (cid TEXT PRIMARY KEY, topic_key TEXT, status TEXT, data TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS proposals (pid TEXT PRIMARY KEY, status TEXT, data TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS feedback (fid TEXT PRIMARY KEY, run_id TEXT, kind TEXT, data TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""

# 运行的五种结局 + 挂起
RUN_STATUS = {"running", "awaiting_user", "completed", "limit", "cancelled", "error", "expired"}


@dataclass
class Run:
    run_id: str
    session_key: str
    user: str
    question: str
    status: str = "running"
    stage: str = "S0"
    checkpoint: dict[str, Any] = field(default_factory=dict)
    request_id: str = ""            # 中断的唯一请求 id，卡片按钮带着它回来
    expires_at: str = ""


@dataclass
class Session:
    session_key: str
    focus_project: str | None = None
    focus_set_by: str | None = None      # question | user_choice | chat_binding
    time_intent: str = "current"
    clarified: dict[str, str] = field(default_factory=dict)
    last_cards: list[str] = field(default_factory=list)
    open_confirmations: list[str] = field(default_factory=list)
    turns: int = 0
    history: list[dict] = field(default_factory=list)   # 最近 2 轮原文
    updated_at: str = ""


class StateStore:
    def __init__(self, path: Path | str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(SCHEMA)

    # ---- 消息去重（飞书超时会重推事件） ----
    def first_time(self, message_id: str) -> bool:
        try:
            self.db.execute("INSERT INTO seen VALUES (?, ?)", (message_id, datetime.now().isoformat()))
            self.db.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    # ---- 运行对象 ----
    def new_run(self, session_key: str, user: str, question: str) -> Run:
        return Run(run_id="r-" + uuid.uuid4().hex[:10], session_key=session_key, user=user, question=question)

    def save_run(self, run: Run) -> None:
        self.db.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?)",
                        (run.run_id, run.session_key, run.status, run.stage,
                         json.dumps(asdict(run), ensure_ascii=False, default=str),
                         datetime.now().isoformat(), run.expires_at))
        self.db.commit()

    def load_run(self, run_id: str) -> Run | None:
        row = self.db.execute("SELECT data FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return Run(**json.loads(row[0])) if row else None

    def awaiting_run(self, session_key: str, now: datetime) -> Run | None:
        """该会话里正在等提问人回应的运行。过期的顺手标记为 expired。"""
        row = self.db.execute("SELECT data FROM runs WHERE session_key=? AND status='awaiting_user' "
                              "ORDER BY created_at DESC LIMIT 1", (session_key,)).fetchone()
        if not row:
            return None
        run = Run(**json.loads(row[0]))
        if run.expires_at and datetime.fromisoformat(run.expires_at) < now:
            run.status = "expired"
            self.save_run(run)
            return None
        return run

    def suspend(self, run: Run, stage: str, checkpoint: dict, minutes: int, now: datetime) -> Run:
        run.status, run.stage, run.checkpoint = "awaiting_user", stage, checkpoint
        run.request_id = "q-" + uuid.uuid4().hex[:8]
        run.expires_at = (now + timedelta(minutes=minutes)).isoformat()
        self.save_run(run)
        return run

    # ---- 会话 ----
    def load_session(self, session_key: str, now: datetime, ttl_minutes: int) -> Session:
        row = self.db.execute("SELECT data FROM sessions WHERE session_key=?", (session_key,)).fetchone()
        if not row:
            return Session(session_key)
        s = Session(**json.loads(row[0]))
        if s.updated_at and datetime.fromisoformat(s.updated_at) + timedelta(minutes=ttl_minutes) < now:
            # 长时间无交互：项目焦点失效，重新判断
            s.focus_project, s.focus_set_by, s.clarified = None, None, {}
        return s

    def save_session(self, s: Session, now: datetime) -> None:
        s.updated_at = now.isoformat()
        s.history = s.history[-4:]
        self.db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?,?)",
                        (s.session_key, json.dumps(asdict(s), ensure_ascii=False), s.updated_at))
        self.db.commit()

    # ---- 确认单：同一主题有未结的就合并，不重复打扰负责人 ----
    def open_confirmation(self, topic_key: str, data: dict) -> tuple[str, bool]:
        row = self.db.execute("SELECT cid, data FROM confirmations WHERE topic_key=? AND status='open'",
                              (topic_key,)).fetchone()
        if row:
            cid, old = row[0], json.loads(row[1])
            watchers = sorted(set(old.get("watchers", [])) | set(data.get("watchers", [])))
            old["watchers"] = watchers
            self.db.execute("UPDATE confirmations SET data=? WHERE cid=?", (json.dumps(old, ensure_ascii=False), cid))
            self.db.commit()
            return cid, False
        n = self.db.execute("SELECT COUNT(*) FROM confirmations").fetchone()[0] + 1
        cid = f"C-{n:03d}"
        self.db.execute("INSERT INTO confirmations VALUES (?,?,?,?,?)",
                        (cid, topic_key, "open", json.dumps(data, ensure_ascii=False), datetime.now().isoformat()))
        self.db.commit()
        return cid, True

    def confirmations(self, status: str | None = None) -> list[dict]:
        q = "SELECT cid, topic_key, status, data FROM confirmations" + (" WHERE status=?" if status else "")
        rows = self.db.execute(q, (status,) if status else ()).fetchall()
        return [{"cid": r[0], "topic_key": r[1], "status": r[2], **json.loads(r[3])} for r in rows]

    # ---- 提案：模型和用户都只能"提请"，不能直接改知识库 ----
    def add_proposal(self, data: dict) -> str:
        n = self.db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] + 1
        pid = f"PR-{n:03d}"
        self.db.execute("INSERT INTO proposals VALUES (?,?,?,?)",
                        (pid, "pending_review", json.dumps(data, ensure_ascii=False, default=str),
                         datetime.now().isoformat()))
        self.db.commit()
        return pid

    def get_proposal(self, pid: str) -> dict | None:
        row = self.db.execute("SELECT pid, status, data FROM proposals WHERE pid=?", (pid,)).fetchone()
        return {"pid": row[0], "status": row[1], **json.loads(row[2])} if row else None

    def set_proposal(self, pid: str, status: str, patch: dict | None = None) -> None:
        row = self.db.execute("SELECT data FROM proposals WHERE pid=?", (pid,)).fetchone()
        if not row:
            raise KeyError(pid)
        data = {**json.loads(row[0]), **(patch or {})}
        self.db.execute("UPDATE proposals SET status=?, data=? WHERE pid=?",
                        (status, json.dumps(data, ensure_ascii=False, default=str), pid))
        self.db.commit()

    def proposals(self) -> list[dict]:
        rows = self.db.execute("SELECT pid, status, data FROM proposals").fetchall()
        return [{"pid": r[0], "status": r[1], **json.loads(r[2])} for r in rows]

    # ---- 反馈：每条回答下的按钮。同一个人对同一次运行只保留最后一次选择 ----
    def add_feedback(self, run_id: str, user: str, kind: str, data: dict | None = None) -> str:
        fid = f"F-{run_id}-{user}"
        self.db.execute("INSERT OR REPLACE INTO feedback VALUES (?,?,?,?,?)",
                        (fid, run_id, kind, json.dumps({"user": user, **(data or {})}, ensure_ascii=False),
                         datetime.now().isoformat()))
        self.db.commit()
        return fid

    def feedbacks(self) -> list[dict]:
        rows = self.db.execute("SELECT fid, run_id, kind, data, created_at FROM feedback ORDER BY created_at").fetchall()
        return [{"fid": r[0], "run_id": r[1], "kind": r[2], "at": r[4], **json.loads(r[3])} for r in rows]

    # ---- 渠道侧的小状态：身份绑定、群绑定、已发卡片的缓存 ----
    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def kv_set(self, key: str, value: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value, ensure_ascii=False)))
        self.db.commit()
