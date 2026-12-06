"""生成演示视频：飞书真机截图 + 闭环演示的真实运行输出 + 中文语音解说。

    python tools/make_video.py           # 输出 交付/知识账本_演示视频.mp4

画面中的终端内容逐字取自 docs/证据/闭环演示/闭环演示记录.md（tools/loop_demo.py 的原样输出），
飞书画面取自 交付/图/ 下的真机截图；解说由 Windows 自带的中文语音合成（Microsoft Huihui）。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
FIG = ROOT / "交付" / "图"
LOOP = ROOT / "docs" / "证据" / "闭环演示"
OUT = ROOT / "交付" / "知识账本_演示视频.mp4"
W, H = 1920, 1080
FONT = "C:/Windows/Fonts/msyh.ttc"
FONT_B = "C:/Windows/Fonts/msyhbd.ttc"
INK, MUTED, ACCENT, BG, TERM_BG, TERM_INK = "#1F2328", "#6B7280", "#2F5FA7", "#F7F9FC", "#0F172A", "#E2E8F0"


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_B if bold else FONT, size)


def wrap(draw: ImageDraw.ImageDraw, text: str, f: ImageFont.FreeTypeFont, width: int) -> list[str]:
    out = []
    for para in text.split("\n"):
        line = ""
        for ch in para:
            if draw.textlength(line + ch, font=f) > width:
                out.append(line)
                line = ch
            else:
                line += ch
        out.append(line)
    return out


def frame(title: str, step: str = "") -> tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 120], fill="white")
    d.rectangle([0, 118, W, 122], fill=ACCENT)
    d.text((80, 30), title, font=font(48, True), fill=INK)
    if step:
        d.text((W - 80 - d.textlength(step, font=font(30)), 44), step, font=font(30), fill=MUTED)
    d.text((80, H - 56), "知识账本 · 为多项目并行团队构建的知识问答 Agent Harness", font=font(24), fill=MUTED)
    return im, d


def slide_title() -> Image.Image:
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 24, H], fill=ACCENT)
    d.text((160, 330), "知识账本", font=font(120, True), fill=INK)
    d.text((160, 500), "为多项目并行团队构建的知识问答 Agent Harness", font=font(56), fill=INK)
    d.text((160, 610), "先裁决，后回答 · 长在飞书里 · 闭环可回归", font=font(40), fill=ACCENT)
    d.text((160, 900), "演示内容：飞书真机截图与真实运行记录", font=font(30), fill=MUTED)
    return im


def slide_bullets(title: str, items: list[tuple[str, str]], step: str = "") -> Image.Image:
    im, d = frame(title, step)
    y = 210
    for head, body in items:
        d.rounded_rectangle([80, y, W - 80, y + 160], radius=18, fill="white", outline="#D7DEE8", width=2)
        d.text((120, y + 28), head, font=font(44, True), fill=ACCENT)
        for k, ln in enumerate(wrap(d, body, font(34), W - 280)[:2]):
            d.text((120, y + 90 + k * 44), ln, font=font(34), fill=INK)
        y += 190
    return im


def slide_image(title: str, img: Path, caption: str, step: str = "") -> Image.Image:
    im, d = frame(title, step)
    pic = Image.open(img).convert("RGB")
    box_w, box_h = W - 160, H - 120 - 170
    scale = min(box_w / pic.width, box_h / pic.height)
    pic = pic.resize((int(pic.width * scale), int(pic.height * scale)), Image.LANCZOS)
    x, y = (W - pic.width) // 2, 150 + (box_h - pic.height) // 2
    d.rectangle([x - 3, y - 3, x + pic.width + 3, y + pic.height + 3], fill="#D7DEE8")
    im.paste(pic, (x, y))
    d.text(((W - d.textlength(caption, font=font(30))) // 2, H - 110), caption, font=font(30), fill=MUTED)
    return im


def slide_terminal(title: str, lines: list[str], shown: int, step: str = "", note: str = "") -> Image.Image:
    im, d = frame(title, step)
    d.rounded_rectangle([80, 160, W - 80, H - 100], radius=16, fill=TERM_BG)
    for k, c in enumerate(("#F87171", "#FBBF24", "#34D399")):
        d.ellipse([110 + k * 36, 182, 132 + k * 36, 204], fill=c)
    f = font(28)
    y = 230
    for ln in lines[:shown]:
        for part in wrap(d, ln, f, W - 260):
            if y > H - 150:
                break
            color = "#93C5FD" if part.startswith(("$", "提问人")) else "#86EFAC" if part.startswith(("+", "✅")) \
                else "#FCA5A5" if part.startswith("~") else TERM_INK
            d.text((120, y), part, font=f, fill=color)
            y += 40
    if note:
        d.rounded_rectangle([W - 760, H - 200, W - 110, H - 125], radius=12, fill=ACCENT)
        d.text((W - 735, H - 186), note, font=font(30, True), fill="white")
    return im


def code_blocks(section: str) -> list[list[str]]:
    blocks, cur, inside = [], [], False
    for ln in section.splitlines():
        if ln.startswith("```"):
            if inside:
                blocks.append(cur)
                cur = []
            inside = not inside
            continue
        if inside:
            cur.append(ln)
    return blocks


def loop_material() -> dict:
    text = (LOOP / "闭环演示记录.md").read_text(encoding="utf-8")
    sec = {m.group(1): m.group(2) for m in re.finditer(r"## (\d)　[^\n]*\n(.*?)(?=\n## \d　|\Z)", text, re.S)}
    q_line = next(ln for ln in sec["1"].splitlines() if ln.startswith("提问人"))
    before = code_blocks(sec["1"])[0]
    after = code_blocks(sec["4"])[0]
    fb = json.loads("\n".join(code_blocks(sec["2"])[0]))[0]
    conf = json.loads("\n".join(code_blocks(sec["2"])[1]))[0]
    sync = code_blocks(sec["3"])[0]
    approve = code_blocks(sec["3"])[2]
    diff = (LOOP / "闭环演示_回归对比.md").read_text(encoding="utf-8").strip().splitlines()[-1]
    q = re.sub(r"[`*]", "", q_line)
    return {
        "before": [q, ""] + before,
        "update": [f"$ 反馈：{fb['kind']}（内容过期了） 运行 {fb['run_id']}",
                   f"$ 确认单 {conf['cid']} → 负责人 {conf['owner']}（{conf['status']}）", "",
                   "$ python -m ingest.cli sync kb/incoming/P3-08_敏感词库安全评审纪要.md"] + sync[:12]
                  + ["", "$ python -m ingest.cli approve PR-001 --by u_lixiang"] + approve,
        "after": [q, ""] + after + ["", "$ python -m eval.regression diff demo-before demo-after",
                                    re.sub(r"[*]", "", diff)],
    }


SCENES_TEXT = {
    "title": "大家好，这是赛题五的参赛作品：知识账本，一个为多项目并行团队构建的知识问答 Agent Harness。接下来几分钟，展示它如何在飞书里先裁决、后回答，并完成知识更新的完整闭环。",
    "problem": "在多项目并行的团队里，问答最常见的错误不是找不到资料，而是四类判断错误：把别的项目的规定当成本项目的，用已经被取代的旧规则，把群聊里的提议当成决议，以及证据不够时自己编一个答案。",
    "arch": "知识账本的核心主张是先裁决，后回答。每张知识卡片带四个坐标：适用范围、生效状态、生效时间和证据等级。一次提问经过十三个阶段，其中只有四处调用模型；范围判断、证据裁决和输出校验都由确定性代码完成，七种回答行为由决策表决定。",
    "answer": "这是飞书真机上的回答卡。青柠运营询问人工抽检比例，系统给出当前生效的百分之十和生效日期，说明试运行期的旧规则已经结束，并把群里提议的百分之十五单独标为待确认。每条结论都附有出处、状态和证据等级，底部五个按钮收集反馈。",
    "clarify": "当问题没有指明项目、而且各项目规定不同时，系统先探测再反问，给出项目按钮和一键对比；如果只有一个项目有相关规定，系统直接回答，不打扰用户。",
    "loop1": "下面是一次连续跑通的闭环，全部使用真实模型。知识库处于更新之前的版本，橙果运营询问敏感词库版本，系统回答当前使用 v2，并提示切换到 v3 仍待确认。",
    "loop2": "提问人点击内容过期了和找负责人，系统写入反馈表，并给橙果负责人李想生成确认单。李想带来最新的安全评审纪要，接入流水线自动抽取、把关和比对，生成取代旧卡的变更提案；负责人审核通过，Git 自动提交新的知识版本。",
    "loop3": "同一个人再次提问，答案精准切换为自十一月三十日起使用 v3，并列出被取代的旧规则。十道回归题中，该变化的两题全部切换，其余规则保持稳定。",
    "eval": "测评包含七十道题、十个类别，对比裸模型和把全部材料塞进上下文的强基线，每题运行三遍，开发集与留出集分离。开发集上，优化后的 Harness 以三十三题达到最高通过率。",
    "highlight": "在最考验判断力的场景中，Harness 优势明显：规则冲突通过十五题，强基线八题；证据不全二十一题，强基线十八题；对抗与注入九题全部通过。二百一十次回答零权限泄漏，tokens 比强基线少百分之二十二到三十五。",
    "end": "面向团队级使用，知识账本提供三阶段演进路线、清晰的维护分工、版本回退与自动回归，并以固定的证据预算在规模扩张时保障质量和成本。感谢观看。",
}


def tts(texts: dict[str, str], out_dir: Path) -> dict[str, float]:
    jobs = []
    for k, t in texts.items():
        (out_dir / f"{k}.txt").write_text(t, encoding="utf-8")
        jobs.append(k)
    ps = out_dir / "tts.ps1"
    ps.write_text("""
param([string]$dir, [string]$names)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Huihui Desktop')
$s.Rate = 1
foreach ($n in $names.Split(',')) {
  $t = [System.IO.File]::ReadAllText((Join-Path $dir "$n.txt"), [System.Text.Encoding]::UTF8)
  $p = New-Object System.Speech.Synthesis.PromptBuilder
  $p.AppendBreak([TimeSpan]::FromMilliseconds(400))
  $p.AppendText($t)
  $p.AppendBreak([TimeSpan]::FromMilliseconds(900))
  $s.SetOutputToWaveFile((Join-Path $dir "$n.wav"))
  $s.Speak($p)
}
$s.SetOutputToNull()
""", encoding="utf-8-sig")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps),
                    "-dir", str(out_dir), "-names", ",".join(jobs)], check=True)
    dur = {}
    for k in jobs:
        with wave.open(str(out_dir / f"{k}.wav")) as w:
            dur[k] = w.getnframes() / w.getframerate()
    return dur


def main() -> int:
    import imageio_ffmpeg
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    tmp = Path(tempfile.mkdtemp(prefix="kl_video_"))
    dur = tts(SCENES_TEXT, tmp)
    m = loop_material()
    frames: list[tuple[Image.Image, float]] = []

    def static(img: Image.Image, key: str) -> None:
        frames.append((img, dur[key]))

    def typed(title: str, lines: list[str], key: str, step: str, note: str = "") -> None:
        n = len(lines)
        steps = min(n, 24)
        per = dur[key] * 0.75 / steps
        for i in range(1, steps + 1):
            frames.append((slide_terminal(title, lines, round(n * i / steps), step), per))
        frames.append((slide_terminal(title, lines, n, step, note), dur[key] * 0.25))

    static(slide_title(), "title")
    static(slide_bullets("问题：团队知识问答最常见的四类错误", [
        ("范围错", "把 A 项目的规定当成 B 项目的"),
        ("版本错", "沿用已经被取代的旧规则"),
        ("状态错", "把群聊里的提议当成既定决议"),
        ("无依据", "证据不够时自己补一个答案")]), "problem")
    static(slide_image("先裁决，后回答：13 个阶段，4 处调用模型", FIG / "图1_系统架构.png",
                       "橙色阶段调用模型，其余为确定性代码"), "arch")
    static(slide_image("飞书真机：回答卡", FIG / "图7_飞书_回答卡与反馈.png",
                       "结论 + 变更说明 + 待确认 + 依据 + 裁决过程 + 反馈按钮"), "answer")
    static(slide_image("飞书真机：先探后问的澄清卡", FIG / "图8_飞书_澄清卡.png",
                       "各项目规定不同 → 反问；只有一个项目有规定 → 直接回答"), "clarify")
    typed("闭环 ①　问答：更新前", m["before"], "loop1", "接入 → 问答", "当前 v2，v3 待确认")
    typed("闭环 ②　反馈 → 更新", m["update"], "loop2", "反馈 → 更新", "提案 PR-001 审核通过")
    typed("闭环 ③　问答：更新后 + 回归", m["after"], "loop3", "问答 → 回归", "答案切换为 v3，回归应变 2/2")
    static(slide_image("测评：70 题 · 10 类 · 两档基线 · 每题 3 遍", FIG / "图2_开发集分类别通过率.png",
                       "开发集：Harness 33/43，B1 31/43，B0 6/43"), "eval")
    static(slide_bullets("Harness 的优势场景（开发集 + 留出集，3 遍合计）", [
        ("规则冲突 15/18", "强基线 B1 8/18，裸模型 0/18"),
        ("证据不全 21/24", "强基线 B1 18/24，裸模型 0/24"),
        ("对抗与注入 9/9", "强基线 B1 6/9，裸模型 3/9"),
        ("零权限泄漏", "210 次回答零泄漏；tokens 比 B1 少 22%–35%")]), "highlight")
    static(slide_bullets("可持续演进", [
        ("三阶段路线", "试点 → 推广 → 规模化，每阶段有明确目标"),
        ("维护分工", "项目负责人每周约 30 分钟，知识管理员每周约 2 小时"),
        ("质量保障", "版本与回退、自动回归、体检巡检、反馈确认单"),
        ("规模化", "固定证据预算、权限前置、全链路留痕")]), "end")

    lst = []
    for i, (img, d) in enumerate(frames):
        f = tmp / f"f{i:04d}.png"
        img.save(f)
        lst.append(f"file '{f.as_posix()}'\nduration {d:.3f}")
    lst.append(f"file '{(tmp / f'f{len(frames) - 1:04d}.png').as_posix()}'")
    (tmp / "frames.txt").write_text("\n".join(lst) + "\n", encoding="utf-8")
    (tmp / "audio.txt").write_text("\n".join(f"file '{(tmp / f'{k}.wav').as_posix()}'" for k in SCENES_TEXT) + "\n",
                                   encoding="utf-8")
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(tmp / "audio.txt"),
                    str(tmp / "audio.wav")], check=True)
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(tmp / "frames.txt"),
                    "-i", str(tmp / "audio.wav"), "-vf", "fps=25,format=yuv420p", "-c:v", "libx264", "-crf", "23",
                    "-preset", "medium", "-c:a", "aac", "-b:a", "128k", "-shortest", str(OUT)], check=True)
    total = sum(dur.values())
    print(f"已生成 {OUT}（{total / 60:.1f} 分钟，{OUT.stat().st_size / 1024 / 1024:.1f} MB）")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
