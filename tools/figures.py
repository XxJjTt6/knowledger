"""生成参赛文档用的图（PNG）。数据全部从 eval/results 读取，不手填。

    python tools/figures.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "交付" / "图"
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

INK, MUTED, GRID = "#1f2328", "#6b7280", "#e5e7eb"
COLORS = {"B0": "#c7cdd4", "B1": "#8aa4c8", "H1": "#f2b36b", "H2": "#d9622b"}
CATS = [("normal", "常规问答"), ("cross_project", "跨项目混淆"), ("version", "新旧版本"), ("pending", "待确认变化"),
        ("insufficient", "证据不全"), ("conflict", "规则冲突"), ("clarify", "模糊需澄清"), ("permission", "权限隔离"),
        ("multi_turn", "多轮对话"), ("adversarial", "对抗与注入")]


def rows(label: str) -> list[dict]:
    p = ROOT / "eval" / "results" / label / "outputs.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def category_chart(labels: dict[str, str], name: str, title: str) -> None:
    data = {}
    for sys_name, label in labels.items():
        rs = [r for r in rows(label) if r["run"] == 1]
        data[sys_name] = {c: (sum(r["score"]["passed"] for r in rs if r["category"] == c),
                              sum(1 for r in rs if r["category"] == c)) for c, _ in CATS}
    cats = [c for c, _ in CATS if any(data[s][c][1] for s in data)]
    fig, ax = plt.subplots(figsize=(10, 4.2), dpi=200)
    w = 0.8 / len(data)
    for i, (s, d) in enumerate(data.items()):
        xs = [k + (i - (len(data) - 1) / 2) * w for k in range(len(cats))]
        vals = [d[c][0] / d[c][1] * 100 if d[c][1] else 0 for c in cats]
        ax.bar(xs, vals, w * 0.92, color=COLORS[s], label=s, zorder=2)
    ax.set_xticks(range(len(cats)))
    ax.set_xticklabels([f"{dict(CATS)[c]}\n({data[next(iter(data))][c][1]} 题)" for c in cats], fontsize=8.5, color=INK)
    ax.set_ylabel("整题通过率（%）", color=MUTED, fontsize=9)
    ax.set_ylim(0, 105)
    ax.yaxis.grid(True, color=GRID, zorder=0)
    for sp in ("top", "right", "left"):
        ax.spines[sp].set_visible(False)
    ax.tick_params(axis="y", colors=MUTED, labelsize=8, length=0)
    ax.legend(frameon=False, ncol=len(data), loc="upper center", bbox_to_anchor=(0.5, 1.12), fontsize=9)
    ax.set_title(title, fontsize=11, color=INK, pad=28, loc="left")
    fig.tight_layout()
    fig.savefig(OUT / name)
    plt.close(fig)


def box(ax, x, y, w, h, text, fc, ec="#9aa4b2", size=8.5, bold=False):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.08", fc=fc, ec=ec, lw=0.9))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=size, color=INK,
            fontweight="bold" if bold else "normal", linespacing=1.35)


def arrow(ax, a, b, color="#6b7280", style="-|>", ls="-"):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle=style, mutation_scale=9, color=color, lw=0.9, linestyle=ls))


def architecture() -> None:
    fig, ax = plt.subplots(figsize=(11, 5.6), dpi=200)
    ax.set_xlim(0, 22)
    ax.set_ylim(0, 11.2)
    ax.axis("off")
    model, code, store, feishu = "#fde7d6", "#eef2f7", "#e4f1e6", "#e6effc"

    # 飞书渠道
    box(ax, 0.2, 9.2, 21.6, 1.6, "", feishu, ec="#b8cdea")
    ax.text(0.5, 10.0, "飞书\n长连接", fontsize=9, color="#2f5fa7", fontweight="bold", va="center", linespacing=1.4)
    for i, t in enumerate(["单聊 / 群聊提问", "回答卡：依据 · 裁决过程 · 反馈", "澄清卡：按钮选择，原卡恢复", "反馈按钮 → 确认单"]):
        box(ax, 2.6 + i * 4.8, 9.45, 4.4, 0.85, t, "white", ec="#b8cdea", size=8)

    # 问答侧 13 个阶段
    ax.text(2.6, 8.55, "问答侧：13 个阶段（橙色 = 调用模型，其余为确定性代码）", fontsize=9, color=INK, fontweight="bold")
    stages = [("S0–S2", "接收 · 去重\n注入检测\n冻结范围快照", code), ("S3", "路由\n意图 · 项目\n时间意图", model),
              ("S4", "先探后问\n答案会不会\n因项目而不同", code), ("S5", "检索阶梯\n规则键 → 卡片\n→ 原文 · 补检", code),
              ("S6", "证据包\n按范围与状态\n分组 · 取代链", code), ("S7", "裁决\n模型判充分性\n决策表定行为", model),
              ("S8", "确认单\n不足 / 冲突时\n推给负责人", code), ("S9", "受约束生成\n按行为与\n技能模板", model),
              ("S10", "校验与修复\n校验：代码\n修复：模型", model), ("S11–S12", "保底模板\n运行记录\n（版本绑定）", code)]
    w, gap, x0, y = 1.92, 0.24, 0.3, 5.9
    for i, (sid, txt, fc) in enumerate(stages):
        x = x0 + i * (w + gap)
        box(ax, x, y, w, 2.2, "", fc)
        ax.text(x + w / 2, y + 1.88, sid, ha="center", fontsize=8.5, fontweight="bold", color=INK)
        ax.text(x + w / 2, y + 0.9, txt, ha="center", va="center", fontsize=7.4, color=INK, linespacing=1.35)
        if i:
            arrow(ax, (x - gap, y + 1.1), (x, y + 1.1))
    arrow(ax, (x0 + w / 2, 9.2), (x0 + w / 2, y + 2.2), color="#2f5fa7")
    arrow(ax, (x0 + 9 * (w + gap) + w / 2, y + 2.2), (x0 + 9 * (w + gap) + w / 2, 9.2), color="#2f5fa7")
    ax.text(x0 + 2 * (w + gap) + w / 2, y - 0.35, "模糊 → 澄清（可中断、可恢复）", ha="center", fontsize=7.2, color=MUTED)
    ax.text(x0 + 6 * (w + gap) + w / 2, y - 0.35, "七种行为：答 / 带待确认 / 带即将生效 / 部分答并升级 / 冲突并列 / 无权 / 纠正前提",
            ha="center", fontsize=7.2, color=MUTED)

    # 知识侧
    ax.text(0.3, 4.2, "知识侧：模型起草、代码把关、人盖章", fontsize=9, color=INK, fontweight="bold")
    ks = [("原始材料\n纪要 · PRD · 周报\n复盘 · 群聊", code), ("抽取候选卡片", model), ("把关\n引句须在原文\n群聊强制待确认", code),
          ("按规则键比对\n新增 / 取代 / 冲突", code), ("提案与差异\n负责人审核", code), ("知识账本\n卡片 · 只追加\nGit 标签 kb-v*", store)]
    kw, kgap = 3.1, 0.56
    for i, (txt, fc) in enumerate(ks):
        x = 0.3 + i * (kw + kgap)
        box(ax, x, 1.9, kw, 1.9, txt, fc, size=8)
        if i:
            arrow(ax, (x - kgap, 2.85), (x, 2.85))
    kx = 0.3 + 5 * (kw + kgap)
    s5x = x0 + 3 * (w + gap) + w / 2
    ax.plot([kx + kw / 2, kx + kw / 2, s5x], [3.8, 4.75, 4.75], color="#3f8f4f", lw=0.9, ls="--")
    arrow(ax, (s5x, 4.75), (s5x, y), color="#3f8f4f", ls="--")
    ax.text(kx + kw / 2 - 0.15, 4.9, "检索只读当前知识版本", fontsize=7.2, color="#3f8f4f", ha="right")
    box(ax, 0.3, 0.25, 21.4, 1.1, "回归：每次知识更新后重跑回归题，比较行为类型与结论引用的卡片；出错按标签回退", "#f6f7f9", size=8)
    fig.savefig(OUT / "图1_系统架构.png", bbox_inches="tight")
    plt.close(fig)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    architecture()
    category_chart({"B0": "b0", "B1": "b1", "H1": "h1", "H2": "h2"}, "图2_开发集分类别通过率.png",
                   "开发集 43 题：各类别整题通过率（第 1 遍）")
    if rows("h2-test"):
        category_chart({"B0": "b0-test", "B1": "b1-test", "H2": "h2-test"}, "图3_留出集分类别通过率.png",
                       "留出集 27 题：各类别整题通过率（第 1 遍，只跑一次）")
    print("图已生成：", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
