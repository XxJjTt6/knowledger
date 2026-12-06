# 驭知 Rein

给大模型套上缰绳的团队知识问答 Agent Harness（赛题 05 参赛作品的代码）。Harness 的本义是马具与缰绳：驭知让大模型在代码裁决划定的范围内作答。设计说明、运行证据与测评结果见参赛文档《驭知_参赛文档》。

代码仓库：https://github.com/XxJjTt6/knowledger

> 仓库内的团队、项目、人名、数值全部是虚构的模拟材料。

## 一句话

知识以带"适用范围、生效状态、生效时间、证据等级"四个坐标的卡片存储；回答之前先用代码裁决（属于哪个项目、哪条此刻有效、证据够不够、有没有冲突），再让模型在裁决结果的约束下回答，最后用代码校验引用、范围、状态与数字。

## 五分钟上手

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

# 不需要任何密钥：离线模式（不调用模型，回答由保底模板生成，可看到裁决过程）
.venv\Scripts\python app_cli.py --offline --user u_linxia "星闻摘要最多多少字？"
.venv\Scripts\python app_cli.py --offline --user u_linxia "橙果和版权方怎么分成？"

# 自动化测试（不需要密钥）
.venv\Scripts\python -m pytest -q

# 知识库体检
.venv\Scripts\python -m core.kb.lint --as-of 2026-12-02
```

接入真实模型与飞书：复制 `.env.example` 为 `.env` 并填写（答题模型、评审模型、飞书测试应用凭证），然后：

```powershell
.venv\Scripts\python app_cli.py --user u_zhaoqing "青柠听书的人工抽检比例是多少？"   # 命令行，真实模型
.venv\Scripts\python app_feishu.py                                                    # 飞书机器人（长连接）
```

## 复现测评

```powershell
.venv\Scripts\python -m eval.run B0 --label b0 --runs 3 --split dev     # 裸模型
.venv\Scripts\python -m eval.run B1 --label b1 --runs 3 --split dev     # 全部材料塞进上下文
.venv\Scripts\python -m eval.run H2 --label h2 --runs 3 --split dev     # Harness（当前版本）
.venv\Scripts\python -m eval.report b0 b1 h2 --split dev                # 汇总表
.venv\Scripts\python -m eval.report --pair b1 h2 --split dev            # 同题配对
.venv\Scripts\python -m eval.crosscheck b1 h2                           # 第二评审模型交叉核对

# 留出集（只在冻结版本上运行）；--max-run 1 只统计第 1 遍
.venv\Scripts\python -m eval.run H2 --label h2-test --runs 3 --split test
.venv\Scripts\python -m eval.report b0-test b1-test h2-test --split test --max-run 1
.venv\Scripts\python -m eval.regression diff kb-v1 kb-v2                # 知识更新前后的回归对比
```

已经跑出的结果在 `eval/reports/`；原始输出与每题的运行记录写在 `eval/results/`（体积较大，未纳入版本库，可用上面的命令重新生成）。

## 知识更新闭环

一键跑通"接入—问答—反馈—更新—回归"（需要模型密钥；在临时副本中运行，不改动本仓库；约 6 分钟）：

```powershell
.venv\Scripts\python tools/loop_demo.py      # 记录写到 docs/证据/闭环演示/
```

也可以手动逐步操作。下面的命令会修改 `kb/cards/` 并做 Git 提交，请在副本上尝试。

```powershell
.venv\Scripts\python -m ingest.cli sync <新文档路径>                    # 抽取 → 把关 → 比对 → 生成提案
.venv\Scripts\python -m ingest.cli list --diff                          # 查看提案差异
.venv\Scripts\python -m ingest.cli approve <提案编号> --by u_lixiang --tag kb-v3   # 负责人审核通过并打标签
.venv\Scripts\python -m ingest.cli rollback kb-v1 --by u_linxia         # 按标签回退
```

本次闭环实际接入的是 `kb/raw/p3/P3-08_敏感词库安全评审纪要.md`，产生提案 PR-001，通过后生成 `kb-v2`。

## 目录

```
core/                 Harness 核心（不依赖飞书）
  harness.yaml        一份配置声明全部行为：模型分工、Prompt 版本、检索、裁决、护栏、预算
  runtime/engine.py   13 个阶段的编排；S4 先探后问；中断与恢复
  runtime/policy.py   证据裁决与行为决策表
  runtime/state.py    运行对象、会话、确认单、提案、反馈
  context/evidence.py 证据包：按范围与状态分组、取代链
  guards/output.py    输出校验（引用、范围、状态、数字溯源）与保底模板
  kb/                 卡片读取、检索、体检
  prompts/ skills/    Prompt 与按意图加载的作业指导
ingest/               接入流水线：抽取、把关、比对、提案、审核、回退
adapters/             飞书渠道：卡片渲染、消息与按钮回调
kb/
  raw/                原文层：33 篇模拟文档
  cards/              卡片层（当前 kb-v2，43 张）
  registry.yaml       项目、成员、负责人与权限登记
eval/
  cases/              测试集（70 题）与回归题（10 题）
  gold_cards/         标准卡片集（kb-v1）
  run.py judge.py report.py crosscheck.py regression.py
  reports/            全部测评与回归报告
docs/
  陷阱设计表.md        18 个陷阱与 33 篇语料的设计
  证据/飞书/           飞书真机截图、后台日志、运行记录
  证据/闭环演示/       一次连续跑通的闭环记录（tools/loop_demo.py 生成）
  贡献日志.md          逐日记录的 AI 辅助与本人贡献
tests/                自动化测试
tools/                出图、文档、演示视频生成与打包脚本（依赖见 tools/requirements.txt）
交付/                 参赛文档（Word / PDF / Markdown）、图、演示视频与脚本
```

## 版本标记

| 标签 | 含义 |
|---|---|
| `kb-v1` | 标准卡片集（42 张） |
| `kb-v2` | 接入 P3-08 后的知识版本（43 张） |
| `h2-frozen` | 留出集终测所用的 Harness 版本 |
