"""admin 搬运效率分析 API。

数据来源：更多功能-数据管理 页面导入的 Excel（或程序化 JSON）。
每个项目每天一条汇总记录，另有一张按 AGV 型号对比的明细表。
"""
from fastapi import APIRouter, Depends, Query, HTTPException, Body, UploadFile, File, Form
from typing import Optional, Dict, List
from datetime import datetime
from pydantic import BaseModel

from app.modules.admin.services.transport_efficiency_service import transport_efficiency_service
from app.modules.admin.utils_das.config import security, DEBUG_MODE

transport_efficiency_router = APIRouter(prefix="/transport-efficiency", tags=["admin-transport-efficiency"])


class TransportEfficiencyImportBody(BaseModel):
    project_code: str
    report_date: str
    summary: Dict = {}
    robots: List[Dict] = []


@transport_efficiency_router.post("/import/file", summary="导入搬运效率数据(Excel)")
async def import_transport_efficiency_file(
    project_code: str = Form(...),
    report_date: str = Form(...),
    file: UploadFile = File(...),
    credentials: Optional = Depends(security if not DEBUG_MODE else lambda: None)
) -> Dict:
    file_bytes = await file.read()
    try:
        summary, robot_rows = transport_efficiency_service.parse_excel(file_bytes)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Excel解析失败: {str(e)}")

    if not summary and not robot_rows:
        raise HTTPException(status_code=400, detail="未解析到有效数据，请检查表格格式（需包含'汇总'或'机型明细'工作表）")

    summary_result = transport_efficiency_service.upsert_daily_summary(project_code, report_date, summary) if summary else None
    robot_result = transport_efficiency_service.upsert_robot_rows(project_code, report_date, robot_rows) if robot_rows else []

    return {"summary": summary_result, "robots": robot_result}


@transport_efficiency_router.post("/import/json", summary="导入搬运效率数据(JSON)")
async def import_transport_efficiency_json(
    body: TransportEfficiencyImportBody,
    credentials: Optional = Depends(security if not DEBUG_MODE else lambda: None)
) -> Dict:
    summary_result = transport_efficiency_service.upsert_daily_summary(body.project_code, body.report_date, body.summary) if body.summary else None
    robot_result = transport_efficiency_service.upsert_robot_rows(body.project_code, body.report_date, body.robots) if body.robots else []

    return {"summary": summary_result, "robots": robot_result}


@transport_efficiency_router.get("/{project_code}", summary="获取项目搬运效率数据（单日或时间段聚合）")
async def get_transport_efficiency(
    project_code: str,
    date: Optional[str] = Query(None, description="数据日期，格式YYYY-MM-DD（单日查询，与时间段参数二选一）"),
    start_date: Optional[str] = Query(None, description="时间段开始日期，格式YYYY-MM-DD（与end_date同时提供时按时间段聚合）"),
    end_date: Optional[str] = Query(None, description="时间段结束日期，格式YYYY-MM-DD（与start_date同时提供时按时间段聚合）"),
    credentials: Optional = Depends(security if not DEBUG_MODE else lambda: None)
) -> Dict:
    # 测试直调端点函数时 FastAPI 不解析 Query 默认值（拿到的是 Query 对象），归一为 str/None
    date = date if isinstance(date, str) else None
    start_date = start_date if isinstance(start_date, str) else None
    end_date = end_date if isinstance(end_date, str) else None

    # 时间段查询：把 [start_date, end_date] 内每天的数据聚合计算
    if start_date or end_date:
        if not start_date or not end_date:
            raise HTTPException(status_code=400, detail="时间段查询需同时提供 start_date 与 end_date")
        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
            end_dt = datetime.strptime(end_date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD")
        if start_dt > end_dt:
            raise HTTPException(status_code=400, detail="start_date 不能晚于 end_date")
        summary, robots, collection_time = transport_efficiency_service.get_range_efficiency(
            project_code, start_date, end_date
        )
        if summary is not None and collection_time:
            summary["updated_at"] = collection_time  # 数据采集时间（供前端信息卡片展示）
        return {"summary": summary, "robots": robots}

    if not date:
        raise HTTPException(status_code=400, detail="缺少日期参数 date，或时间段参数 start_date/end_date")

    # 单日查询：优先从数据导入（文件导入 .bz2/.json → CollectionData）读取并计算搬运效率汇总；
    # 无当日数据时回退到汇总表（JSON 导入 / 旧 Excel 导入落库的 ProjectTransportEfficiency）。
    summary, robots, collection_time = transport_efficiency_service.get_collection_summary_and_robots(project_code, date)
    if summary is not None or robots:
        if summary is not None and collection_time:
            summary["updated_at"] = collection_time  # 数据采集时间（供前端信息卡片展示）
        return {"summary": summary, "robots": robots}

    summary = transport_efficiency_service.get_daily_efficiency(project_code, date)
    robots = transport_efficiency_service.get_robot_efficiency(project_code, date)
    return {"summary": summary, "robots": robots}
