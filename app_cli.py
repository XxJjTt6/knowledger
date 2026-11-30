"""命令行渠道：在终端里和 Harness 对话。

用法（在 knowledger 目录下）：
    .venv\\Scripts\\python app_cli.py --offline                    # 不需要密钥，回答用保底模板
    .venv\\Scripts\\python app_cli.py                              # 使用 .env 里配置的模型
    .venv\\Scripts\\python app_cli.py --user u_sunyue "橙果和版权方怎么分成？"

可选身份见 kb/registry.yaml 的 users（如 u_linxia 星闻运营、u_zhaoqing 青柠运营、u_sunyue 橙果运营、u_zhoulan 团队负责人）。
输入 /user u_xxx 切换身份，/as-of 2026-12-20 切换"当前日期"，/quit 退出。
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

from adapters.render_text import render
from core.kb.store import KB_DIR, ROOT, KnowledgeBase, load_registry
from core.llm import OfflineLLM, OpenAICompatLLM
from core.runtime.engine import Engine, Inbound, load_config
from core.runtime.state import StateStore




def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="?")
    ap.add_argument("--user", default="u_zhoulan")
    ap.add_argument("--as-of", default="2026-12-02", help="把哪一天当作'今天'（演示统一用 2026-12-02）")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--cards", default=None, help="卡片目录；默认 kb/cards，为空时用 eval/gold_cards")
    args = ap.parse_args()

    cards_dir = Path(args.cards) if args.cards else KB_DIR / "cards"
    if not any(cards_dir.rglob("*.md")):
        cards_dir = ROOT / "eval" / "gold_cards"
    kb = KnowledgeBase.load(cards_dir)
    cfg = load_config()
    llm = OfflineLLM() if args.offline else OpenAICompatLLM(cfg[0]["models"])
    as_of = {"d": date.fromisoformat(args.as_of)}
    clock = lambda: datetime.combine(as_of["d"], datetime.now().time())
    eng = Engine(kb, load_registry(), llm, StateStore(ROOT / "runs" / "state.sqlite"), config=cfg, clock=clock)
    user = {"u": args.user}
    print(f"卡片 {len(kb.cards)} 张（{cards_dir.relative_to(ROOT)}）｜{'离线模式' if args.offline else '在线模式'}"
          f"｜身份 {user['u']}｜今天按 {as_of['d']} 计")

    def ask(text: str) -> None:
        r = eng.handle(Inbound(user["u"], text, session_key=f"cli:{user['u']}"))
        print(render(r) + "\n")

    if args.question:
        ask(args.question)
        return 0
    while True:
        try:
            text = input(f"{user['u']}> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not text:
            continue
        if text == "/quit":
            return 0
        if text.startswith("/user "):
            user["u"] = text.split(maxsplit=1)[1]
            print(f"已切换身份：{user['u']}")
            continue
        if text.startswith("/as-of "):
            as_of["d"] = date.fromisoformat(text.split(maxsplit=1)[1])
            print(f"今天按 {as_of['d']} 计")
            continue
        ask(text)


if __name__ == "__main__":
    sys.exit(main())
