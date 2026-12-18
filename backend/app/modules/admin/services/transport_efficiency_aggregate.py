"""搬运效率时间段聚合：把多日 summary / robots 明细合并为一份聚合结果。

聚合口径：
- 数量 / 时长类指标（总任务数、搬运任务数、有效工作时长、故障时长、空闲时长）跨天求和；
- 均值类指标（平均错误次数、平均单次故障时间、平均单次搬运时间、平均切手动次数、人工干预率）
  对每日值取平均（每日值本身已是当日均值，多日聚合保持"平均"语义）；
- 某字段所有天均为 None 时聚合结果保持 None（前端展示 '-'）。
"""
from typing import Dict, List, Optional

# 求和类 summary 字段
SUM_SUMMARY_FIELDS = (
    "total_tasks",
    "carry_task_count",
    "effective_work_hours",
    "fault_hours",
    "idle_hours",
)

# 均值类 summary 字段
MEAN_SUMMARY_FIELDS = (
    "avg_error_count",
    "avg_fault_duration_minutes",
    "avg_carry_duration_minutes",
    "avg_manual_switch_count",
    "manual_intervention_rate",
)

# robots 明细：求和类字段（有效搬运效率单独按总时长/总任务数重算）
SUM_ROBOT_FIELDS = ("carry_task_total", "effective_work_hours", "fault_hours", "idle_hours")
# robots 明细：均值类字段
MEAN_ROBOT_FIELDS = ("avg_fault_duration_minutes", "avg_carry_duration_minutes")


def aggregate_summaries(summaries: List[Dict]) -> Optional[Dict]:
    """聚合多日 summary 为时间段 summary。无任何输入时返回 None。"""
    if not summaries:
        return None

    merged: Dict = {}
    for field in SUM_SUMMARY_FIELDS:
        values = [s.get(field) for s in summaries if s.get(field) is not None]
        merged[field] = sum(values) if values else None
    for field in MEAN_SUMMARY_FIELDS:
        values = [s.get(field) for s in summaries if s.get(field) is not None]
        if not values:
            merged[field] = None
            continue
        mean = sum(values) / len(values)
        # 人工干预率为 0~1 小数，保留 4 位；其余均值保留 2 位
        merged[field] = round(mean, 4) if field == "manual_intervention_rate" else round(mean, 2)
    return merged


def aggregate_robots(robot_lists: List[List[Dict]]) -> List[Dict]:
    """聚合多日 robots 明细：按 robot_model 分组，数量/时长求和、均值取平均，
    effective_efficiency 用 总有效时长 / 总搬运任务数 重算。"""
    buckets: Dict[str, Dict] = {}
    order: List[str] = []
    for robots in robot_lists:
        for row in robots:
            model = row.get("robot_model")
            if not model:
                continue
            if model not in buckets:
                buckets[model] = {field: [] for field in (*SUM_ROBOT_FIELDS, *MEAN_ROBOT_FIELDS)}
                order.append(model)
            for field in (*SUM_ROBOT_FIELDS, *MEAN_ROBOT_FIELDS):
                value = row.get(field)
                if value is not None:
                    buckets[model][field].append(value)

    result: List[Dict] = []
    for model in order:
        values = buckets[model]

        def _sum(field: str) -> Optional[float]:
            items = values[field]
            return sum(items) if items else None

        def _mean(field: str) -> Optional[float]:
            items = values[field]
            return round(sum(items) / len(items), 2) if items else None

        eff_hours = _sum("effective_work_hours")
        carry_total = _sum("carry_task_total")
        fault_hours = _sum("fault_hours")
        idle_hours = _sum("idle_hours")
        result.append({
            "robot_model": model,
            "carry_task_total": carry_total,
            "effective_work_hours": round(eff_hours, 2) if eff_hours is not None else None,
            "effective_efficiency": round(eff_hours / carry_total, 2) if (eff_hours is not None and carry_total) else 0,
            "fault_hours": round(fault_hours, 2) if fault_hours is not None else None,
            "idle_hours": round(idle_hours, 2) if idle_hours is not None else None,
            "avg_fault_duration_minutes": _mean("avg_fault_duration_minutes"),
            "avg_carry_duration_minutes": _mean("avg_carry_duration_minutes"),
        })
    return result
