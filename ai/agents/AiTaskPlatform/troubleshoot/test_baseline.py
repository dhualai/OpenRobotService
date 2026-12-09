"""工单线索抽取：车号、版本、项目基线。"""
from __future__ import annotations

from ai.agents.AiTaskPlatform.troubleshoot import baseline as B


def test_extract_vehicle_ids_from_text():
    ids = B.extract_vehicle_ids("XQE-1 和 XQE-2 离线，XQE-1 又复现；任务 2026-12-03 失败")
    assert ids == ["XQE-1", "XQE-2"]


def test_extract_vehicle_ids_with_robot_type():
    # 只有「3号车」且工单给了车型时，补成 XPL-3
    assert B.extract_vehicle_ids("3号车停在库区", robot_type="XPL") == ["XPL-3"]


def test_dirty_robot_type_does_not_create_garbage_ids():
    # 真实工单里车型字段可能是「XQC-3、3号车（XQC-3）」这类脏值
    ids = B.extract_vehicle_ids("3号车（XQC-3）卸货层数错配", robot_type="XQC-3、3号车（XQC-3）")
    assert ids == ["XQC-3"]


def test_stop_prefixes_are_not_vehicle_ids():
    assert B.extract_vehicle_ids("VDA-1 协议握手失败") == []


def test_vehicle_ids_are_capped_and_deduped():
    text = " ".join(f"XQE-{i}" for i in range(1, 20)) + " XQE-1"
    ids = B.extract_vehicle_ids(text)
    assert ids[0] == "XQE-1" and len(ids) <= 10


def test_ticket_version_prefers_metadata():
    assert B.ticket_version({"version": "5.2.1"}, {"版本": "5.1"}) == "5.2.1"
    assert B.ticket_version(None, {"现场调度版本": "5.1"}) == "5.1"
    assert B.ticket_version({}, {}) == ""


def test_project_baseline_without_project():
    assert "未关联项目" in B.load_project_baseline("")


def test_ticket_facts_marks_missing_fields():
    text = B.render_ticket_facts(robot_type="XQE", vehicle_ids=["XQE-1"])
    assert "- 车型：XQE" in text
    assert "- 故障车号：XQE-1" in text
    assert "- 故障码：未提供" in text
    assert "- 项目：未关联项目" in text
