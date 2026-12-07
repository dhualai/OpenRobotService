# -*- coding: utf-8 -*-
"""把禅道版本历史 JSON 转成版本查询 Skill 的紧凑索引。

输入：usp_version_history.json（gen_docs.py 产物，按版本时间排序）
输出：features（功能首次支持版本）、bugs（Bug 修复版本）、versions（版本汇总）

用法：
    python build_skill_data.py <input.json> <output.json>
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path


def aliases_for(title: str) -> list[str]:
    out: list[str] = []
    if "跨楼层" in title or "跨层" in title:
        out += ["不同楼层", "上下楼", "跨层"]
        if "休息" in title:
            out += ["一楼", "二楼", "跨楼层休息", "去其他楼层休息"]
        if "充电" in title:
            out += ["跨楼层充电", "去其他楼层充电"]
        if "接力" in title:
            out += ["跨楼层接力", "上下楼接力"]
    if "自动休息" in title:
        out += ["自动回休息点", "待机休息", "休息点"]
    if "自动充电" in title:
        out += ["自动回充", "低电量充电", "回充电桩"]
    if "电梯" in title:
        out += ["乘梯", "坐电梯", "电梯任务"]
    if "库位" in title:
        out += ["货位", "储位", "库位点"]
    if "外设" in title:
        out += ["输送线", "开门", "三色灯", "外设设备"]
    if "机器人组" in title:
        out += ["车组", "机器人编组"]
    return list(dict.fromkeys(out))


def main() -> None:
    src = Path(sys.argv[1])
    dst = Path(sys.argv[2])
    versions = json.loads(src.read_text(encoding="utf-8"))

    out_versions: dict[str, dict] = {}
    features: dict[str, dict] = {}
    bugs: dict[str, dict] = {}

    for v in versions:
        name = str(v.get("version") or "").strip()
        if not name:
            continue
        dates = v.get("dates") or []
        build_date = str(dates[0])[:10] if dates else ""
        planned = bool(build_date and build_date > date.today().isoformat())
        feats = []
        for s in v.get("stories") or []:
            sid = str(s.get("id") or "").strip()
            title = str(s.get("title") or "").strip()
            if not sid or not title:
                continue
            feat = {"id": sid, "title": title, "stage": s.get("stage") or ""}
            feats.append(feat)
            if sid not in features:
                features[sid] = {
                    **feat,
                    "version": name,
                    "date": build_date,
                    "planned": planned,
                    "aliases": aliases_for(title),
                }
        bugs_list = []
        for b in v.get("bugs") or []:
            bid = str(b.get("id") or "").strip()
            title = str(b.get("title") or "").strip()
            if not bid or not title:
                continue
            bug = {
                "id": bid,
                "title": title,
                "severity": str(b.get("severity") or ""),
                "resolution": b.get("resolution") or "",
            }
            bugs_list.append(bug)
            if bid not in bugs:
                bugs[bid] = {
                    **bug,
                    "version": name,
                    "date": build_date,
                    "planned": planned,
                    "aliases": aliases_for(title),
                }
        out_versions[name] = {
            "date": build_date,
            "release": v.get("release") or "",
            "planned": planned,
            "features": feats,
            "bugs": bugs_list,
        }

    released = [
        (name, meta["date"]) for name, meta in out_versions.items()
        if meta["date"] and not meta["planned"]
    ]
    latest = max(released, key=lambda x: x[1])[0] if released else ""

    data = {
        "generated": date.today().isoformat(),
        "latest_released": latest,
        "versions": out_versions,
        "features": list(features.values()),
        "bugs": list(bugs.values()),
    }
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n",
                   encoding="utf-8")
    print("wrote %s: %d versions, %d features, %d bugs" % (
        dst, len(out_versions), len(features), len(bugs)))


if __name__ == "__main__":
    main()
