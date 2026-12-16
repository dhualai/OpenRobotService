"""VLM 字段解析 → 检索词（抽取字段参与检索）。

覆盖：
- 标准 Vision 2.0 输出：画面类型 + 【字段】逐行解析
- 占位/模糊/泛化值过滤（未显示 / （模糊） / 是 / 否）
- 括号内限定语剥离、同名 key 多图合并
- 无字段/乱输出不炸
"""

from ai.core.vision_facts import (
    build_image_search_query,
    extract_image_error_codes,
    parse_image_search_query,
    parse_vision_output,
)


SAMPLE = """【画面类型】调度界面-地图编辑
【可见要点】蓝色路径线、绿色路径线；两个机器人图标（标有“XQE-1”“XQE-2”）。
【字段】
- 地图/区域名：单元13
- 选中对象：单元13_业务区域_1
- 线路上可见车辆：XQE-1（可见标识）、XQE-2
- 红色告警标记：未显示
- 是否单向：是
- 禁用节点：（模糊）
【路网判读】
- 高亮/规划路径的大致走向：蓝色路径从左上红点出发向右下绕行
- 是否存在「本可直连却被绕开」的通道：画面不足以判断
【回应】截图已看到，重点信息记下了。"""


def test_parse_screen_type_and_fields():
    facts = parse_vision_output(SAMPLE)
    assert facts["screen_type"] == "调度界面-地图编辑"
    assert facts["fields"]["地图/区域名"] == "单元13"
    assert facts["fields"]["选中对象"] == "单元13_业务区域_1"
    # 括号限定语不进检索词
    assert facts["fields"]["线路上可见车辆"] == "XQE-1、XQE-2"
    # 占位/泛化值被过滤
    assert "红色告警标记" not in facts["fields"]
    assert "是否单向" not in facts["fields"]
    assert "禁用节点" not in facts["fields"]


def test_build_search_query():
    q = build_image_search_query(parse_vision_output(SAMPLE))
    assert "调度界面-地图编辑" in q
    assert "单元13" in q
    assert "XQE-1" in q and "XQE-2" in q
    assert "未显示" not in q and "模糊" not in q
    assert parse_image_search_query(SAMPLE) == q


def test_multi_section_merges_same_key():
    text = """【画面类型】错误弹窗
【字段】
- 错误码：4201
- 报错原文：定位失败
【字段】
- 错误码：1301
- 车型：XQE-169
"""
    facts = parse_vision_output(text)
    assert facts["screen_type"] == "错误弹窗"
    assert facts["fields"]["错误码"] == "4201、1301"
    assert facts["fields"]["车型"] == "XQE-169"
    q = build_image_search_query(facts)
    assert "4201" in q and "1301" in q and "XQE-169" in q


def test_placeholder_only_returns_empty_query():
    text = """【画面类型】其他
【字段】
- 地图/区域名：未显示
- 错误码：（模糊）
【回应】看不清。"""
    assert parse_image_search_query(text) == ""


def test_empty_or_garbage_never_raises():
    assert parse_image_search_query("") == ""
    assert parse_image_search_query("not vision output") == ""
    facts = parse_vision_output(None)
    assert facts["screen_type"] == "" and facts["fields"] == {}
    assert build_image_search_query({}) == ""


def test_screen_type_ignores_trailing_parens():
    text = "【画面类型】调度界面-监控大屏（车辆总数较多）\n【字段】\n- 异常车辆：XQE-1\n"
    facts = parse_vision_output(text)
    assert facts["screen_type"] == "调度界面-监控大屏"
    assert "XQE-1" in build_image_search_query(facts)


def test_error_codes_only_from_error_code_fields():
    # 车型 XQE-169 里的 169 不能被当成错误码
    facts = parse_vision_output(
        "【画面类型】错误弹窗\n【字段】\n- 错误码：4201\n- 车型：XQE-169\n")
    assert "169" in build_image_search_query(facts)  # 仍参与语义检索
    assert extract_image_error_codes(facts) == ["4201"]

    # E813 这类带前缀写法取尾部数字；多个码去重保序
    facts2 = parse_vision_output(
        "【画面类型】错误弹窗\n【字段】\n- 故障码：E813 / 1301\n")
    assert extract_image_error_codes(facts2) == ["1301", "813"]

    # 没有错误码字段 → 不提取任何码
    facts3 = parse_vision_output(
        "【画面类型】调度界面-任务列表\n【字段】\n- 任务号：T10023\n- 车辆：XQE-169\n")
    assert extract_image_error_codes(facts3) == []
