"""飞书渠道测试：不联网。

事件按飞书真实的报文格式构造，经官方 SDK 的事件分发器解析后交给渠道，
所以连同"SDK 字段名用得对不对""回调响应能不能被 SDK 序列化"一起验证。飞书接口用假对象记录调用。
"""
import json
from datetime import date, datetime

import lark_oapi as lark
import pytest
from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

from adapters import feishu_cards as cards
from adapters.feishu_channel import FeishuApiError, FeishuChannel
from core.kb.store import KnowledgeBase, load_registry
from core.llm import LLMError, ScriptedLLM
from core.runtime.engine import Engine
from core.runtime.state import StateStore
from tests.test_engine import answer_t1, card, route, suff_all

D = date.fromisoformat
NOW = datetime(2026, 12, 2, 10, 0)
ASKER, OTHER = "ou_asker_0001", "ou_other_0002"


class FakeApi:
    def __init__(self, reject_cards: bool = False):
        self.calls: list[tuple] = []
        self.reject_cards = reject_cards
        self.n = 0

    def _id(self) -> str:
        self.n += 1
        return f"om_bot_{self.n}"

    def reply_card(self, message_id, card, in_thread=False):
        if self.reject_cards:
            raise FeishuApiError("回复消息失败：code=230099 msg=card content invalid")
        self.calls.append(("reply_card", message_id, card, in_thread))
        return self._id()

    def patch_card(self, message_id, card):
        self.calls.append(("patch_card", message_id, card))

    def send_card(self, open_id, card):
        self.calls.append(("send_card", open_id, card))
        return self._id()

    def reply_text(self, message_id, text):
        self.calls.append(("reply_text", message_id, text))
        return self._id()

    def send_text(self, open_id, text):
        self.calls.append(("send_text", open_id, text))
        return self._id()

    def last(self, kind):
        return next(c for c in reversed(self.calls) if c[0] == kind)


def flat(card: dict) -> str:
    return json.dumps(card, ensure_ascii=False)


@pytest.fixture
def kb():
    return KnowledgeBase([
        card("KC-P1-001", "p1/AI摘要/字数上限", "p1", "星闻 AI 摘要最多 120 字。", status="superseded",
             title="星闻摘要字数上限", effective_from=D("2026-09-10"), effective_to=D("2026-10-14"),
             superseded_by="KC-P1-002", questions=["星闻摘要最多多少字"]),
        card("KC-P1-002", "p1/AI摘要/字数上限", "p1", "星闻 AI 摘要长度不超过 80 字，自 2026-10-15 起生效。",
             title="星闻摘要长度约束", effective_from=D("2026-10-15"), supersedes="KC-P1-001",
             questions=["星闻摘要最多多少字"]),
        card("KC-P1-009", "p1/AI摘要/人工抽检比例", "p1", "星闻 AI 摘要上线前人工抽检比例为 5%。",
             title="星闻人工抽检比例", effective_from=D("2026-09-10"), keywords=["抽检比例"]),
        card("KC-P2-014", "p2/合成音频/人工抽检比例", "p2", "青柠听书 AI 合成音频上线前人工抽检比例为 10%，自 2026-10-20 起执行。",
             title="青柠人工抽检比例", effective_from=D("2026-10-20"), keywords=["抽检比例"]),
        card("KC-P3-003", "p3/合作/版权方分成比例", "p3", "版权方分成比例为 30%。", visibility="project",
             title="橙果版权方分成比例", effective_from=D("2026-11-10")),
    ])


class Rig:
    """一套接好线的环境：引擎 + 渠道 + SDK 事件分发器 + 假飞书接口。"""

    def __init__(self, kb, script, tmp_path, api=None):
        self.store = StateStore()
        self.llm = ScriptedLLM(script)
        self.engine = Engine(kb, load_registry(), self.llm, self.store, clock=lambda: NOW,
                             trace_path=tmp_path / "traces.jsonl")
        self.api = api or FakeApi()
        self.logs: list[str] = []
        self.ch = FeishuChannel(self.engine, self.api, sync=True, log=self.logs.append,
                                doc_titles={"X-01": "测试文档"})
        self.handler = lark.EventDispatcherHandler.builder("", "") \
            .register_p2_im_message_receive_v1(self.ch.on_message) \
            .register_p2_card_action_trigger(lambda d: P2CardActionTriggerResponse(self.ch.on_card_action(d))) \
            .build()
        self.seq = 0

    def bind(self, open_id, uid):
        self.store.kv_set(f"fs:user:{open_id}", uid)

    def say(self, text, open_id=ASKER, chat_type="p2p", chat_id="oc_p2p", message_id=None):
        self.seq += 1
        mid = message_id or f"om_user_{self.seq}"
        payload = {"schema": "2.0",
                   "header": {"event_id": f"ev{self.seq}", "event_type": "im.message.receive_v1", "token": "",
                              "create_time": "1764640800000", "app_id": "cli_x", "tenant_key": "t"},
                   "event": {"sender": {"sender_id": {"open_id": open_id, "union_id": "on_x", "user_id": None},
                                        "sender_type": "user", "tenant_key": "t"},
                             "message": {"message_id": mid, "chat_id": chat_id, "chat_type": chat_type,
                                         "message_type": "text", "create_time": "1764640800000",
                                         "content": json.dumps({"text": text}, ensure_ascii=False)}}}
        self.handler._do_without_validation(json.dumps(payload).encode("utf-8"))
        return mid

    def click(self, value, open_id=ASKER, card_msg="om_bot_1") -> dict:
        self.seq += 1
        payload = {"schema": "2.0",
                   "header": {"event_id": f"ev{self.seq}", "event_type": "card.action.trigger", "token": "",
                              "create_time": "1764640800000", "app_id": "cli_x", "tenant_key": "t"},
                   "event": {"operator": {"open_id": open_id, "union_id": "on_x", "tenant_key": "t"},
                             "token": "c-token", "action": {"value": value, "tag": "button"},
                             "host": "im_message", "context": {"open_message_id": card_msg, "open_chat_id": "oc_p2p"}}}
        resp = self.handler._do_without_validation(json.dumps(payload).encode("utf-8"))
        return json.loads(lark.JSON.marshal(resp))       # 经 SDK 序列化后的样子，就是飞书实际收到的响应


def buttons(card: dict) -> list[dict]:
    out = []

    def walk(x):
        if isinstance(x, dict):
            if x.get("tag") == "button":
                out.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(card)
    return out


T1 = {"router": route(["p1"], q="星闻摘要最多多少字"), "judge_sufficiency": suff_all, "answer": answer_t1}


def test_question_gets_placeholder_then_answer_card(kb, tmp_path):
    rig = Rig(kb, T1, tmp_path)
    rig.bind(ASKER, "u_linxia")
    mid = rig.say("星闻摘要最多多少字？")

    first, second = rig.api.calls
    assert first[0] == "reply_card" and first[1] == mid and first[2]["header"]["title"]["content"] == "处理中"
    assert second[0] == "patch_card" and second[1] == "om_bot_1"          # 原地更新占位卡，不刷屏
    c = second[2]
    assert c["schema"] == "2.0" and c["header"]["template"] == "green"     # 把握度"确定" → 绿色
    assert c["header"]["title"]["content"] == "星闻·AI 摘要 · 当前生效"
    text = flat(c)
    assert "不超过 80 字" in text and "[E" not in text                     # 证据编号换成了 [1][2]
    assert "**[1]** X-01《测试文档》" in text and "**[2]**" in text
    assert "查看裁决过程" in text and "KC-P1-002" in text
    assert "林夏（星闻运营）" in text
    assert [b["text"]["content"] for b in buttons(c)] == [label for _, label in cards.FEEDBACK]


def test_clarify_buttons_resume_only_for_asker_and_only_once(kb, tmp_path):
    script = {"router": route([], q="抽检比例是多少", conf="low"), "judge_sufficiency": suff_all,
              "answer": lambda s, u: {"behavior": "answer", "scope_statement": "青柠", "conclusion": "人工抽检比例为 10%。["
                                      + next(l.split("｜")[0].strip(" [") for l in s.splitlines() if "KC-P2-014" in l) + "]"}}
    rig = Rig(kb, script, tmp_path)
    rig.bind(ASKER, "u_zhoulan")
    rig.bind(OTHER, "u_linxia")
    rig.say("抽检比例是多少？")

    clarify = rig.api.last("patch_card")[2]
    assert clarify["header"]["title"]["content"] == "需要确认一下"
    btns = {b["text"]["content"]: b["behaviors"][0]["value"] for b in buttons(clarify)}
    assert set(btns) == {"星闻·AI 摘要", "青柠·AI 听书", "都看看，帮我对比"}
    pick = btns["青柠·AI 听书"]

    # 别人点：只提示，不恢复
    r = rig.click(pick, open_id=OTHER)
    assert r["toast"]["content"] == "只有提问人可以选择。" and "card" not in r
    # 提问人点：立刻回"已选择"，随后同一张卡被回答覆盖
    r = rig.click(pick)
    assert r["toast"]["type"] == "success" and "已选择" in flat(r["card"]["data"])
    answer = rig.api.last("patch_card")
    assert answer[1] == "om_bot_1"
    assert "10%" in flat(answer[2]) and "已选择：青柠·AI 听书" in flat(answer[2])
    assert answer[2]["header"]["title"]["content"].startswith("青柠·AI 听书")
    # 重复点击：不再执行
    n = len(rig.api.calls)
    r = rig.click(pick)
    assert r["toast"]["content"] == "这个选择已失效。" and "card" not in r      # 卡上已是回答，不能被覆盖
    assert len(rig.api.calls) == n


def test_expired_clarify_card_loses_its_buttons(kb, tmp_path):
    rig = Rig(kb, {"router": route([], q="抽检比例是多少", conf="low"), "judge_sufficiency": suff_all}, tmp_path)
    rig.bind(ASKER, "u_zhoulan")
    rig.say("抽检比例是多少？")
    pick = buttons(rig.api.last("patch_card")[2])[0]["behaviors"][0]["value"]
    run = rig.store.load_run(pick["run"])
    run.expires_at = "2000-01-01T00:00:00"
    rig.store.save_run(run)
    r = rig.click(pick)
    assert r["toast"]["content"] == "这个选择已过期，请重新提问。"
    assert not buttons(r["card"]["data"]) and "原问题：抽检比例是多少？" in flat(r["card"]["data"])


def test_feedback_is_recorded_and_card_updated(kb, tmp_path):
    rig = Rig(kb, T1, tmp_path)
    rig.bind(ASKER, "u_linxia")
    rig.say("星闻摘要最多多少字？")
    c = rig.api.last("patch_card")[2]
    wrong = next(b["behaviors"][0]["value"] for b in buttons(c) if b["text"]["content"] == "答得不对")

    r = rig.click(wrong)
    assert "已记录：答得不对" in r["toast"]["content"]
    assert not buttons(r["card"]["data"]) and "已收到反馈：答得不对" in flat(r["card"]["data"])
    fb = rig.store.feedbacks()
    assert len(fb) == 1 and fb[0]["kind"] == "wrong" and fb[0]["user"] == "u_linxia"
    assert fb[0]["question"] == "星闻摘要最多多少字？" and fb[0]["cards"] == ["KC-P1-002"]

    # "找负责人"会开一张确认单，指给该项目的知识负责人
    owner = next(b["behaviors"][0]["value"] for b in buttons(c) if b["text"]["content"] == "找负责人")
    assert "陈默" in rig.click(owner)["toast"]["content"]
    assert rig.store.confirmations("open")[0]["owner"] == "u_chenmo"
    assert len(rig.store.feedbacks()) == 1                                # 同一人同一次运行只保留最后一次反馈


def test_redelivered_event_is_processed_once(kb, tmp_path):
    rig = Rig(kb, T1, tmp_path)
    rig.bind(ASKER, "u_linxia")
    rig.say("星闻摘要最多多少字？", message_id="om_same")
    n = len(rig.api.calls)
    rig.say("星闻摘要最多多少字？", message_id="om_same")                   # 飞书超时重推
    rig.ch._recent.clear()                                                # 模拟进程重启：内存里的记录没了
    rig.say("星闻摘要最多多少字？", message_id="om_same")
    assert len(rig.api.calls) == n


def test_falls_back_to_text_when_card_is_rejected(kb, tmp_path):
    rig = Rig(kb, T1, tmp_path, api=FakeApi(reject_cards=True))
    rig.bind(ASKER, "u_linxia")
    mid = rig.say("星闻摘要最多多少字？")
    kind, to, text = rig.api.calls[-1]
    assert kind == "reply_text" and to == mid and "80 字" in text           # 卡片发不出去，用户仍然拿到答案
    assert any("改发纯文本" in l for l in rig.logs)


def test_unbound_user_is_a_visitor_then_switches_identity(kb, tmp_path):
    script = {"router": route(["p3"], q="橙果和版权方怎么分成"), "judge_sufficiency": suff_all,
              "answer": lambda s, u: {"behavior": "answer", "scope_statement": "橙果", "conclusion": "版权方分成比例为 30%。["
                                      + next(l.split("｜")[0].strip(" [") for l in s.splitlines() if "KC-P3-003" in l) + "]"}}
    rig = Rig(kb, script, tmp_path)
    rig.say("橙果和版权方怎么分成？")                                        # 没绑定身份：访客，只开放通用层
    text = flat(rig.api.last("patch_card")[2])
    assert "30%" not in text and "访客" in text

    rig.say("/我是 孙悦")                                                   # 橙果项目成员
    assert "孙悦" in flat(rig.api.last("reply_card")[2])
    rig.say("橙果和版权方怎么分成？")
    assert "30%" in flat(rig.api.last("patch_card")[2])

    rig.say("/我是 林夏")                                                   # 星闻成员：项目内受限内容看不到
    rig.say("橙果和版权方怎么分成？")
    c = rig.api.last("patch_card")[2]
    assert "30%" not in flat(c) and c["header"]["title"]["content"].endswith("无权查看")
    assert c["header"]["template"] == "grey"


def test_group_answers_stay_inside_bound_project(kb, tmp_path):
    script = {"router": lambda s, u: route(["p1"] if "星闻" in u else [], q=u), "judge_sufficiency": suff_all,
              "answer": [LLMError("x")] * 8}                               # 生成失败 → 保底模板，够用来看范围
    rig = Rig(kb, script, tmp_path)
    rig.bind(ASKER, "u_zhoulan")
    rig.say("@_user_1 /绑定 青柠", chat_type="group", chat_id="oc_qn")
    assert "青柠·AI 听书" in flat(rig.api.last("reply_card")[2])

    rig.say("@_user_1 抽检比例是多少？", chat_type="group", chat_id="oc_qn")   # 不问"哪个项目"：群绑定就是答案
    c = rig.api.last("patch_card")[2]
    assert c["header"]["title"]["content"].startswith("青柠·AI 听书") and "10%" in flat(c) and "5%" not in flat(c)
    assert rig.api.last("reply_card")[3] is True                           # 回复在话题里

    rig.say("@_user_1 星闻的抽检比例是多少？", chat_type="group", chat_id="oc_qn")
    assert "已通过单聊发给你" in flat(rig.api.last("reply_card")[2])          # 群里只提示
    kind, to, dm = rig.api.calls[-1]
    assert kind == "send_card" and to == ASKER and "5%" in flat(dm)         # 正文单聊发给提问人


def test_compare_card_keeps_projects_apart(kb, tmp_path):
    script = {"router": route([], q="抽检比例是多少", conf="low"), "judge_sufficiency": suff_all,
              "answer": [LLMError("x")] * 4}
    rig = Rig(kb, script, tmp_path)
    rig.bind(ASKER, "u_zhoulan")
    rig.say("抽检比例是多少？")
    both = next(b["behaviors"][0]["value"] for b in buttons(rig.api.last("patch_card")[2])
                if b["text"]["content"].startswith("都看看"))
    rig.click(both)
    c = rig.api.last("patch_card")[2]
    assert c["header"]["title"]["content"].startswith("跨项目对比")
    text = flat(c)
    assert "**星闻·AI 摘要**" in text and "**青柠·AI 听书**" in text and "5%" in text and "10%" in text


def test_new_topic_clears_project_focus(kb, tmp_path):
    prompts: list[str] = []
    script = {"router": lambda s, u: prompts.append(s) or route(["p2"] if "青柠" in u else [], q=u, conf="low"),
              "judge_sufficiency": suff_all, "answer": [LLMError("x")] * 8}
    rig = Rig(kb, script, tmp_path)
    rig.bind(ASKER, "u_zhoulan")
    rig.say("青柠的抽检比例是多少？")
    rig.say("抽检比例是多少？")                                             # 沿用上一轮的项目焦点，不再追问
    assert rig.api.last("patch_card")[2]["header"]["title"]["content"].startswith("青柠·AI 听书")
    rig.say("/新话题")
    rig.say("抽检比例是多少？")                                             # 焦点清掉后：两个项目规定不同 → 澄清
    assert rig.api.last("patch_card")[2]["header"]["title"]["content"] == "需要确认一下"
    # 真机发现：只清焦点不够，路由仍从"最近的问题"里读到青柠。新话题后路由不应再看到上一话题的提问
    assert "青柠的抽检比例" in prompts[1] and "青柠的抽检比例" not in prompts[-1]
