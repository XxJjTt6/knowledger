"""飞书连通测试：用长连接收消息，原样回一句话。

用途：
1. 飞书开发者后台"事件与回调"保存"长连接"方式时，本地必须有长连接程序在线，先运行本脚本。
2. 验证机器人能收能发。

运行（在 knowledger 目录下）：
    .venv\\Scripts\\python -m adapters.feishu_ping

需要 .env 里填好 FEISHU_APP_ID 和 FEISHU_APP_SECRET。按 Ctrl+C 退出。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import lark_oapi as lark
from lark_oapi.api.im.v1 import (P2ImMessageReceiveV1, ReplyMessageRequest,
                                 ReplyMessageRequestBody)
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger, P2CardActionTriggerResponse)


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


load_env(Path(__file__).resolve().parents[1] / ".env")
APP_ID = os.environ.get("FEISHU_APP_ID", "")
APP_SECRET = os.environ.get("FEISHU_APP_SECRET", "")
if not APP_ID or not APP_SECRET:
    sys.exit("请先在 knowledger/.env 里填写 FEISHU_APP_ID 和 FEISHU_APP_SECRET")

client = lark.Client.builder().app_id(APP_ID).app_secret(APP_SECRET).build()
seen: set[str] = set()


def on_message(data: P2ImMessageReceiveV1) -> None:
    msg = data.event.message
    if msg.message_id in seen:          # 飞书超时会重推，按消息 id 去重
        return
    seen.add(msg.message_id)
    try:
        text = json.loads(msg.content).get("text", "")
    except Exception:
        text = "(非文本消息)"
    print(f"收到 [{msg.chat_type}] {text}")
    body = ReplyMessageRequestBody.builder() \
        .content(json.dumps({"text": f"连通测试成功，我收到了：{text}"}, ensure_ascii=False)) \
        .msg_type("text").build()
    resp = client.im.v1.message.reply(
        ReplyMessageRequest.builder().message_id(msg.message_id).request_body(body).build())
    if not resp.success():
        print(f"回复失败：code={resp.code} msg={resp.msg}（常见原因：没开发送消息权限，或改了权限没重新发版）")


def on_card(data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
    print("收到卡片回调：", lark.JSON.marshal(data.event.action))
    return P2CardActionTriggerResponse({"toast": {"type": "success", "content": "卡片回调已收到"}})


handler = lark.EventDispatcherHandler.builder("", "") \
    .register_p2_im_message_receive_v1(on_message) \
    .register_p2_card_action_trigger(on_card) \
    .build()

if __name__ == "__main__":
    print("长连接启动中……看到 connected 字样后，去飞书后台保存长连接配置，再给机器人发消息。")
    lark.ws.Client(APP_ID, APP_SECRET, event_handler=handler, log_level=lark.LogLevel.INFO).start()
