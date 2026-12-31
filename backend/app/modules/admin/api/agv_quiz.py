"""AGV 闯关题库管理端 API — Excel 导入 / 模板下载 / 题目维护。

题库结构：10 关 × 10 题，导入为全量替换（100 题完整性校验通过才落库）。
"""
import io
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from openpyxl import load_workbook
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_db
from app.models.agv_quiz import AgvQuizPlay, AgvQuizQuestion
from app.modules.admin.api.auth import require_permission
from app.services.permission_service import PERM_LEARNING

router = APIRouter(prefix="/agv-quiz", tags=["admin-agv-quiz"])

# 题库维护与学习中心管理共用同一权限码（frontend:admin:learning:manage）
PERM_CODE = PERM_LEARNING

TOTAL_LEVELS = 10
QUESTIONS_PER_LEVEL = 10

HEADERS = ["关卡", "题号", "题干", "选项A", "选项B", "选项C", "选项D", "正确答案", "解析", "题型"]
VALID_QUESTION_TYPES = {"single_choice", "multiple_choice"}


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_answer_keys(raw: str, option_keys: set[str], row_no: int) -> list[str]:
    """解析「正确答案」列：单 key 或逗号/顿号分隔的多 key，必须是有效选项。"""
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(422, f"第 {row_no} 行缺少正确答案")
    keys = [part.strip().upper() for part in text.replace("，", ",").replace("、", ",").split(",") if part.strip()]
    keys = list(dict.fromkeys(keys))
    if not keys or any(key not in option_keys for key in keys):
        raise HTTPException(422, f"第 {row_no} 行正确答案无效：{text}")
    return keys


def _parse_row(row: dict, row_no: int):
    """解析一行 Excel 数据 → (level, seq, payload)。"""
    try:
        level = int(row.get("关卡", 0))
        seq = int(row.get("题号", 0))
    except (TypeError, ValueError):
        raise HTTPException(422, f"第 {row_no} 行关卡/题号必须是整数")
    if not 1 <= level <= TOTAL_LEVELS:
        raise HTTPException(422, f"第 {row_no} 行关卡超出范围 1~{TOTAL_LEVELS}")
    if not 1 <= seq <= QUESTIONS_PER_LEVEL:
        raise HTTPException(422, f"第 {row_no} 行题号超出范围 1~{QUESTIONS_PER_LEVEL}")

    stem = str(row.get("题干") or "").strip()
    if not stem:
        raise HTTPException(422, f"第 {row_no} 行题干为空")

    options = []
    for key in ("A", "B", "C", "D"):
        text = str(row.get(f"选项{key}") or "").strip()
        if text:
            options.append({"key": key, "text": text})
    if len(options) < 2:
        raise HTTPException(422, f"第 {row_no} 行至少需要两个选项")

    option_keys = {option["key"] for option in options}
    correct_keys = _parse_answer_keys(row.get("正确答案"), option_keys, row_no)

    question_type = str(row.get("题型") or "").strip()
    if not question_type:
        question_type = "multiple_choice" if len(correct_keys) > 1 else "single_choice"
    elif question_type not in VALID_QUESTION_TYPES:
        raise HTTPException(422, f"第 {row_no} 行题型无效（single_choice / multiple_choice）")
    if question_type == "single_choice" and len(correct_keys) != 1:
        raise HTTPException(422, f"第 {row_no} 行单选题只能有一个正确答案")

    explanation = str(row.get("解析") or "").strip()
    payload = {
        "stem": stem,
        "options": options,
        "correct_keys": correct_keys,
        "explanation": explanation,
        "question_type": question_type,
    }
    return level, seq, payload


def _validate_full_grid(rows: list[tuple[int, int, dict]]):
    """校验恰好 10 关 × 10 题、无重复。"""
    if len(rows) != TOTAL_LEVELS * QUESTIONS_PER_LEVEL:
        raise HTTPException(
            422,
            f"题目数必须是 {TOTAL_LEVELS * QUESTIONS_PER_LEVEL} 题（当前 {len(rows)} 题），"
            "导入为全量替换，请按模板提供完整题库",
        )
    seen = set()
    for level, seq, _ in rows:
        if (level, seq) in seen:
            raise HTTPException(422, f"第 {level} 关第 {seq} 题重复")
        seen.add((level, seq))
    for level in range(1, TOTAL_LEVELS + 1):
        count = sum(1 for row_level, _, _ in rows if row_level == level)
        if count != QUESTIONS_PER_LEVEL:
            raise HTTPException(422, f"第 {level} 关应有 {QUESTIONS_PER_LEVEL} 题，当前 {count} 题")


def _rows_from_workbook(content: bytes):
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception:
        raise HTTPException(422, "无法解析 Excel 文件，请使用 .xlsx 格式")
    sheet = workbook.active
    header_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if not header_row:
        raise HTTPException(422, "Excel 为空")
    headers = [str(cell or "").strip() for cell in header_row]
    missing = [name for name in HEADERS[:8] if name not in headers]
    if missing:
        raise HTTPException(422, f"缺少表头列：{'、'.join(missing)}（请下载模板填写）")
    index = {name: headers.index(name) for name in HEADERS}

    rows = []
    for row_no, values in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
        if values is None or all(value is None or str(value).strip() == "" for value in values):
            continue
        record = {name: (values[index[name]] if index[name] < len(values) else None) for name in HEADERS}
        rows.append(_parse_row(record, row_no))
    workbook.close()
    return rows


@router.get("/template")
async def download_template():
    """下载题库 Excel 模板（含表头 + 示例行）。"""
    from fastapi.responses import StreamingResponse
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "AGV闯关题库"
    sheet.append(HEADERS)
    sheet.append([
        1, 1, "示例：AGV 全称是什么？（导入前请删除本行）",
        "自动导引车", "自动抓取车", "自动导航车", "自动运输车", "A", "AGV = Automated Guided Vehicle，自动导引车。", "single_choice",
    ])
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="agv_quiz_template.xlsx"'},
    )


@router.post("/import")
async def import_questions(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_db),
    current_user=require_permission(PERM_CODE),
):
    """上传 Excel 全量替换题库（10 关 × 10 题完整性校验）。"""
    content = await file.read()
    if len(content) > 2 * 1024 * 1024:
        raise HTTPException(422, "文件过大（上限 2MB）")
    rows = _rows_from_workbook(content)
    _validate_full_grid(rows)

    now = utcnow()
    existing = (await db.execute(select(AgvQuizQuestion))).scalars().all()
    for question in existing:
        await db.delete(question)
    for level, seq, payload in rows:
        db.add(AgvQuizQuestion(
            level=level,
            seq=seq,
            payload=payload,
            enabled=True,
            created_at=now,
            updated_at=now,
        ))
    await db.commit()
    return {"imported": len(rows), "levels": TOTAL_LEVELS}


@router.get("/questions")
async def list_questions(
    level: int | None = Query(None, ge=1, le=TOTAL_LEVELS),
    db: AsyncSession = Depends(get_async_db),
    current_user=require_permission(PERM_CODE),
):
    """题库列表（管理视角，含答案），按关卡/题号排序。"""
    query = select(AgvQuizQuestion)
    if level is not None:
        query = query.where(AgvQuizQuestion.level == level)
    rows = (await db.execute(query.order_by(AgvQuizQuestion.level, AgvQuizQuestion.seq))).scalars().all()
    return {
        "total": len(rows),
        "items": [
            {
                "id": q.id,
                "level": q.level,
                "seq": q.seq,
                "payload": q.payload,
                "enabled": q.enabled,
                "updated_at": q.updated_at.isoformat(),
            }
            for q in rows
        ],
    }


class UpdateQuestionBody(BaseModel):
    enabled: bool | None = None
    payload: dict | None = Field(default=None)


@router.put("/questions/{question_id}")
async def update_question(
    question_id: str,
    body: UpdateQuestionBody,
    db: AsyncSession = Depends(get_async_db),
    current_user=require_permission(PERM_CODE),
):
    """启停 / 编辑单题（payload 整体替换）。"""
    question = (await db.execute(
        select(AgvQuizQuestion).where(AgvQuizQuestion.id == question_id)
    )).scalar_one_or_none()
    if question is None:
        raise HTTPException(404, "题目不存在")
    if body.enabled is not None:
        question.enabled = body.enabled
    if body.payload is not None:
        if not body.payload.get("stem") or not body.payload.get("options"):
            raise HTTPException(422, "题干与选项不能为空")
        question.payload = body.payload
    question.updated_at = utcnow()
    await db.commit()
    return {"id": question.id, "enabled": question.enabled, "payload": question.payload}
