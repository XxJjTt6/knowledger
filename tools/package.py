"""打包代码：只收录版本库里跟踪的文件（不含 .env、虚拟环境、测评原始输出），并做一次密钥扫描。

    python tools/package.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "交付" / "knowledger_代码.zip"
EXCLUDE = {"docs/你的待办.md"}                      # 内部待办，不给评委
EXCLUDE_PREFIX = ("交付/",)                         # 参赛文档单独提交，代码包里不再重复放大文件


def main() -> int:
    files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8").split("\0")
    files = [f for f in files if f and f not in EXCLUDE and not f.startswith(EXCLUDE_PREFIX)]
    # 密钥扫描：.env 里的每个值都不得出现在要打包的文件里
    secrets = []
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = (x.strip().strip('"') for x in line.split("=", 1))
                if re.search(r"KEY|SECRET|TOKEN", k) and len(v) >= 8:
                    secrets.append(v)
    leaks = []
    for f in files:
        p = ROOT / f
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        leaks += [f for s in secrets if s in text]
    if leaks:
        print("发现疑似密钥，停止打包：", sorted(set(leaks)))
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            if (ROOT / f).exists():
                z.write(ROOT / f, f"knowledger/{f}")
    print(f"已打包 {len(files)} 个文件 → {OUT}（{os.path.getsize(OUT) / 1024 / 1024:.1f} MB），密钥扫描 {len(secrets)} 项未命中")
    # 提交包：提交页要求 demo、说明文档、演示视频打包为一个压缩包，命名为「姓名+所选赛题.zip」
    name = next((x.split("=", 1)[1] for x in sys.argv[1:] if x.startswith("--name=")), "姓名")
    bundle = OUT.parent / f"{name}+知识问答AgentHarness赛题.zip"
    for old in OUT.parent.glob("*+知识问答AgentHarness赛题.zip"):
        old.unlink()
    (OUT.parent / "知识账本_赛题05_提交包.zip").unlink(missing_ok=True)
    readme = "\n".join(["提交内容",
                        "01_说明文档：知识账本_参赛文档.pdf（Word 版同名 .docx）",
                        "02_demo：knowledger/ 完整可运行代码，运行方式见 knowledger/README.md",
                        "03_演示视频：知识账本_演示视频.mp4",
                        "代码仓库：https://github.com/XxJjTt6/knowledger", ""])
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("00_提交说明.txt", readme)
        for n in ("知识账本_参赛文档.pdf", "知识账本_参赛文档.docx"):
            if (OUT.parent / n).exists():
                z.write(OUT.parent / n, f"01_说明文档/{n}")
        for f in files:
            if (ROOT / f).exists():
                z.write(ROOT / f, f"02_demo/knowledger/{f}")
        if (OUT.parent / "知识账本_演示视频.mp4").exists():
            z.write(OUT.parent / "知识账本_演示视频.mp4", "03_演示视频/知识账本_演示视频.mp4")
    mb = os.path.getsize(bundle) / 1024 / 1024
    print(f"提交包 → {bundle}（{mb:.1f} MB，{'未超过' if mb <= 100 else '超过'} 100 MB 上限）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
