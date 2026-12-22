# -*- coding: utf-8 -*-
"""生成工单沉淀卡索引 kb/sink_cards/INDEX.md（按设计不进向量库，仅供人浏览）。

沉淀卡来源：归档审核通过后落盘的 kb/sink_cards/*.md（一卡一文件）。
用法：python ai/scripts/kb_sink_index.py [--kb-root D:/Code/OpenRobotService_Data/kb]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

DEFAULT_KB = Path(r"D:/Code/OpenRobotService_Data/kb")


def build_index(sink_dir: Path) -> str:
    rows = []
    for p in sorted(sink_dir.glob("*.md")):
        if p.name == "INDEX.md":
            continue
        text = p.read_text(encoding="utf-8")
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), p.stem)
        title = first.lstrip("# ").strip() or p.stem
        m = re.search(r"审核时间[:：]\s*([0-9\- :]+)", text)
        reviewed = m.group(1).strip() if m else ""
        rows.append((title, p.name, reviewed))
    lines = [
        "# 工单沉淀卡索引（自动生成，勿手改）",
        "",
        f"共 {len(rows)} 张。本目录为留档浏览用途，**不进问答检索**；"
        "可检索的知识补充在服务器 `team/kb_supplement/`（由知识补充审核流单卡 upsert 入 team 集合）。",
        "",
        "| 标题 | 文件 | 审核时间 |",
        "|---|---|---|",
    ]
    for title, name, reviewed in rows:
        lines.append(f"| {title.replace('|', '/')} | [{name}]({name}) | {reviewed} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb-root", type=Path, default=DEFAULT_KB)
    args = ap.parse_args()
    sink_dir = args.kb_root / "sink_cards"
    if not sink_dir.is_dir():
        print(f"目录不存在: {sink_dir}")
        return 1
    out = sink_dir / "INDEX.md"
    out.write_text(build_index(sink_dir), encoding="utf-8")
    print(f"written {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
