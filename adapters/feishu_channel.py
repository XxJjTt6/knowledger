"""飞书渠道：把飞书的消息与卡片按钮接到引擎上。对应方案 5.18–5.20。

引擎不认识飞书。本文件做三件事：
1. 把飞书事件翻译成引擎的 Inbound，把引擎的 Reply 渲染成卡片发回去。
2. 守住接入层的可靠性细节：3 秒内返回（事件只入队，真正的处理在后台线程）、按消息 id 去重、
   按钮回调先做不调用模型的校验再受理、同一个澄清不重复恢复、卡片发不出去时退回纯文本。
3. 渠道自己的小状态：谁是谁（身份绑定）、哪个群对应哪个项目、已发卡片的缓存（点反馈后原地更新）。

FeishuChannel 只依赖一个很薄的 api 对象（发卡片、更新卡片、发文本），测试里用假对象替换，
所以整条链路可以不联网测试。真实实现是 LarkApi。
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from adapters import feishu_cards as cards
from adapters.render_text import render as render_text
from core.runtime.engine import Engine, Inbound, Reply
from core.runtime.state import StateStore

MENTION = re.compile(r"@_user_\d+|@_all")
HELP = ("直接提问即可，例如：\n"
        "- 青柠听书的人工抽检比例是多少？\n"
        "- 摘要最多多少字？（不说项目时我会先问你是哪个项目）\n"
        "- 记一下：橙果敏感词库下周一切 v3（会记为待确认，负责人确认后才生效）\n\n"
        "指令：\n"
        "- `/我是 孙悦`　切换演示身份（不同身份能看到的范围不同）\n"
        "- `/身份`　查看当前身份和可选身份\n"
        "- `/绑定 青柠`　在项目群里使用：把这个群绑定到一个项目\n"
        "- `/新话题`　清掉上一轮的项目焦点（否则 30 分钟内默认沿用上一个项目）\n"
        "- `/帮助`　显示本说明")


class FeishuApiError(Exception):
    pass


@dataclass
class Msg:
    """从飞书消息事件里取出的、渠道关心的字段。"""
    message_id: str
    chat_id: str
    chat_type: str          # p2p | group
    open_id: str
    text: str
    msg_type: str = "text"


class FeishuChannel:
    def __init__(self, engine: Engine, api: Any, *, fast_store: StateStore | None = None, sync: bool = False,
                 demo_identity: bool = True, doc_titles: dict[str, str] | None = None,
                 log: Callable[[str], None] = print):
        self.engine, self.api, self.log = engine, api, log
        self.store = engine.store                 # 只在后台线程里用
        self.fast = fast_store or engine.store    # 回调线程用的独立连接：3 秒内要读写，不能等后台线程
        self.sync = sync                          # 测试用：任务在当前线程里直接执行
        self.demo_identity = demo_identity
        self.doc_titles = doc_titles or {}
        self.registry = engine.registry
        self._jobs: queue.Queue = queue.Queue()
        self._recent: dict[str, float] = {}       # 最近见过的消息 id（内存里先挡一层重推）
        self._resuming: set[str] = set()          # 正在恢复的运行，防重复点击
        self._lock = threading.Lock()

    # ================= 线程与入队 =================

    def start_worker(self) -> threading.Thread:
        t = threading.Thread(target=self._loop, name="feishu-worker", daemon=True)
        t.start()
        return t

    def _loop(self) -> None:
        while True:
            fn, args = self._jobs.get()
            try:
                fn(*args)
            except Exception as e:              # 后台任务出错不能让线程退出
                self.log(f"[飞书] 后台任务出错：{e!r}")

    def _submit(self, fn: Callable, *args) -> None:
        if self.sync:
            fn(*args)
        else:
            self._jobs.put((fn, args))

    # ================= 事件入口（长连接线程里调用，必须立刻返回） =================

    def on_message(self, data) -> None:
        ev = data.event
        m = ev.message
        if getattr(ev.sender, "sender_type", "user") != "user":      # 不处理机器人发的消息
            return
        now = time.time()
        with self._lock:
            self._recent = {k: t for k, t in self._recent.items() if now - t < 600}
            if m.message_id in self._recent:
                return
            self._recent[m.message_id] = now
        text = ""
        if m.message_type == "text":
            try:
                text = json.loads(m.content).get("text", "")
            except Exception:
                text = ""
        msg = Msg(m.message_id, m.chat_id, m.chat_type, ev.sender.sender_id.open_id,
                  MENTION.sub(" ", text).strip(), m.message_type)
        self.log(f"[飞书] 收到 [{msg.chat_type}] {msg.text[:60]}")
        self._submit(self._handle_message, msg)

    def on_card_action(self, data) -> dict:
        """卡片按钮回调。3 秒内必须返回，所以这里只做校验、记账和入队，返回提示和（可选的）新卡片。"""
        ev = data.event
        v = (ev.action.value or {}) if ev.action else {}
        uid = self._identity(ev.operator.open_id, self.fast)
        card_msg = ev.context.open_message_id if ev.context else None
        try:
            if v.get("a") == "clarify":
                return self._act_clarify(v, uid, card_msg)
            if v.get("a") == "fb":
                return self._act_feedback(v, uid)
        except Exception as e:
            self.log(f"[飞书] 按钮回调出错：{e!r}")
            return _toast("error", "处理出错了，已记录。")
        return _toast("info", "这个按钮已失效。")

    # ================= 消息处理（后台线程） =================

    def _handle_message(self, msg: Msg) -> None:
        if not self.store.first_time(msg.message_id):                # 持久化去重：进程重启后也不重复处理
            return
        uid = self._identity(msg.open_id, self.store)
        if msg.msg_type != "text" or not msg.text:
            self._send_notice(msg, "提示", "目前只支持文字提问。发送 /帮助 查看用法。", uid)
            return
        if msg.text.startswith("/"):
            self._command(msg, uid)
            return

        group = msg.chat_type == "group"
        project = self._chat_project(msg.chat_id) if group else None
        target_msg, private = msg.message_id, False
        if project:
            # 群里的回答人人看得到：只用通用层 + 本群项目。问到别的项目时，群里只提示，正文单聊发给提问人。
            others = [p for p in self.engine._term_hits(msg.text) if p not in (project, "general")]
            if others:
                names = "、".join(self.registry["projects"][p]["name"] for p in others)
                self._send_notice(msg, "已单独发你", f"这个问题涉及其他项目（{names}）。群里只回答本群项目和团队通用的内容，"
                                                     f"完整回答已通过单聊发给你。", uid)
                private, project = True, None

        placeholder = None
        if not private:
            placeholder = self._try(lambda: self.api.reply_card(target_msg, cards.processing_card(msg.text),
                                                                in_thread=group))
        inbound = Inbound(user=uid, text=msg.text,
                          session_key=self._session_key(msg, private), chat_project=project,
                          restrict_to=[project] if project else None)
        reply = self.engine.handle(inbound)
        hint = "你当前是访客，只能看到团队通用知识。发送 /身份 查看如何切换演示身份。" if uid.startswith("guest_") else ""
        self._deliver(reply, uid, placeholder=placeholder, reply_to=None if private else target_msg,
                      dm_open_id=msg.open_id if private else None, in_thread=group, prefix=hint)

    def _resume(self, run_id: str, choice: str, label: str, uid: str, req: str, card_msg: str | None) -> None:
        try:
            if not self.sync:
                time.sleep(0.8)      # 让"已选择"那一版卡片先生效，再用回答覆盖
            reply = self.engine.resume(run_id, choice, uid, request_id=req)
            self._deliver(reply, uid, placeholder=card_msg, reply_to=None, prefix=f"已选择：{label}")
        finally:
            self._resuming.discard(run_id)

    def _deliver(self, reply: Reply, uid: str, *, placeholder: str | None, reply_to: str | None,
                 dm_open_id: str | None = None, in_thread: bool = False, prefix: str = "") -> None:
        """把回复发出去。优先原地更新占位卡；更新失败改为新发；卡片被拒收则退回纯文本，保证用户一定有回音。"""
        if reply.kind == "duplicate":
            return
        ctx = self._ctx(uid)
        card = cards.render(reply, ctx, prefix=prefix)
        sent = None
        if placeholder and self._try(lambda: self.api.patch_card(placeholder, card)) is not None:
            sent = placeholder
        elif dm_open_id:
            sent = self._try(lambda: self.api.send_card(dm_open_id, card))
        elif reply_to:
            sent = self._try(lambda: self.api.reply_card(reply_to, card, in_thread=in_thread))
        if sent is None:
            text = render_text(reply, show_basis=False)
            if dm_open_id:
                self._try(lambda: self.api.send_text(dm_open_id, text))
            else:
                self._try(lambda: self.api.reply_text(reply_to or placeholder, text))
            self.log(f"[飞书] 卡片未送达，已改发纯文本（运行 {reply.run_id}）")
            return
        if reply.kind == "answer":
            p = reply.parts[0]
            self.store.kv_set(f"fs:card:{reply.run_id}", {
                "card": card, "message_id": sent,
                "meta": {"target": p.target, "behavior": p.decision.behavior.value, "confidence": p.confidence,
                         "cards": [e.card.id for e in p.decision.conclusion]}})
        self.log(f"[飞书] 已回复 {reply.kind}"
                 + (f"｜{reply.parts[0].decision.behavior.value}" if reply.parts else "") + f"｜运行 {reply.run_id}")

    # ================= 按钮回调（长连接线程） =================

    def _act_clarify(self, v: dict, uid: str, card_msg: str | None) -> dict:
        run_id, req, choice = v.get("run", ""), v.get("req", ""), v.get("c", "")
        err = self.engine.resume_error(run_id, uid, req, store=self.fast)
        if err:
            # 只有"过期"才改卡：别人点的不能改掉提问人的卡；"已失效"多半是已答完，卡上已经是回答，不能被覆盖
            if not err.startswith("这个选择已过期"):
                return _toast("warning", err)
            # 过期：把按钮换成一句说明，免得卡片看起来还能点（真机上就有人隔久了再点）
            run = self.fast.load_run(run_id)
            text = err + (f"\n\n原问题：{run.question}" if run else "")
            return _toast("warning", err, cards.notice_card("需要确认一下", text))
        with self._lock:
            if run_id in self._resuming:
                return _toast("info", "已经在处理了，请稍等。")
            self._resuming.add(run_id)
        label = v.get("label") or choice
        self._submit(self._resume, run_id, choice, label, uid, req, card_msg)
        return _toast("success", f"已选择：{label}", cards.chosen_card(label))

    def _act_feedback(self, v: dict, uid: str) -> dict:
        run_id, kind = v.get("run", ""), v.get("k", "")
        label = cards.FEEDBACK_LABEL.get(kind)
        if not label or not run_id:
            return _toast("info", "这个按钮已失效。")
        cached = self.fast.kv_get(f"fs:card:{run_id}") or {}
        run = self.fast.load_run(run_id)
        meta = dict(cached.get("meta") or {})
        meta["question"] = run.question if run else ""
        self.fast.add_feedback(run_id, uid, kind, meta)
        tip = f"已记录：{label}"
        if kind == "owner":                                            # 找负责人：开一张确认单（同一主题会合并）
            owner_uid, owner_name = self.engine._owner(meta.get("target") or [])
            cid, _ = self.fast.open_confirmation(f"feedback|{run_id}", {
                "question": meta["question"], "asker": uid, "watchers": [uid], "owner": owner_uid,
                "target": meta.get("target") or [], "basis": ["提问人在回答卡片上点了'找负责人'"], "run_id": run_id})
            tip = f"已转给{owner_name}（确认单 {cid}）"
        elif kind in ("wrong", "stale"):
            tip += "。可以直接回复一句说明哪里不对。"
        self.log(f"[飞书] 反馈 {kind}｜运行 {run_id}｜{uid}")
        new_card = cards.feedback_done(cached["card"], label, self._name(uid)) if cached.get("card") else None
        return _toast("success", tip, new_card)

    # ================= 指令 =================

    def _command(self, msg: Msg, uid: str) -> None:
        cmd, _, arg = msg.text.partition(" ")
        arg = arg.strip()
        if cmd in ("/帮助", "/help"):
            self._send_notice(msg, "知识账本 · 使用说明", HELP, uid, "blue")
        elif cmd in ("/身份", "/whoami") and not arg:
            self._send_notice(msg, "当前身份", self._identity_text(uid), uid, "blue")
        elif cmd in ("/我是", "/身份"):
            if not self.demo_identity:
                self._send_notice(msg, "提示", "当前不允许切换身份。", uid)
                return
            hit = next((k for k, u in self.registry["users"].items() if arg in (k, u["name"])), None)
            if not hit:
                self._send_notice(msg, "没找到这个身份", self._identity_text(uid), uid, "orange")
                return
            self.store.kv_set(f"fs:user:{msg.open_id}", hit)
            self._send_notice(msg, "已切换演示身份", self._identity_text(hit), hit, "green")
        elif cmd in ("/新话题", "/reset"):
            now = self.engine.clock()
            s = self.store.load_session(self._session_key(msg, False), now, 0)
            # 最近几轮问题也要清掉：路由会读它们推断指代，只清焦点的话，模型照样会从上一问里把项目找回来
            s.focus_project, s.focus_set_by, s.clarified, s.history = None, None, {}, []
            self.store.save_session(s, now)
            self._send_notice(msg, "已开始新话题", "项目焦点已清除。下一个问题会重新判断你问的是哪个项目。", uid, "green")
        elif cmd == "/绑定":
            if msg.chat_type != "group":
                self._send_notice(msg, "提示", "请在项目群里 @我 使用 /绑定。", uid)
                return
            pid = next((k for k, p in self.registry["projects"].items() if k != "general"
                        and arg and arg in (k, p["name"], *p.get("aliases", []))), None)
            if not pid:
                names = "、".join(p["name"] for k, p in self.registry["projects"].items() if k != "general")
                self._send_notice(msg, "没找到这个项目", f"可选：{names}", uid, "orange")
                return
            self.store.kv_set(f"fs:chat:{msg.chat_id}", pid)
            self._send_notice(msg, "已绑定项目", f"本群已绑定到 **{self.registry['projects'][pid]['name']}**。"
                              "在这个群里提问默认按该项目回答，且只使用该项目和团队通用的知识。", uid, "green")
        else:
            self._send_notice(msg, "不认识的指令", HELP, uid, "orange")

    # ================= 身份、群绑定与小工具 =================

    def _identity(self, open_id: str, store: StateStore) -> str:
        """飞书用户 → 登记表里的成员。没绑定的人按访客处理：只开放团队通用层（默认拒绝）。"""
        return store.kv_get(f"fs:user:{open_id}") or f"guest_{open_id[-8:]}"

    def _name(self, uid: str) -> str:
        u = self.registry["users"].get(uid)
        return f"{u['name']}（{u['role']}）" if u else "访客"

    def _identity_text(self, uid: str) -> str:
        u = self.registry["users"].get(uid)
        projects = self.registry["projects"]
        if u:
            mine = "、".join(projects[p]["name"] for p in u["projects"]) or "无（只看得到全组可见的内容）"
            head = f"你现在是 **{u['name']}**（{u['role']}），所属项目：{mine}。"
        else:
            head = "你还没有绑定身份，按**访客**处理：只能看到团队通用知识。"
        options = "\n".join(f"- `/我是 {x['name']}`　{x['role']}" for x in self.registry["users"].values())
        return (f"{head}\n\n可选的演示身份（团队与人名均为模拟数据）：\n{options}\n\n"
                "说明：正式部署时身份来自飞书账号、项目成员关系来自项目群成员，不需要手动切换。"
                "这里用指令切换，是为了用一个测试账号演示不同成员看到的范围差异。")

    def _chat_project(self, chat_id: str) -> str | None:
        bound = self.store.kv_get(f"fs:chat:{chat_id}")
        if bound:
            return bound
        for pid, p in self.registry["projects"].items():
            if (p.get("feishu") or {}).get("chat_id") == chat_id:
                return pid
        return None

    @staticmethod
    def _session_key(msg: Msg, private: bool) -> str:
        if msg.chat_type == "group" and not private:
            return f"fs:{msg.chat_id}:{msg.open_id}"
        return f"fs:p2p:{msg.open_id}"

    def _ctx(self, uid: str) -> cards.CardContext:
        return cards.CardContext(registry=self.registry, kb_version=self.engine.kb_ver,
                                 as_of=self.engine.clock().date().isoformat(), identity=self._name(uid),
                                 doc_titles=self.doc_titles,
                                 clarify_minutes=self.engine.cfg["adjudication"]["clarify_timeout_minutes"])

    def _send_notice(self, msg: Msg, title: str, text: str, uid: str, template: str = "grey") -> None:
        card = cards.notice_card(title, text, template, self._ctx(uid))
        if self._try(lambda: self.api.reply_card(msg.message_id, card, in_thread=msg.chat_type == "group")) is None:
            self._try(lambda: self.api.reply_text(msg.message_id, f"{title}\n{text}"))

    def _try(self, fn: Callable[[], Any]) -> Any:
        """调飞书接口；失败返回 None 并记录，由调用方决定降级方式。"""
        try:
            out = fn()
            return True if out is None else out
        except Exception as e:
            self.log(f"[飞书] 接口调用失败：{e}")
            return None


def _toast(kind: str, content: str, card: dict | None = None) -> dict:
    resp: dict = {"toast": {"type": kind, "content": content}}
    if card:
        resp["card"] = {"type": "raw", "data": card}
    return resp


class LarkApi:
    """飞书接口的薄封装（官方 lark-oapi）。只包含渠道用到的五个动作。"""

    def __init__(self, app_id: str, app_secret: str):
        import lark_oapi as lark
        from lark_oapi.api.im import v1
        self.v1 = v1
        self.client = lark.Client.builder().app_id(app_id).app_secret(app_secret).build()

    @staticmethod
    def _check(resp, what: str):
        if not resp.success():
            raise FeishuApiError(f"{what}失败：code={resp.code} msg={resp.msg}")
        return resp

    def _reply(self, message_id: str, msg_type: str, content: str, in_thread: bool) -> str:
        v1 = self.v1

        def call(thread: bool):
            body = v1.ReplyMessageRequestBody.builder().msg_type(msg_type).content(content)
            if thread:
                body = body.reply_in_thread(True)
            return self.client.im.v1.message.reply(
                v1.ReplyMessageRequest.builder().message_id(message_id).request_body(body.build()).build())

        resp = call(in_thread)
        if not resp.success() and in_thread:      # 群不支持话题时退回普通回复
            resp = call(False)
        return self._check(resp, "回复消息").data.message_id

    def reply_card(self, message_id: str, card: dict, in_thread: bool = False) -> str:
        return self._reply(message_id, "interactive", json.dumps(card, ensure_ascii=False), in_thread)

    def reply_text(self, message_id: str, text: str) -> str:
        return self._reply(message_id, "text", json.dumps({"text": text}, ensure_ascii=False), False)

    def patch_card(self, message_id: str, card: dict) -> None:
        v1 = self.v1
        body = v1.PatchMessageRequestBody.builder().content(json.dumps(card, ensure_ascii=False)).build()
        self._check(self.client.im.v1.message.patch(
            v1.PatchMessageRequest.builder().message_id(message_id).request_body(body).build()), "更新卡片")

    def _send(self, open_id: str, msg_type: str, content: str) -> str:
        v1 = self.v1
        body = v1.CreateMessageRequestBody.builder().receive_id(open_id).msg_type(msg_type).content(content).build()
        resp = self.client.im.v1.message.create(
            v1.CreateMessageRequest.builder().receive_id_type("open_id").request_body(body).build())
        return self._check(resp, "发送消息").data.message_id

    def send_card(self, open_id: str, card: dict) -> str:
        return self._send(open_id, "interactive", json.dumps(card, ensure_ascii=False))

    def send_text(self, open_id: str, text: str) -> str:
        return self._send(open_id, "text", json.dumps({"text": text}, ensure_ascii=False))
