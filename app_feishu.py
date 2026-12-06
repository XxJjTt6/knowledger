"""飞书渠道入口：用长连接把"驭知"机器人（飞书测试应用显示名：知识账本）接到 Harness 上。

用法（在 knowledger 目录下）：
    .venv/Scripts/python app_feishu.py                 # 使用 .env 里配置的模型
    .venv/Scripts/python app_feishu.py --offline       # 不调用模型，回答走保底模板（验证链路用）

需要 .env 里填好 FEISHU_APP_ID、FEISHU_APP_SECRET。飞书开发者后台需要：
    事件配置：订阅方式选"长连接"，添加事件 im.message.receive_v1
    回调配置：订阅方式选"长连接"，添加回调 card.action.trigger（卡片回传交互，不带"旧"字的那个）
注意：长连接是集群模式，同一个应用只开一个进程，否则消息会随机落到其中一个。按 Ctrl+C 退出。
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime
from pathlib import Path

from adapters.feishu_channel import FeishuChannel, LarkApi
from core.kb.store import KB_DIR, ROOT, KnowledgeBase, load_raw_docs, load_registry
from core.llm import OfflineLLM, OpenAICompatLLM, load_env
from core.runtime.engine import Engine, load_config
from core.runtime.state import StateStore


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default="2026-12-02", help="把哪一天当作'今天'（与样例语料的时间线对齐，演示统一用 2026-12-02）")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--cards", default=None, help="卡片目录；默认 kb/cards，为空时用 eval/gold_cards")
    args = ap.parse_args()

    load_env()
    app_id, secret = os.environ.get("FEISHU_APP_ID", ""), os.environ.get("FEISHU_APP_SECRET", "")
    if not app_id or not secret:
        sys.exit("请先在 knowledger/.env 里填写 FEISHU_APP_ID 和 FEISHU_APP_SECRET")

    cards_dir = Path(args.cards) if args.cards else KB_DIR / "cards"
    if not any(cards_dir.rglob("*.md")):
        cards_dir = ROOT / "eval" / "gold_cards"
    kb = KnowledgeBase.load(cards_dir)
    cfg = load_config()
    llm = OfflineLLM() if args.offline else OpenAICompatLLM(cfg[0]["models"])
    today = date.fromisoformat(args.as_of)
    db = ROOT / "runs" / "state.sqlite"
    engine = Engine(kb, load_registry(), llm, StateStore(db), config=cfg,
                    clock=lambda: datetime.combine(today, datetime.now().time()))
    titles = {k: str(d.meta.get("title", "")) for k, d in load_raw_docs().items()}
    channel = FeishuChannel(engine, LarkApi(app_id, secret), fast_store=StateStore(db), doc_titles=titles)
    channel.start_worker()

    import lark_oapi as lark
    from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

    handler = lark.EventDispatcherHandler.builder("", "") \
        .register_p2_im_message_receive_v1(channel.on_message) \
        .register_p2_card_action_trigger(lambda d: P2CardActionTriggerResponse(channel.on_card_action(d))) \
        .build()
    print(f"驭知已启动｜卡片 {len(kb.cards)} 张（{cards_dir.relative_to(ROOT)}）｜"
          f"{'离线模式' if args.offline else '在线模式'}｜今天按 {today} 计｜知识版本 {engine.kb_ver}")
    lark.ws.Client(app_id, secret, event_handler=handler, log_level=lark.LogLevel.INFO).start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
