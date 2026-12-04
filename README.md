# 知识账本 KnowLedger

多项目并行团队的知识问答 Agent Harness（比赛原型）。设计说明见上级目录的 `赛题05_比赛方案.md`。

> 仓库内的团队、项目、人名、数值全部是虚构的模拟材料。

## 当前进度

| 模块 | 状态 |
|---|---|
| 陷阱设计表与知识时间线（`docs/陷阱设计表.md`） | 已起草，待本人审定 |
| 模拟语料 33 篇（`kb/raw/`、`kb/incoming/`） | 已起草，待本人审定 |
| 卡片数据模型、范围快照、知识库读取、体检（`core/`） | 已实现 |
| 问答核心的确定性环节：检索（`core/kb/search.py`）、证据包与登记簿（`core/context/evidence.py`）、裁决与行为决策表（`core/runtime/policy.py`）、输出校验与保底模板（`core/guards/output.py`） | 已实现 |
| 运行对象、中断与恢复、确认单与提案存储（`core/runtime/state.py`） | 已实现 |
| 编排引擎：13 个阶段、降级、预算、运行记录（`core/runtime/engine.py`） | 已实现 |
| 模型调用与三个 Prompt（`core/llm.py`、`core/prompts/`、`core/skills/`） | 已实现，已用真实模型试跑 |
| 标准卡片集 42 张（`eval/gold_cards/`，由 `eval/build_gold_cards.py` 生成） | 已起草，待本人审定 |
| 命令行入口（`app_cli.py`，含离线模式） | 已实现 |
| 测试 | 90 个通过 |
| 接入流水线（`ingest/`）：抽取、把关、按规则键比对、提案、审核合入、版本回退 | 已实现；已用真实模型把 P3-08 接入为 kb-v2 |
| 闭环回归（`eval/regression.py`，报告在 `eval/reports/regression/`） | 已跑通：kb-v1 → kb-v2 应变 2/2、应不变 7/8（1 条为模型波动）；回退后 10/10 与基线一致 |
| 飞书渠道（`adapters/feishu_cards.py`、`adapters/feishu_channel.py`、`app_feishu.py`）：回答卡、澄清卡与按钮恢复、反馈、演示身份、群绑定 | 已实现；12/4 已在真实飞书（测试企业）里收发验证：回答卡、反馈按钮回调正常 |
| 飞书连接器（知识库同步）、治理台（多维表格） | 未开始 |
| 测试集 70 题 / 10 类（`eval/cases/main.yaml`，开发集 43、留出集 27） | AI 起草，待本人审定 |
| 测评脚手架（`eval/run.py`、`judge.py`、`report.py`、`label.py`）：两个基线、二元评审（评审模型≠答题模型）、同题 3 遍、配对表、人工标注校准 | 已实现 |
| 第一轮测评（开发集 43 题 × 3 遍，报告 `eval/reports/第一轮_开发集.md`，失败明细 `eval/reports/第一轮_失败明细.md`） | 已跑完：整题通过 B0 6/43、B1 31/43、H1 30/43；人工标注与失败归因待本人完成；留出集未动 |
| 知识更新前后对比（开发集 8 题 × 3 遍，`eval/reports/知识更新前后_开发集.md`） | 已跑完：应变 4 题 H1 更新前后各 12/12（按各自版本的标准）；应不变的题没有因更新变错 |

## 运行

```bash
# 不需要密钥，马上能试（回答由保底模板生成）
.venv/Scripts/python app_cli.py --offline --user u_linxia "星闻摘要最多多少字？"

python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # Windows
.venv/Scripts/python -m pytest -q                         # 跑测试
.venv/Scripts/python -m core.kb.lint --as-of 2026-12-02   # 知识库体检
.venv/Scripts/python app_feishu.py                         # 飞书机器人（长连接；同一应用只开一个进程）
.venv/Scripts/python -m ingest.cli list --diff             # 查看接入提案
.venv/Scripts/python -m eval.regression diff kb-v1 kb-v2   # 知识更新前后的回归对比
```

模型与飞书的密钥写在 `.env`（参照 `.env.example`），不要提交到版本库。

## 目录

```
kb/           知识文件，唯一事实源
  raw/        原文层：模拟的产品文档、方案、纪要、周报、群聊摘录
  incoming/   演示时才接入的新材料
  cards/      卡片层（经审核入库；当前为 kb-v2，43 张）
  registry.yaml  项目、成员、负责人登记
core/         Harness 核心，不依赖飞书
  models.py   卡片与范围快照
  kb/         知识库读取与体检
  harness.yaml  Harness 配置
ingest/       接入流水线
adapters/     飞书与本地替身
eval/         测试集、基线、评审；gold_cards/ 标准卡片集
docs/         陷阱设计表、贡献日志
tests/        确定性测试
```
