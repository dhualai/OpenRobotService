from plugin_agent.agent.catalog import Catalog, _normalize_path


def test_catalog_stats_and_verification():
    cat = Catalog()
    stats = cat.stats()
    assert stats["interfaces"] == 25
    assert stats["usp_provides"] == 23
    assert stats["customer_provides"] == 2
    assert stats["danger_count"] == 8
    assert stats["verified_against_pdf"] is True
    assert cat.doc_version == "V2.5"
    assert len(cat.raw.get("revision_history", [])) == 16


def test_lookup_by_id_path_and_name():
    cat = Catalog()
    assert cat.get("task.create")["path"] == "/api/wcs/task"
    assert cat.get("POST /api/wcs/task")["id"] == "task.create"
    assert cat.get("/storagePlatform/storage/queryStorage")["id"] == "storage.query"
    assert cat.get("库位状态查询")["id"] == "storage.query"
    assert cat.get("不存在") is None


def test_template_path_matching():
    cat = Catalog()
    assert cat.path_exists("/api/quickAction/robots/agv-0001/quick-charge")["id"] == "robot.quick_charge"
    assert cat.path_exists("/api/not-exist") is None
    assert _normalize_path("/api/quickAction/robots/{robotId}/quick-rest") == "/api/quickaction/robots/{}/quick-rest"


def test_search_relevance():
    cat = Catalog()
    assert cat.search("库位 空满 状态", 3)[0]["id"] == "storage.query"
    assert cat.search("创建任务", 2)[0]["id"] in ("task.create", "task.create_batch")
    assert "task.create" in [x["id"] for x in cat.search("创建任务", 3)]
    assert cat.search("任务回调", 2)[0]["id"] == "callback.task"
    assert cat.search("机器人异常", 2)[0]["id"] == "robot.errors.query"
    assert cat.search("一键充电", 2)[0]["id"] == "robot.quick_charge"


def test_doc_inconsistencies_and_danger_flags():
    cat = Catalog()
    storage = cat.by_id["storage.query"]
    assert any("field" in n for n in storage["notes"])
    deactivate = cat.by_id["fire_region.deactivate"]
    assert deactivate["danger"] is True
    assert deactivate["path"] == "/api/fireRregion/deactivate"
    assert any("fireRregion" in n for n in deactivate["notes"])
    for danger_id in ("robot.command", "robot.quick_rest", "robot.quick_charge",
                      "task.force_finish", "task.force_finish_node", "traffic_lock.update",
                      "fire_region.active", "fire_region.deactivate"):
        assert cat.by_id[danger_id]["danger"] is True
        assert cat.by_id[danger_id]["danger_note"]
    assert cat.by_id["socket.twin"]["path"] is None
    assert cat.by_id["callback.task"]["direction"] == "customer_provides"
