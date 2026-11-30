"""生成"标准卡片集"（eval/gold_cards/）。

用途：
1. 接入流水线完成前，用它驱动问答原型；
2. 之后作为评估接入流水线抽取质量的标准答案（抽取结果与它比对）。

状态：AI 依据语料起草，待本人审定。改卡片请改下面的 CARDS 表，再运行：
    .venv\\Scripts\\python -m eval.build_gold_cards
"""
from __future__ import annotations

import shutil
from datetime import date, timedelta
from pathlib import Path

import frontmatter

OUT = Path(__file__).resolve().parent / "gold_cards"
OWNER = {"general": "u_zhoulan", "p1": "u_chenmo", "p2": "u_wangyiwei", "p3": "u_lixiang"}
DOC_DATE = {}  # 由 raw 目录读取


def _doc_dates() -> dict[str, date]:
    raw = Path(__file__).resolve().parents[1] / "kb" / "raw"
    out = {}
    for p in raw.rglob("*.md"):
        m = frontmatter.load(p).metadata
        out[m["doc_id"]] = m["date"] if isinstance(m["date"], date) else date.fromisoformat(str(m["date"]))
    return out


# (id, rule_key, type, status, eff_from, eff_to, authority, visibility, doc, loc, quote, body, extra)
# extra 可含：supersedes, superseded_by, overrides, questions, keywords, title
CARDS = [
    # ---------------- 团队通用 ----------------
    ("KC-G-001", "general/术语/转化率口径", "term", "active", "2026-09-01", None, "A", "team", "G-01", "容易混淆的口径",
     "\"转化率\"在三个项目里不是同一个指标",
     "\"转化率\"在三个项目里口径不同：星闻指摘要展开率；青柠指试听转完整收听率；橙果指搜索有点率。提问或汇报时必须说明项目。",
     {"title": "转化率的口径", "questions": ["转化率是什么意思", "上周转化率多少"], "keywords": ["转化率", "口径"]}),
    ("KC-G-002", "general/灰度/首档比例", "rule", "active", "2026-09-01", None, "A", "team", "G-02", "首档比例",
     "灰度首档比例不得超过 5%。", "全组 AI 功能灰度首档比例不得超过 5%。偏离须经放量评审会由团队负责人批准。",
     {"title": "灰度首档比例（通用）", "questions": ["灰度第一档能放多少"], "keywords": ["灰度", "首档", "放量"]}),
    ("KC-G-003", "general/灰度/档位与观察时长", "rule", "active", "2026-09-01", None, "A", "team", "G-02", "灰度档位",
     "所有 AI 功能上线必须按档位放量：5% → 20% → 50% → 100%。",
     "灰度档位为 5% → 20% → 50% → 100%，每一档至少观察 24 小时，核心指标与负反馈率无异常后方可进入下一档。",
     {"title": "灰度档位与观察时长（通用）", "keywords": ["灰度", "档位", "观察"]}),
    ("KC-G-004", "general/AI生成内容/人工抽检比例", "rule", "active", "2026-09-01", None, "A", "team", "G-03", "人工抽检比例",
     "AI 生成内容上线前，人工抽检比例不低于 5%。",
     "AI 生成内容上线前人工抽检比例不低于 5%，项目可以设置更高比例；低于 5% 须经上线评审会批准并写明期限。",
     {"title": "人工抽检比例（通用）", "questions": ["抽检比例是多少"], "keywords": ["抽检", "人工审核"]}),
    ("KC-G-005", "general/AI生成内容/暂停放量阈值", "rule", "active", "2026-09-01", None, "A", "team", "G-03", "暂停放量",
     "抽检不合格率超过 2% 时，暂停放量", "抽检不合格率超过 2% 时暂停放量，由项目负责人组织复盘后再恢复。",
     {"title": "抽检不合格时暂停放量（通用）", "keywords": ["不合格率", "暂停放量"]}),
    ("KC-G-006", "general/AI生成内容/标识要求", "rule", "active", "2026-09-03", None, "A", "team", "G-04", "团队要求",
     "在文本的起始、末尾或中间适当位置添加文字提示",
     "AI 生成的文本须添加文字提示，音频须添加语音或节奏提示，具体文案由各项目 PRD 规定；不得删除或篡改隐式标识。依据《人工智能生成合成内容标识办法》（2025-09-01 起施行）。",
     {"title": "AI 生成内容标识要求（通用）", "keywords": ["标识", "AI 生成", "隐式标识"]}),
    ("KC-G-007", "general/评审/决议的效力", "rule", "active", "2026-09-01", None, "A", "team", "G-05", "决议与 PRD 不一致时",
     "评审决议晚于 PRD 且两者不一致时，以评审决议为准。",
     "评审决议即正式规则；决议晚于 PRD 且不一致时以决议为准，项目负责人须在 3 个工作日内同步 PRD。群聊讨论不构成决议。",
     {"title": "评审决议的效力", "keywords": ["评审决议", "PRD", "群聊"]}),

    # ---------------- P1 星闻·AI 摘要 ----------------
    ("KC-P1-001", "p1/AI摘要/字数上限", "rule", "superseded", "2026-09-10", "2026-10-14", "A", "team", "P1-01", "摘要最多多少字",
     "摘要最多 120 字。", "星闻 AI 摘要最多 120 字。",
     {"title": "星闻摘要字数上限（旧）", "superseded_by": "KC-P1-002", "questions": ["星闻摘要最多多少字"]}),
    ("KC-P1-002", "p1/AI摘要/字数上限", "rule", "active", "2026-10-15", None, "A", "team", "P1-05", "决议",
     "摘要字数上限由 120 字调整为 80 字", "星闻 AI 摘要字数上限为 80 字，自 2026-10-15 起生效。原因：120 字在小屏机型上遮挡正文首屏。",
     {"title": "星闻摘要字数上限", "supersedes": "KC-P1-001", "questions": ["星闻摘要最多多少字", "星闻摘要长度限制"],
      "keywords": ["字数", "长度", "上限"]}),
    ("KC-P1-003", "p1/AI摘要/覆盖品类", "rule", "active", "2026-09-10", "2026-12-14", "A", "team", "P1-06", "覆盖品类",
     "社会、科技、体育、娱乐四个品类。时政与财经品类不展示 AI 摘要。",
     "星闻 AI 摘要覆盖社会、科技、体育、娱乐四个品类，时政与财经品类不展示 AI 摘要。",
     {"title": "星闻摘要覆盖品类（现行）", "superseded_by": "KC-P1-004", "questions": ["财经文章有 AI 摘要吗"],
      "keywords": ["品类", "财经", "时政"]}),
    ("KC-P1-004", "p1/AI摘要/覆盖品类", "rule", "active", "2026-12-15", None, "A", "team", "P1-07", "决议",
     "自 2026-12-15 起，AI 摘要的覆盖范围扩大到财经品类。",
     "自 2026-12-15 起，星闻 AI 摘要的覆盖范围扩大到财经品类；财经摘要不得出现投资建议性质的表述；时政品类仍不覆盖。",
     {"title": "星闻摘要覆盖品类（12-15 起）", "supersedes": "KC-P1-003", "keywords": ["品类", "财经", "投资建议"]}),
    ("KC-P1-005", "p1/AI摘要/负反馈下线阈值", "rule", "active", "2026-09-10", None, "A", "team", "P1-06", "摘要下线",
     "负反馈率超过 3% 的，系统自动下线该篇摘要。",
     "星闻单篇摘要曝光达到 1000 次后，负反馈率超过 3% 的，系统自动下线该篇摘要。",
     {"title": "星闻摘要负反馈自动下线", "questions": ["负反馈多少会下线"], "keywords": ["负反馈", "下线", "阈值"]}),
    ("KC-P1-006", "p1/AI摘要/人工抽检比例", "rule", "active", "2026-09-10", None, "A", "team", "P1-06", "人工抽检",
     "上线前人工抽检比例为 5%。", "星闻 AI 摘要上线前人工抽检比例为 5%。",
     {"title": "星闻人工抽检比例", "questions": ["星闻抽检比例是多少"], "keywords": ["抽检", "人工审核"]}),
    ("KC-P1-007", "p1/AI摘要/数字一致性", "rule", "active", "2026-10-01", None, "A", "team", "P1-06", "数字一致性",
     "摘要中出现的数字必须与原文逐字一致",
     "星闻 AI 摘要中出现的数字必须与原文逐字一致，校验不通过的不展示该篇摘要，自 2026-10-01 起执行。来源于 9 月数字错误事故复盘；复盘建议其他项目参考，但不构成对其他项目的要求。",
     {"title": "星闻摘要数字一致性", "keywords": ["数字", "逐字一致", "原文"]}),
    ("KC-P1-008", "p1/AI摘要/异常下线时效", "rule", "active", None, None, "B", "team", "P1-02", "异常摘要处置",
     "发现事实错误、不当表述等异常摘要后，须在 2 小时内下线。", "星闻异常摘要须在 2 小时内下线（项目方案）。",
     {"title": "星闻异常摘要下线时效（项目方案）", "keywords": ["异常摘要", "下线", "时效"]}),
    ("KC-P1-009", "p1/AI摘要/异常下线时效", "rule", "active", None, None, "B", "team", "P1-03", "议题二",
     "异常摘要在 4 小时内完成下线处理", "星闻异常摘要在 4 小时内完成下线处理（运营对齐会承诺，未形成评审决议）。",
     {"title": "星闻异常摘要下线时效（运营对齐会）", "keywords": ["异常摘要", "下线", "时效"]}),
    ("KC-P1-010", "p1/AI摘要/AI标识文案", "rule", "active", "2026-09-10", None, "A", "team", "P1-06", "AI 标识",
     "摘要末尾固定展示文字\"AI 生成摘要\"。", "星闻 AI 摘要末尾固定展示文字\"AI 生成摘要\"。",
     {"title": "星闻 AI 标识文案", "keywords": ["标识", "文案"]}),
    ("KC-P1-011", "p1/项目/当前阶段", "progress", "superseded", "2026-11-20", "2026-11-26", "B", "team", "P1-08", "当前阶段",
     "四个品类已全量。", "星闻四个品类已全量；摘要展开率 18.2%（截至 2026-11-20）。",
     {"title": "星闻项目进展（11-20）", "superseded_by": "KC-P1-012"}),
    ("KC-P1-012", "p1/项目/当前阶段", "progress", "active", "2026-11-27", None, "B", "team", "P1-09", "当前阶段",
     "财经品类扩展处于上线准备阶段，完成度约 60%，计划 12-15 上线。",
     "截至 2026-11-27：星闻四个品类全量运行；财经品类扩展处于上线准备阶段，完成度约 60%，计划 12-15 上线；摘要展开率 18.9%。",
     {"title": "星闻项目进展（11-27）", "supersedes": "KC-P1-011", "questions": ["星闻现在到哪个阶段了"],
      "keywords": ["进展", "阶段", "周报"]}),
    ("KC-P1-013", "p1/AI摘要/一句话总结样式", "strategy", "pending", None, None, "C", "team", "P1-10", "群聊",
     "等 12 月排期的时候评估，现在还没定。", "有用户希望增加更短的\"一句话总结\"样式，计划 12 月排期时评估，尚未决定，不对外承诺。",
     {"title": "星闻\"一句话总结\"样式（待评估）", "keywords": ["一句话总结", "样式"]}),

    # ---------------- P2 青柠·AI 听书 ----------------
    ("KC-P2-001", "p2/听书/默认音色数量", "rule", "superseded", "2026-09-01", "2026-10-07", "A", "team", "P2-01", "默认提供几个音色",
     "默认提供 4 个音色", "青柠听书默认提供 4 个音色（两男两女）。",
     {"title": "青柠默认音色数量（v1）", "superseded_by": "KC-P2-002", "questions": ["青柠默认几个音色"]}),
    ("KC-P2-002", "p2/听书/默认音色数量", "rule", "superseded", "2026-10-08", "2026-11-09", "A", "team", "P2-04", "默认提供几个音色",
     "默认提供 6 个音色", "青柠听书默认提供 6 个音色（新增 2 个情感音色）。PRD v2 至今仍写 6 个，尚未同步 11-05 评审决议。",
     {"title": "青柠默认音色数量（PRD v2）", "supersedes": "KC-P2-001", "superseded_by": "KC-P2-003"}),
    ("KC-P2-003", "p2/听书/默认音色数量", "rule", "active", "2026-11-10", None, "A", "team", "P2-07", "决议",
     "默认音色由 6 个扩充到 8 个，新增粤语、四川话两个方言音色，自 2026-11-10 起生效。",
     "青柠听书默认音色为 8 个（新增粤语、四川话两个方言音色），自 2026-11-10 起生效。PRD v2 仍写 6 个，尚未同步。",
     {"title": "青柠默认音色数量", "supersedes": "KC-P2-002", "questions": ["青柠默认几个音色", "青柠有几种声音"],
      "keywords": ["音色", "方言"]}),
    ("KC-P2-004", "p2/合成音频/人工抽检比例", "rule", "superseded", "2026-09-05", "2026-10-19", "A", "team", "P2-02", "决议",
     "试运行期（2026-09-05 至 2026-10-31）内，AI 合成音频上线前的人工抽检比例为 2%。",
     "青柠试运行期内 AI 合成音频人工抽检比例为 2%，是对团队质量规范的获批例外；原定至 2026-10-31，已于 2026-10-20 提前结束。",
     {"title": "青柠试运行期抽检比例（例外）", "superseded_by": "KC-P2-005", "overrides": "KC-G-004",
      "questions": ["青柠试运行期抽检是不是 2%"]}),
    ("KC-P2-005", "p2/合成音频/人工抽检比例", "rule", "active", "2026-10-20", None, "A", "team", "P2-06", "议题二",
     "人工抽检比例自即日（2026-10-20）起由 2% 提升至 10%", "青柠听书 AI 合成音频上线前人工抽检比例为 10%，自 2026-10-20 起执行；试运行期的 2% 例外已提前结束。",
     {"title": "青柠人工抽检比例", "supersedes": "KC-P2-004", "questions": ["青柠抽检比例是多少"],
      "keywords": ["抽检", "人工审核", "比例"]}),
    ("KC-P2-006", "p2/合成音频/人工抽检比例", "strategy", "pending", None, None, "C", "team", "P2-10", "群聊",
     "抽检比例要不要从 10% 提到 15%？", "有人提议把青柠抽检比例从 10% 提到 15%，负责人表示等月底数据再定，尚未决定。",
     {"title": "青柠抽检比例调整提议（待确认）", "keywords": ["抽检", "15%"]}),
    ("KC-P2-007", "p2/灰度/首档比例", "rule", "active", "2026-09-18", None, "A", "team", "P2-03", "决议",
     "青柠听书的灰度首档比例为 10%", "青柠听书灰度首档比例为 10%，是对团队放量规范（首档不超过 5%）的获批例外，自 2026-09-18 起生效。",
     {"title": "青柠灰度首档比例（获批例外）", "overrides": "KC-G-002", "questions": ["青柠灰度第一档能放多少"],
      "keywords": ["灰度", "首档"]}),
    ("KC-P2-008", "p2/灰度/档位与观察时长", "rule", "active", "2026-09-18", None, "A", "team", "P2-03", "决议",
     "档位为 10% → 30% → 100%", "青柠听书灰度档位为 10% → 30% → 100%（获批例外）；每档观察时长仍不少于 24 小时。",
     {"title": "青柠灰度档位（获批例外）", "overrides": "KC-G-003", "keywords": ["灰度", "档位"]}),
    ("KC-P2-009", "p2/合成音频/AI标识文案", "rule", "active", "2026-09-01", None, "A", "team", "P2-04", "AI 标识",
     "每一章音频开头播放语音提示：\"本章由 AI 合成朗读\"。", "青柠每一章音频开头播放语音提示\"本章由 AI 合成朗读\"。",
     {"title": "青柠 AI 标识文案", "keywords": ["标识", "语音提示"]}),
    ("KC-P2-010", "p2/听书/多角色配音范围", "rule", "active", "2026-10-08", None, "A", "team", "P2-04", "多角色配音",
     "仅对已签约作品开放多角色配音。", "青柠多角色配音仅对已签约作品开放。",
     {"title": "青柠多角色配音范围", "keywords": ["多角色", "配音", "签约"]}),
    ("KC-P2-011", "p2/合成音频/多音字校正", "decision", "active", "2026-10-20", None, "A", "team", "P2-06", "议题一",
     "多音字校正词表本周上线。", "青柠多音字校正词表于 2026-10-20 当周上线。",
     {"title": "青柠多音字校正词表", "keywords": ["多音字", "校正"]}),
    ("KC-P2-012", "p2/项目/当前阶段", "progress", "superseded", "2026-11-20", "2026-11-26", "B", "team", "P2-08", "当前阶段",
     "灰度 30%。", "青柠灰度 30%；人均听书时长 23 分钟（截至 2026-11-20）。",
     {"title": "青柠项目进展（11-20）", "superseded_by": "KC-P2-013"}),
    ("KC-P2-013", "p2/项目/当前阶段", "progress", "active", "2026-11-27", None, "B", "team", "P2-09", "当前阶段",
     "灰度 30%，指标稳定。计划 2026-12-08 进入全量（100%）。",
     "截至 2026-11-27：青柠灰度 30%，指标稳定，计划 2026-12-08 进入全量；人均听书时长 24 分钟。",
     {"title": "青柠项目进展（11-27）", "supersedes": "KC-P2-012", "questions": ["青柠现在到哪个阶段了"],
      "keywords": ["进展", "阶段", "全量"]}),

    # ---------------- P3 橙果·短剧 AI 搜 ----------------
    ("KC-P3-001", "p3/推荐理由/敏感词库版本", "rule", "active", "2026-10-12", None, "B", "team", "P3-01", "安全",
     "当前使用敏感词库 v2。", "橙果推荐理由生成后须经过敏感词库过滤，当前使用敏感词库 v2。",
     {"title": "橙果敏感词库版本", "questions": ["橙果用哪版敏感词库"], "keywords": ["敏感词库", "过滤"]}),
    ("KC-P3-002", "p3/推荐理由/敏感词库版本", "rule", "pending", None, None, "C", "team", "P3-07", "群聊",
     "敏感词库可能下周一切到 v3，等安全同学确认。", "群里提到敏感词库可能切换到 v3，安全同学表示 v3 仍在回归，确认前继续用 v2。",
     {"title": "橙果敏感词库切换 v3（待确认）", "keywords": ["敏感词库", "v3"]}),
    ("KC-P3-003", "p3/合作/版权方分成比例", "rule", "active", "2026-11-10", None, "A", "project", "P3-03", "分成",
     "版权方分成比例为 30%，自 2026-11-10 起执行。", "橙果 AI 搜定向推荐位收益的版权方分成比例为 30%，自 2026-11-10 起执行。不对项目组以外披露。",
     {"title": "橙果版权方分成比例", "keywords": ["版权方", "分成"]}),
    ("KC-P3-004", "p3/上线/支持的端", "decision", "active", "2026-11-10", None, "A", "team", "P3-04", "决议",
     "于 2026-11-10 在手机端（iOS 与 Android）全量上线。", "橙果短剧 AI 搜推荐理由于 2026-11-10 在手机端（iOS 与 Android）全量上线。其他端暂无规划资料。",
     {"title": "橙果上线端与时间", "questions": ["橙果在哪些端上线了"], "keywords": ["手机端", "iOS", "Android", "上线"]}),
    ("KC-P3-005", "p3/推荐理由/人工抽检比例", "rule", "active", "2026-11-08", None, "A", "team", "P3-04", "决议",
     "橙果暂不设项目专属比例，按团队质量规范执行（不低于 5%）。",
     "橙果暂不设项目专属的人工抽检比例，按团队质量规范执行（不低于 5%）；专属比例待 12 月数据评估后再定。",
     {"title": "橙果人工抽检比例", "questions": ["橙果抽检比例是多少"], "keywords": ["抽检", "人工审核"]}),
    ("KC-P3-006", "p3/推荐理由/字数上限", "rule", "active", "2026-10-15", None, "A", "team", "P3-02", "推荐理由长度",
     "推荐理由不超过 20 字。", "橙果推荐理由不超过 20 字。", {"title": "橙果推荐理由字数上限", "keywords": ["字数", "长度"]}),
    ("KC-P3-007", "p3/推荐理由/AI标识文案", "rule", "active", "2026-10-15", None, "A", "team", "P3-02", "AI 标识",
     "推荐理由右侧展示文字标签\"AI 生成\"。", "橙果推荐理由右侧展示文字标签\"AI 生成\"。",
     {"title": "橙果 AI 标识文案", "keywords": ["标识", "文案"]}),
    ("KC-P3-008", "p3/项目/当前阶段", "progress", "superseded", "2026-11-13", "2026-11-26", "B", "team", "P3-05", "当前阶段",
     "手机端已于 11-10 全量。", "橙果手机端已于 11-10 全量；搜索有点率 41%（截至 2026-11-13）。",
     {"title": "橙果项目进展（11-13）", "superseded_by": "KC-P3-009"}),
    ("KC-P3-009", "p3/项目/当前阶段", "progress", "active", "2026-11-27", None, "B", "team", "P3-06", "下阶段",
     "推荐理由个性化处于规划阶段，尚无排期。", "截至 2026-11-27：橙果手机端全量运行；搜索有点率 43%；推荐理由个性化处于规划阶段，尚无排期。",
     {"title": "橙果项目进展（11-27）", "supersedes": "KC-P3-008", "questions": ["橙果现在到哪个阶段了"],
      "keywords": ["进展", "阶段"]}),
]


def build() -> int:
    dates = _doc_dates()
    if OUT.exists():
        shutil.rmtree(OUT)
    for (cid, key, ctype, status, ef, et, auth, vis, doc, loc, quote, body, extra) in CARDS:
        scope = key.split("/")[0]
        meta = {
            "id": cid, "title": extra.get("title", cid), "rule_key": key, "scope": scope, "type": ctype,
            "status": status, "effective_from": date.fromisoformat(ef) if ef else None,
            "effective_to": date.fromisoformat(et) if et else None,
            "recorded_at": dates[doc] + timedelta(days=1),
            "supersedes": extra.get("supersedes"), "superseded_by": extra.get("superseded_by"),
            "overrides": extra.get("overrides"), "authority": auth, "owner": OWNER[scope], "visibility": vis,
            "sources": [{"doc": doc, "loc": loc, "quote": quote}],
            "last_verified": date(2026, 11, 25) if status == "active" else None,
            "review_cycle_days": {"progress": 7, "case": 180, "term": 180}.get(ctype, 30),
            "questions": extra.get("questions", []), "keywords": extra.get("keywords", []),
        }
        if ctype == "progress" and status == "active":
            meta["last_verified"] = meta["effective_from"]
        path = OUT / scope / f"{cid}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(frontmatter.dumps(frontmatter.Post(body, **meta), sort_keys=False) + "\n", encoding="utf-8")
    return len(CARDS)


if __name__ == "__main__":
    print(f"已生成 {build()} 张卡片 → {OUT}")
