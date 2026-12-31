from plugin_agent.agent.catalog import Catalog, _normalize_path


def test_catalog_stats_and_verification():
    cat = Catalog(version="2.11.2")
    stats = cat.stats()
    assert stats["interfaces"] == 47
    assert stats["product_interfaces"] == 25
    assert stats["orchestration_interfaces"] == 22
    assert stats["usp_provides"] == 43
    assert stats["customer_provides"] == 4
    assert stats["danger_count"] == 15
    assert stats["verified_against_pdf"] is True
    assert cat.doc_version == "V2.5"
    assert cat.orchestration_doc_version == "2026-12-16"
    assert len(cat.raw.get("revision_history", [])) == 16
    assert [s["id"] for s in cat.raw.get("sources", [])] == ["product_v2.5", "orchestration"]
    assert all(s["verification"]["verified_against_pdf"] for s in cat.raw["sources"])


def test_lookup_by_id_path_and_name():
    cat = Catalog(version="2.11.2")
    assert cat.get("task.create")["path"] == "/api/wcs/task"
    assert cat.get("POST /api/wcs/task")["id"] == "task.create"
    assert cat.get("/storagePlatform/storage/queryStorage")["id"] == "storage.query"
    assert cat.get("库位状态查询")["id"] == "storage.query"
    assert cat.get("flow.task.create")["path"] == "/TaskFlow/usp/task"
    assert cat.get("POST /TaskFlow/usp/task")["id"] == "flow.task.create"
    assert cat.get("/TaskFlow/usp/task/release")["id"] == "flow.task.release"
    assert cat.get("不存在") is None


def test_template_path_matching_and_shared_paths():
    cat = Catalog(version="2.11.2")
    assert cat.path_exists("/api/quickAction/robots/agv-0001/quick-charge")["id"] in (
        "robot.quick_charge", "flow.robot.quick_charge")
    assert cat.path_exists("/api/not-exist") is None
    assert _normalize_path("/api/quickAction/robots/{robotId}/quick-rest") == "/api/quickaction/robots/{}/quick-rest"

    # 同路径多来源：product + orchestration 都能匹配
    ids = {c["id"] for c in cat.path_candidates("/storagePlatform/storage/queryStorage")}
    assert ids == {"storage.query", "flow.storage.query"}
    # 编排版更正了 fireRegion 路径拼写
    assert cat.path_exists("/api/fireRegion/deactivate")["id"] == "flow.fire_region.deactivate"
    assert cat.path_exists("/api/fireRregion/deactivate")["id"] == "fire_region.deactivate"
    assert cat.path_candidates("/TaskFlow/usp/task/release")[0]["id"] == "flow.task.release"
    assert cat.path_exists("/TaskFlow/usp/task")["id"] == "flow.task.create"


def test_search_relevance():
    cat = Catalog(version="2.11.2")
    assert cat.search("库位 空满 状态", 3)[0]["id"] in ("storage.query", "flow.storage.query")
    assert cat.search("创建任务", 2)[0]["id"] in ("task.create", "task.create_batch")
    assert "task.create" in [x["id"] for x in cat.search("创建任务", 4)]
    assert cat.search("任务回调", 2)[0]["id"] in ("callback.task", "flow.callback.task")
    assert cat.search("机器人异常", 2)[0]["id"] in ("robot.errors.query", "flow.robot.errors.query")
    assert cat.search("一键充电", 2)[0]["id"] in ("robot.quick_charge", "flow.robot.quick_charge")
    # 编排版关键词优先命中 flow.*
    assert cat.search("编排 创建任务", 3)[0]["id"] == "flow.task.create"
    assert cat.search("流程级放行", 3)[0]["id"] == "flow.task.release"
    assert cat.search("sourceTaskId 查询任务", 3)[0]["source_doc"] == "orchestration"


def test_doc_inconsistencies_and_danger_flags():
    cat = Catalog(version="2.11.2")
    storage = cat.by_id["storage.query"]
    assert any("field" in n for n in storage["notes"])
    deactivate = cat.by_id["fire_region.deactivate"]
    assert deactivate["danger"] is True
    assert deactivate["path"] == "/api/fireRregion/deactivate"
    assert any("fireRregion" in n for n in deactivate["notes"])
    for danger_id in ("robot.command", "robot.quick_rest", "robot.quick_charge",
                      "task.force_finish", "task.force_finish_node", "traffic_lock.update",
                      "fire_region.active", "fire_region.deactivate",
                      "flow.robot.command", "flow.robot.command_batch", "flow.robot.quick_rest",
                      "flow.robot.quick_charge", "flow.traffic_lock.update",
                      "flow.fire_region.active", "flow.fire_region.deactivate"):
        assert cat.by_id[danger_id]["danger"] is True
        assert cat.by_id[danger_id]["danger_note"]
    for ok_id in ("flow.task.create", "flow.task.query", "flow.task.release", "flow.storage.query",
                  "flow.area.reset_scan", "flow.callback.task", "flow.callback.task_node"):
        assert cat.by_id[ok_id]["danger"] is False
    assert cat.by_id["socket.twin"]["path"] is None
    assert cat.by_id["callback.task"]["direction"] == "customer_provides"

    # 编排版关键差异
    create = cat.by_id["flow.task.create"]
    assert create["path"] == "/TaskFlow/usp/task"
    assert any("sourceTaskId" in n for n in create["notes"])
    assert any(ec["key"] == "FLOW_FILL_MUTEX_CONFLICT" for ec in create["error_codes"])
    assert cat.by_id["flow.fire_region.deactivate"]["path"] == "/api/fireRegion/deactivate"
    assert cat.by_id["flow.traffic_lock.update"]["path"] == "/api/uspAlgorithm/updateTrafficLockStatus"
    assert cat.by_id["flow.ws.monitor"]["path"] == "ws://{host}:6040/socket/monitor/{mapId}"
    assert cat.by_id["flow.task.release"]["method"] == "POST"
    assert cat.by_id["flow.robot.command_batch"]["path"] == "/api/robots/command"


def test_latest_catalog_is_2114_scanned_from_usp_code():
    cat = Catalog()
    assert cat.usp_version == "2.11.4"
    assert len(cat.interfaces) == 588
    assert cat.get("devicePlatform.door.queryDoors")["path"] == "/peripheralPlatform/door/queryDoors"
    assert cat.get("taskFlow.usp.task")["path"] == "/TaskFlow/usp/task"
    assert "外设平台" in cat.module_names()
    hits = cat.search("查询外设门", 5, module="外设平台")
    assert any(h["path"] == "/peripheralPlatform/door/queryDoors" for h in hits)
