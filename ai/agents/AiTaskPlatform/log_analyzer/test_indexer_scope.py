from ai.agents.AiTaskPlatform.log_analyzer.indexer import LogIndex, LogQuery


def test_vehicle_and_time_queries_do_not_return_unrelated_errors(tmp_path):
    path = tmp_path / "debug_logs.log"
    path.write_text(
        "2026-08-26 09:06:46,000 - INFO - Robot: XP3-5 position update\n"
        "2026-08-26 09:06:47,000 - ERROR - Robot: XP3-50 illegal occupancy\n"
        "2026-08-26 09:35:30,000 - ERROR - Robot: XP3-5 illegal occupancy\n",
        encoding="utf-8",
    )
    index = LogIndex(str(path))
    scope = dict(
        time_start="2026-08-26 09:06:00",
        time_end="2026-08-26 09:07:00",
        robot_filter="xp3-5",
        context_before=0,
        context_after=0,
    )

    status = index.query(LogQuery(**scope))
    assert "position update" in status
    assert "XP3-50" not in status
    assert index.query(LogQuery(**scope, keyword="illegal occupancy")).startswith("(no match:")
    assert index.query(LogQuery(**scope, error_only=True)).startswith("(no match:")
    assert "09:35:30" in index.query(LogQuery(robot_filter="XP3-5", keyword="illegal occupancy"))


def test_adapter_state_and_mqtt_order_can_be_queried_by_vehicle(tmp_path):
    path = tmp_path / "mqtt.log"
    path.write_text(
        '2026-08-27 09:55:26,799 [INFO] {"robotId": "XQC-2", "orderId": "12656", "orderUpdateId": 37}\n'
        '2026-08-27 09:55:45,381 [INFO] {"serialNumber": "XQC-2", "orderId": "12656", "driving": false}\n'
        '2026-08-27 09:55:47,602 [INFO] {"robotId": "XQC-1", "orderId": "12664", "orderUpdateId": 5}\n',
        encoding="utf-8",
    )
    result = LogIndex(str(path)).query(LogQuery(
        robot_filter="XQC-2", keyword="12656", context_before=0, context_after=0,
    ))
    assert "matched 2 lines" in result
    assert "09:55:26" in result and "09:55:45" in result
    assert "12664" not in result


def test_platform_error_query_indexes_escaped_traceback_and_next_event(tmp_path):
    path = tmp_path / "main.log"
    path.write_text(
        '2026-09-24 14:33:18,029 [ERROR][app.py:865]: response={"message":'
        '"Traceback (most recent call last):\\nray.exceptions.ActorDiedError: Worker exited"}\n'
        "2026-09-24 14:33:19,029[ERROR][device.py:12]: device callback failed\n",
        encoding="utf-8",
    )
    index = LogIndex(str(path))
    result = index.query(LogQuery(
        time_start="2026-09-24 14:33:00", time_end="2026-09-24 14:34:00",
        error_only=True, context_before=0, context_after=0,
    ))
    assert "matched 2 lines" in result
    assert "* L1|" in result and "ActorDiedError" in result
    assert "* L2|" in result and "device callback failed" in result


def test_device_task_filter_connects_event_execution_and_callback(tmp_path):
    path = tmp_path / "device.log"
    path.write_text(
        "2026-09-23 15:59:00,592[INFO][device.py:5]: [任务创建] 任务已入库 index=735, task_id=task-0735\n"
        "2026-09-23 15:59:01,036[INFO][device.py:6]: [任务执行] 开始执行 task_id=735, device=999\n"
        "2026-09-23 15:59:01,061[INFO][device.py:7]: 开始执行任务回调=735, FINISHED\n"
        "2026-09-23 15:59:01,062[INFO][device.py:7]: 开始执行任务回调=736, FINISHED\n",
        encoding="utf-8",
    )
    index = LogIndex(str(path)).build()
    assert index.valid_task("task-0735") == "task-0735"
    result = index.query(LogQuery(task_filter="task-0735", context_before=0, context_after=0))
    assert "matched 3 lines" in result
    assert "任务已入库" in result and "开始执行" in result and "回调=735" in result
    assert "回调=736" not in result
