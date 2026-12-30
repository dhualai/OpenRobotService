"""AGV 闯关题库导入兜底脚本（不经过管理端页面时使用）。

用法（backend 目录下）：
  .venv\\Scripts\\python scripts\\import_agv_quiz.py <Excel 或 JSON 文件> [--dry-run]

- Excel：管理端模板同款（关卡/题号/题干/选项A~D/正确答案/解析/题型），10 关 × 10 题。
- JSON：对象数组 [{level, seq, stem, options: [{key, text}], correct_keys, explanation, question_type}]。
- 导入为全量替换，完整性校验通过才落库（与 /api/admin/agv-quiz/import 同一套规则）。
"""
import argparse
import json
import sys
from pathlib import Path

# 保证从任意目录直接执行脚本时都能 import app（backend 目录）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import HTTPException
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.agv_quiz import AgvQuizQuestion
from app.modules.admin.api.agv_quiz import (
    _parse_row,
    _rows_from_workbook,
    _validate_full_grid,
    utcnow,
)


def _rows_from_json(content: bytes):
    try:
        data = json.loads(content.decode("utf-8"))
    except Exception:
        raise HTTPException(422, "JSON 解析失败")
    if not isinstance(data, list):
        raise HTTPException(422, "JSON 顶层必须是数组")
    rows = []
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise HTTPException(422, f"第 {index} 条不是对象")
        record = {
            "关卡": item.get("level"),
            "题号": item.get("seq"),
            "题干": item.get("stem"),
            "正确答案": ",".join(item.get("correct_keys") or []),
            "解析": item.get("explanation", ""),
            "题型": item.get("question_type", ""),
        }
        for option in item.get("options") or []:
            key = str(option.get("key", "")).upper()
            if key in ("A", "B", "C", "D"):
                record[f"选项{key}"] = option.get("text", "")
        rows.append(_parse_row(record, index))
    return rows


def main():
    parser = argparse.ArgumentParser(description="AGV 闯关题库导入")
    parser.add_argument("file", help="Excel(.xlsx) 或 JSON 文件路径")
    parser.add_argument("--dry-run", action="store_true", help="只校验不落库")
    args = parser.parse_args()

    path = Path(args.file)
    if not path.exists():
        print(f"[错误] 文件不存在：{path}")
        sys.exit(2)
    content = path.read_bytes()
    try:
        if path.suffix.lower() in (".xlsx", ".xlsm"):
            rows = _rows_from_workbook(content)
        elif path.suffix.lower() == ".json":
            rows = _rows_from_json(content)
        else:
            print("[错误] 仅支持 .xlsx / .json 文件")
            sys.exit(2)
        _validate_full_grid(rows)
    except HTTPException as exc:
        print(f"[校验失败] {exc.detail}")
        sys.exit(2)

    print(f"[校验通过] {len(rows)} 题（10 关 × 10 题）")
    if args.dry_run:
        print("[dry-run] 未落库")
        return

    session = SessionLocal()
    try:
        now = utcnow()
        existing = session.execute(select(AgvQuizQuestion)).scalars().all()
        for question in existing:
            session.delete(question)
        for level, seq, payload in rows:
            session.add(AgvQuizQuestion(
                level=level, seq=seq, payload=payload, enabled=True,
                created_at=now, updated_at=now,
            ))
        session.commit()
        print(f"[完成] 已全量替换题库，共导入 {len(rows)} 题")
    except Exception as exc:
        session.rollback()
        print(f"[失败] {exc}")
        sys.exit(1)
    finally:
        session.close()


if __name__ == "__main__":
    main()
