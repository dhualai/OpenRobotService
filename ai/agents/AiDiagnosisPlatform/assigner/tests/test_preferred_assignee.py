"""Step0 指定人支路：与重派倾向人同一出口。

不调 LLM、不连库。强信号走「指定处理人：X」；全量用户兜底用 mock。
运行（仓库根）：
    pytest ai/agents/AiDiagnosisPlatform/assigner/tests/test_preferred_assignee.py -v
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from ai.agents.AiDiagnosisPlatform.assigner.pipeline import preferred
from ai.agents.AiDiagnosisPlatform.assigner.schemas import EngineerProfile, TicketContext


def _ticket(title: str, description: str = "现场报障") -> TicketContext:
    return TicketContext(
        id="t-step0",
        title=title,
        problem_description=description,
        status="new",
    )


def _complete(name: str = "张三", eid: str = "u-zhang") -> EngineerProfile:
    return EngineerProfile(
        id=eid,
        name=name,
        department="智能规划研究院",
        job_level=1,
        responsibility_modules={"摇人吧服务号": {"前端": ["页面"]}},
        duty_text="负责前端",
    )


def _incomplete(name: str = "张三", eid: str = "u-zhang") -> EngineerProfile:
    return EngineerProfile(id=eid, name=name)


def _run_detect(title: str, engineers, everyone=None, description: str = "现场报障"):
    ctx = _ticket(title, description)
    if everyone is None:
        return asyncio.run(preferred.detect_preferred_assignee(ctx, engineers))
    with patch.object(preferred, "_load_active_rows", return_value=everyone or []):
        return asyncio.run(preferred.detect_preferred_assignee(ctx, engineers))


def _run_weak(description: str, engineers, llm_json: str, everyone=None):
    llm = SimpleNamespace(complete=AsyncMock(return_value=llm_json))
    with patch("ai.core.get_llm_client", AsyncMock(return_value=llm)):
        return _run_detect("车辆定位漂移", engineers, everyone, description)


class TestStep0DetectPreferred:
    """强信号「指定处理人：X」，写入 preferred_id / matched_pref / pinyin_match / profile。"""

    def test_hit_complete_assigns_as_preferred(self):
        """正常流程：人在且画像完整 → 派此人，preferred_id 对齐，无 tip 字段。"""
        result, unresolved = _run_detect("指定处理人：张三", [_complete()])
        assert result is not None
        assert result.engineer_id == "u-zhang"
        assert result.preferred_id == "u-zhang"
        assert result.matched_pref is True
        assert result.pinyin_match is False
        assert not (result.profile or {}).get("missing")
        assert unresolved is None

    def test_hit_incomplete_keeps_missing(self):
        """正常流程：人在但画像不完整 → 照样派，profile.missing 给 GET 拼 tip。"""
        result, unresolved = _run_detect("指定处理人：张三", [_incomplete()])
        assert result is not None
        assert result.preferred_id == "u-zhang"
        assert result.matched_pref is True
        assert (result.profile or {}).get("missing")
        assert unresolved is None

    def test_pinyin_sets_flag(self):
        """正常流程：指定「加双」拼音命中「贾爽」，原文进 specified_name。"""
        if not preferred._to_pinyin("加双") or preferred._to_pinyin("加双") != preferred._to_pinyin("贾爽"):
            pytest.skip("pypinyin 不可用或加双/贾爽读音不同")
        result, unresolved = _run_detect(
            "指定处理人：加双",
            [_complete("贾爽", "u-jia")],
            everyone=False,
        )
        assert result is not None
        assert result.engineer_id == "u-jia"
        assert result.preferred_id == "u-jia"
        assert result.matched_pref is True
        assert result.pinyin_match is True
        assert (result.profile or {}).get("specified_name") == "加双"
        assert unresolved is None

    def test_not_found_continues_with_specified_name(self):
        """异常流程：指定人找不到 → 不卡住，返回指定名供 profile.specified_name。"""
        result, unresolved = _run_detect(
            "指定处理人：赵不存在",
            [_complete()],
            everyone=False,
        )
        assert result is None
        assert unresolved == "赵不存在"

    def test_no_specified_person(self):
        """正常流程：未指定人 → 继续智能派单，无指定名。"""
        result, unresolved = _run_detect("车辆定位漂移", [_complete()])
        assert result is None
        assert unresolved is None


class TestStep0StrongPhrases:
    """强信号文案：提单 Agent 写入描述的几种写法都要抽出人名。"""

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("指定处理人：张三", "张三"),
            ("指定处理人:张三", "张三"),
            ("[指定处理人：张三] 现场报障", "张三"),
            ("指定人：李四", "李四"),
            ("指定人员：王五", "王五"),
            ("[指定处理人：张三、李四]", "张三"),
            ("[指定处理人：张三、李四、王五]", "张三"),
            ("车辆定位漂移", None),
            ("转给张三", None),
            ("用户指定处理人：罗昊。", "罗昊"),
            ("可通过不同的人更新进信息树。用户指定处理人：罗昊。", "罗昊"),
            ("指定处理人：张三！", "张三"),
            ("指定处理人：李四...", "李四"),
            ("[指定处理人：王五。]", "王五"),
            ("这个问题建议由罗昊处理", "罗昊"),
            ("建议让张三跟进一下", "张三"),
            ("建议请李四看一下地图", "李四"),
            ("建议交给王五", "王五"),
            ("建议安排给赵六负责", "赵六"),
            ("建议最早2.5.0要更新掉", None),
            ("罗昊才是负责这个的", "罗昊"),
            ("张三才是负责地图编辑的", "张三"),
            ("应该是李四负责", "李四"),
            ("应该由王五来负责这块", "王五"),
            ("其实是赵六负责的", "赵六"),
            ("【重新派单备注】钱七才是负责人", "钱七"),
        ],
    )
    def test_extract_strong_preferred_phrases(self, text, expected):
        """强信号文案（指定/建议/负责/句末标点）统一抽人名。"""
        names = preferred._parse_strong_preferred_names(text)
        assert (names[0] if names else None) == expected

    def test_owner_phrase_assigns_on_redispatch_remark(self):
        """正常流程：重派备注写『某某才是负责的』→ 直接派此人。"""
        result, unresolved = _run_detect(
            "后台页面优化",
            [_complete()],
            description="原描述。\n【重新派单备注】张三才是负责这个模块的",
        )
        assert result is not None
        assert result.engineer_id == "u-zhang"
        assert result.matched_pref is True
        assert unresolved is None

    def test_suggest_assigns_without_llm(self):
        """正常流程：建议由张三处理 → 直接派张三。"""
        result, unresolved = _run_detect(
            "后台页面优化",
            [_complete()],
            description="用户提出需求优化信息树。建议由张三处理。",
        )
        assert result is not None
        assert result.engineer_id == "u-zhang"
        assert result.matched_pref is True
        assert unresolved is None

    def test_parse_multi_names(self):
        """多人指定保留原顺序，第一人未找到时仍能继续匹配。"""
        parse = preferred._parse_strong_preferred_names
        assert parse("[指定处理人：张三]") == ["张三"]
        assert parse("[指定处理人：张三、李四]") == ["张三", "李四"]
        assert parse("指定处理人：张三，李四") == ["张三", "李四"]

    def test_in_description_not_title(self):
        """正常流程：人名写在描述里（提单 Agent 实际落点）也能命中。"""
        result, unresolved = _run_detect(
            "虚拟车任务不执行",
            [_complete()],
            description="[指定处理人：张三] 任务停留在下发阶段",
        )
        assert result is not None
        assert result.engineer_id == "u-zhang"
        assert unresolved is None

    def test_multi_assigns_first(self):
        """正常流程：[指定处理人：张三、李四] → 派张三，打 specified_multi。"""
        result, unresolved = _run_detect(
            "虚拟车任务不执行",
            [_complete(), _complete("李四", "u-li")],
            description="[指定处理人：张三、李四] 任务停留在下发阶段",
        )
        assert result is not None
        assert result.engineer_id == "u-zhang"
        assert result.preferred_id == "u-zhang"
        assert result.matched_pref is True
        assert (result.profile or {}).get("specified_multi") is True
        assert unresolved is None
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id=result.engineer_id,
            preferred_id=result.preferred_id,
            pinyin_match=result.pinyin_match,
            name_collision=result.name_collision,
            profile=result.profile,
        )
        assert build_redispatch_tip(log, {"u-zhang": "张三", "u-li": "李四"}) == (
            "工单暂时只允许分配一个处理人"
        )

    def test_multi_skips_to_next(self):
        """正常流程：第一人找不到 → 派第二人，仍打 specified_multi。"""
        result, unresolved = _run_detect(
            "虚拟车任务不执行",
            [_complete("李四", "u-li")],
            everyone=False,
            description="[指定处理人：赵不存在、李四] 任务停留在下发阶段",
        )
        assert result is not None
        assert result.engineer_id == "u-li"
        assert result.preferred_id == "u-li"
        assert (result.profile or {}).get("specified_multi") is True
        assert unresolved is None

    def test_multi_none_found(self):
        """异常流程：名单里的人都找不到 → 记下第一个名字，走智能派单。"""
        result, unresolved = _run_detect(
            "虚拟车任务不执行",
            [_complete()],
            everyone=False,
            description="[指定处理人：赵不存在、钱也没有]",
        )
        assert result is None
        assert unresolved == "赵不存在"


class TestStep0WeakPhrases:
    """弱信号：转给 / 给…看一下 等，走 LLM 抽人名，tip 出口与强信号相同。"""

    def test_maybe_has_preferred_triggers(self):
        """正常流程：常见口语能进弱信号；纯报障不进。"""
        maybe = preferred._maybe_has_preferred
        assert maybe("转给张三")
        assert maybe("这个给张三看一下")
        assert maybe("让李四处理")
        assert maybe("请王五来处理")
        assert maybe("派给赵六")
        assert maybe("安排给钱七")
        assert maybe("找周八跟进")
        assert maybe("建议由罗昊处理")
        assert maybe("建议让张三跟进")
        assert maybe("罗昊才是负责这个的")
        assert maybe("应该是张三负责")
        assert not maybe("车辆定位漂移，任务下发失败")

    def test_weak_hit_assigns(self):
        """正常流程：转给张三 → LLM 抽出姓名 → 派此人。"""
        result, unresolved = _run_weak(
            "这个问题转给张三",
            [_complete()],
            '{"has_preference": true, "preferred_name": "张三"}',
        )
        assert result is not None
        assert result.engineer_id == "u-zhang"
        assert result.matched_pref is True
        assert unresolved is None

    def test_weak_not_found_keeps_specified_name(self):
        """异常流程：口语指定了但人找不到 → specified_name 留给 tip。"""
        result, unresolved = _run_weak(
            "转给赵不存在",
            [_complete()],
            '{"has_preference": true, "preferred_name": "赵不存在"}',
            everyone=False,
        )
        assert result is None
        assert unresolved == "赵不存在"

    def test_weak_llm_false_is_unspecified(self):
        """边界：预判误报、LLM 认为没指定 → 不算指定人，无 tip 名。"""
        result, unresolved = _run_weak(
            "给现场看一下日志",
            [_complete()],
            '{"has_preference": false, "preferred_name": null}',
        )
        assert result is None
        assert unresolved is None


class TestStep0TipOutlet:
    """GET 出口：build_redispatch_tip 读同一组日志字段。"""

    def test_complete_no_tip(self):
        """正常流程：已派到指定人且画像完整 → 不提醒。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-zhang",
            preferred_id="u-zhang",
            pinyin_match=False,
            name_collision=False,
            profile={"dept": "智能规划研究院", "missing": []},
        )
        assert build_redispatch_tip(log, {"u-zhang": "张三"}) is None

    def test_yaorenba_field_entry_tip(self):
        """正常流程：挂在摇人吧但内容是现场问题 → 提单人侧温和提醒改项目。"""
        from app.services.redispatch_tip_service import (
            YAORENBA_FIELD_ENTRY_ASSIGNEE_TIP,
            YAORENBA_FIELD_ENTRY_TIP,
            build_redispatch_tip,
            yaorenba_assignee_tip,
        )

        log = SimpleNamespace(
            assigned_id="u-zhang",
            preferred_id=None,
            pinyin_match=False,
            name_collision=False,
            profile={"yaorenba_field_entry": True, "missing": []},
        )
        tip = build_redispatch_tip(log, {"u-zhang": "张三"})
        assert tip == YAORENBA_FIELD_ENTRY_TIP
        assert "不是派单判错" not in tip
        assert "建议之后提单" in tip
        assert "派单容易不准" in tip
        # 接单人话术：角度不同，提示可能需转派
        assignee = yaorenba_assignee_tip(log.profile)
        assert assignee == YAORENBA_FIELD_ENTRY_ASSIGNEE_TIP
        assert "核对" in assignee
        assert "按服务平台候选" not in assignee
        assert "转派" in assignee
        assert assignee != tip

    def test_incomplete_tip(self):
        """正常流程：已派到指定人但画像不完整。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-zhang",
            preferred_id="u-zhang",
            pinyin_match=False,
            name_collision=False,
            profile={"missing": ["department"]},
        )
        assert build_redispatch_tip(log, {"u-zhang": "张三"}) == "您指定的接单人画像不完整。"

    def test_specified_multi_tip(self):
        """正常流程：指定多人且第一人画像不完整 → 两条 tip 叠加。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-zhang",
            preferred_id="u-zhang",
            pinyin_match=False,
            name_collision=False,
            profile={"specified_multi": True, "missing": ["department"]},
        )
        assert build_redispatch_tip(log, {"u-zhang": "张三"}) == (
            "工单暂时只允许分配一个处理人；接单人画像不完整。"
        )

    def test_pinyin_tip(self):
        """正常流程：拼音命中，对照用户原文和系统找到的人。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-jia",
            preferred_id="u-jia",
            pinyin_match=True,
            name_collision=False,
            profile={"specified_name": "加双", "missing": []},
        )
        assert (
            build_redispatch_tip(log, {"u-jia": "贾爽"})
            == "系统找到的是【贾爽】没有您指定的【加双】，有可能不准确"
        )

    def test_pinyin_and_missing_tip(self):
        """正常流程：拼音对照句叠加画像时不写「您指定的」。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-jia",
            preferred_id="u-jia",
            pinyin_match=True,
            name_collision=False,
            profile={"specified_name": "加双", "missing": ["department"]},
        )
        assert (
            build_redispatch_tip(log, {"u-jia": "贾爽"})
            == "系统找到的是【贾爽】没有您指定的【加双】，有可能不准确；接单人画像不完整。"
        )

    def test_pinyin_tip_without_specified_name(self):
        """正常流程：没有 specified_name 就不从 reasoning 猜原文。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-jia",
            preferred_id="u-jia",
            pinyin_match=True,
            name_collision=False,
            profile={"missing": []},
            reasoning="提单Agent指定接单人: 加双 → 匹配 贾爽（按拼音匹配）",
        )
        assert build_redispatch_tip(log, {"u-jia": "贾爽"}) == "系统找到的是【贾爽】，有可能不准确"

    def test_specified_not_found_tip(self):
        """异常流程：指定人找不到，只有 specified_name。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-other",
            preferred_id=None,
            pinyin_match=False,
            name_collision=False,
            profile={"specified_name": "赵不存在", "missing": []},
        )
        assert (
            build_redispatch_tip(log, {"u-other": "李四"}) == "没找到您指定的【赵不存在】，已按智能派单处理"
        )

    def test_redispatch_unmatched_uses_detail(self):
        """正常流程：重派未派到倾向人 → 详情模板（原因+下一步），不用短句。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-li",
            preferred_id="u-zhang",
            pinyin_match=False,
            name_collision=False,
            reasoning="更熟现场模块",
            candidates=[],
            profile={"missing": []},
        )
        tip = build_redispatch_tip(log, {"u-zhang": "张三", "u-li": "李四"})
        assert tip == (
            "很抱歉，未派给您指定的【张三】；"
            "已优先改派给【李四】处理，原因：更熟现场模块。"
            "如需【张三】接单，可 @ 接单人 转派或重新派单。"
        )

    def test_redispatch_unmatched_pref_incomplete(self):
        """正常流程：倾向人画像不全 → 详情里引导补画像，不叠接单人短句。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-li",
            preferred_id="u-zhang",
            pinyin_match=False,
            name_collision=False,
            reasoning="",
            candidates=[{"engineer_id": "u-zhang", "missing": ["department"]}],
            profile={"missing": ["department"]},
        )
        tip = build_redispatch_tip(log, {"u-zhang": "张三", "u-li": "李四"})
        assert "未派给您指定的【张三】" in tip
        assert "已优先改派给【李四】" in tip
        assert "您倾向的【张三】画像不完整（缺：部门）" in tip
        assert "暂未采纳" not in tip
        assert "接单人画像不完整" not in tip

    def test_collision_random_and_missing_tip(self):
        """正常流程：同名随机 + 画像缺项 → 提醒随机选了谁，并请补充画像。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-1",
            preferred_id="u-1",
            pinyin_match=False,
            name_collision=True,
            profile={
                "missing": ["department", "responsibility_modules"],
                "collision_random": True,
            },
        )
        assert (
            build_redispatch_tip(log, {"u-1": "张三"})
            == "指派人存在同名，已随机选择【张三】；接单人画像不完整。"
        )

    def test_collision_eval_tip(self):
        """正常流程：同名按评估选定 → 提醒选了谁。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-1",
            preferred_id="u-1",
            pinyin_match=False,
            name_collision=True,
            profile={"missing": [], "collision_random": False},
        )
        assert build_redispatch_tip(log, {"u-1": "张三"}) == "指派人存在同名，已按评估选择【张三】"

    def test_multi_and_collision_tip(self):
        """正常流程：指定多人且命中同名 → 两条风险都提醒。"""
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id="u-1",
            preferred_id="u-1",
            pinyin_match=False,
            name_collision=True,
            profile={
                "specified_multi": True,
                "missing": [],
                "collision_random": True,
            },
        )
        assert (
            build_redispatch_tip(log, {"u-1": "张三"})
            == "工单暂时只允许分配一个处理人；指派人存在同名，已随机选择【张三】"
        )

    def test_everyone_fallback_incomplete_tip(self):
        """正常流程：准入池没有此人、全量用户兜底派上 → 画像缺项 tip 在。"""
        result, unresolved = _run_detect(
            "指定处理人：张三",
            [],
            everyone=[{"id": "u-zhang", "name": "张三"}],
        )
        assert result is not None
        assert result.engineer_id == "u-zhang"
        assert (result.profile or {}).get("missing")
        assert unresolved is None
        from app.services.redispatch_tip_service import build_redispatch_tip

        log = SimpleNamespace(
            assigned_id=result.engineer_id,
            preferred_id=result.preferred_id,
            pinyin_match=result.pinyin_match,
            name_collision=result.name_collision,
            profile=result.profile,
        )
        assert build_redispatch_tip(log, {"u-zhang": "张三"}) == "您指定的接单人画像不完整。"


def _run_pick(matches, llm_json: str, pick=None):

    async def _go():
        llm = SimpleNamespace(complete=AsyncMock(return_value=llm_json))
        ctx = _ticket("指定处理人：张三")
        with patch("ai.core.get_llm_client", AsyncMock(return_value=llm)):
            if pick is None:
                return await preferred._pick_collision(ctx, "张三", matches)
            with patch(
                "ai.agents.AiDiagnosisPlatform.assigner.pipeline.preferred.random.choice",
                return_value=pick,
            ):
                return await preferred._pick_collision(ctx, "张三", matches)

    return asyncio.run(_go())


class TestPickCollisionCanDetermine:
    """同名 LLM：can_determine:false 才是「无法区分」。"""

    def test_can_determine_false_random(self):
        """异常流程：模型按 prompt 输出 false → 随机选，不再当选中失败。"""
        a, b = _complete("张三", "u-1"), _complete("张三", "u-2")
        winner, reason, rnd = _run_pick([a, b], '{"can_determine": false}', pick=b)
        assert winner.id == "u-2"
        assert "无法区分" in reason
        assert rnd is True

    def test_selected_id_still_wins(self):
        """正常流程：给出名单内 selected_id → 派此人。"""
        a, b = _complete("张三", "u-1"), _complete("张三", "u-2")
        winner, reason, rnd = _run_pick(
            [a, b],
            '{"selected_id":"u-2","reason":"更熟现场"}',
        )
        assert winner.id == "u-2"
        assert reason == "更熟现场"
        assert rnd is False

    def test_weaker_third_skipped_no_llm(self):
        """正常流程：[0缺,1缺] 只留最完整档一人 → 不调 LLM。"""
        a, b = _complete("张三", "u-1"), _incomplete("张三", "u-2")
        llm = SimpleNamespace(complete=AsyncMock(return_value='{"selected_id":"u-2"}'))

        async def _go():
            ctx = _ticket("指定处理人：张三")
            with patch("ai.core.get_llm_client", AsyncMock(return_value=llm)):
                return await preferred._pick_collision(ctx, "张三", [a, b])

        winner, reason, rnd = asyncio.run(_go())
        assert winner.id == "u-1"
        assert rnd is False
        llm.complete.assert_not_called()

    def test_weaker_third_not_in_llm_or_random(self):
        """正常流程：[0缺,0缺,2缺] 残缺第三人既不进 LLM 也不进随机。"""
        a, b = _complete("张三", "u-1"), _complete("张三", "u-2")
        c = _incomplete("张三", "u-3")
        llm = SimpleNamespace(complete=AsyncMock(return_value='{"can_determine": false}'))
        captured = {}

        def _choose(seq):
            captured["pool"] = list(seq)
            return seq[0]

        async def _go():
            ctx = _ticket("指定处理人：张三")
            with patch("ai.core.get_llm_client", AsyncMock(return_value=llm)):
                with patch(
                    "ai.agents.AiDiagnosisPlatform.assigner.pipeline.preferred.random.choice",
                    side_effect=_choose,
                ):
                    return await preferred._pick_collision(ctx, "张三", [a, b, c])

        winner, reason, rnd = asyncio.run(_go())
        assert winner.id == "u-1"
        assert rnd is True
        prompt = llm.complete.await_args.args[0]
        assert "u-3" not in prompt
        assert "u-1" in prompt and "u-2" in prompt
        assert {e.id for e in captured["pool"]} == {"u-1", "u-2"}

    def test_llm_cannot_pick_weaker_third(self):
        """异常流程：模型点名残缺第三人 → 当不在档内，在最完整档随机。"""
        a, b = _complete("张三", "u-1"), _complete("张三", "u-2")
        c = _incomplete("张三", "u-3")
        winner, reason, rnd = _run_pick(
            [a, b, c],
            '{"selected_id":"u-3","reason":"误选"}',
            pick=a,
        )
        assert winner.id == "u-1"
        assert rnd is True
        assert winner.id != "u-3"


class TestStep0EveryoneCollision:
    """准入池没有时，全量在职同名也走最完整档，不取表里第一个。"""

    def test_everyone_two_same_name_picks_collision(self):
        """正常流程：池外两个张三 → 同名抉择，打 name_collision。"""
        a = EngineerProfile(id="u-1", name="张三")
        b = EngineerProfile(id="u-2", name="张三")
        llm = SimpleNamespace(complete=AsyncMock(return_value='{"can_determine": false}'))

        async def _go():
            ctx = _ticket("指定处理人：张三")
            with patch.object(
                preferred,
                "_load_active_rows",
                return_value=[a.model_dump(), b.model_dump()],
            ):
                with patch("ai.core.get_llm_client", AsyncMock(return_value=llm)):
                    with patch(
                        "ai.agents.AiDiagnosisPlatform.assigner.pipeline.preferred.random.choice",
                        return_value=a,
                    ):
                        return await preferred.detect_preferred_assignee(ctx, [])

        result, unresolved = asyncio.run(_go())
        assert result is not None
        assert result.engineer_id == "u-1"
        assert result.name_collision is True
        assert result.matched_pref is True
        assert unresolved is None


class TestStep0WeakPromptDistinguishesQuotedTicket:
    """弱信号 prompt 必须提醒区分「转述别的工单指定人」与「本单指定人」。

    回归背景：工单 #872 描述里复述了 #870 的诉求
    （「工单 #870（…）用户要求重新派单给汪海波。」），
    Step0 弱信号 LLM 误把 #870 的指定人当成 #872 本单要指定的人。
    """

    def test_prompt_has_quoted_ticket_guard(self):
        """正常流程：prompt 含转述/引用他单的反例与判定要点。"""
        from ai.agents.AiDiagnosisPlatform.assigner.prompts.step0 import build_weak

        prompt = build_weak(_ticket("工单处理人派单错误需重新派单"))
        # 反例：引用他单里的人名不算本单指定
        assert "转述" in prompt
        assert "别的工单" in prompt
        # 正例仍在：本单指派意图（含"客服说让X看看"这类转达）要认
        assert "客服说让汪海波看看" in prompt
        # 判定要点：本单 vs 另一张单
        assert "本单" in prompt and "另一张单" in prompt
        # 补例：历史叙述不算；重派备注明确换人要认
        assert "上次汪海波处理过" in prompt
        assert "再派给汪海波" in prompt

    def test_prompt_still_keeps_all_intent_examples(self):
        """正常流程：原有典型表达清单不被削弱（重派备注场景仍要认）。"""
        from ai.agents.AiDiagnosisPlatform.assigner.prompts.step0 import build_weak

        prompt = build_weak(_ticket("车辆定位漂移"))
        for phrase in (
            "这个给张三看一下",
            "让李四处理",
            "建议由某某某处理",
            "某某某才是负责这个的",
            "（重新派单备注里也常出现以上说法）",
        ):
            assert phrase in prompt

    def test_prompt_includes_ticket_fields(self):
        """正常流程：关键区分段不挤掉【工单】字段块。"""
        from ai.agents.AiDiagnosisPlatform.assigner.prompts.step0 import build_weak

        prompt = build_weak(_ticket("调度平台报无法解析电梯所在地图", "mapId=HY_5"))
        assert "【工单】" in prompt
        assert "调度平台报无法解析电梯所在地图" in prompt
        assert "mapId=HY_5" in prompt

    def test_collision_prompt_includes_duty_cards(self):
        """正常流程：同名抉择带责任模块/职责，不只姓名串。"""
        from ai.agents.AiDiagnosisPlatform.assigner.prompts.step0 import build_collision

        a = _complete("张三", "u-a")
        b = EngineerProfile(
            id="u-b",
            name="张三",
            department="智能移动研究院",
            job_level=1,
            responsibility_modules={"车端软件": {"定位": ["SLAM"]}},
            duty_text="负责定位",
        )
        prompt = build_collision(_ticket("定位漂移"), [a, b])
        assert "责任模块:" not in prompt
        assert "职责:负责前端" in prompt
        assert "职责:负责定位" in prompt
        assert "ID:u-a" in prompt and "ID:u-b" in prompt
        assert "优先选部门和职责" in prompt

    def test_everyone_single_no_collision(self):
        """正常流程：池外只有一个张三 → 不打同名。"""
        result, unresolved = _run_detect(
            "指定处理人：张三",
            [],
            everyone=[{"id": "u-zhang", "name": "张三"}],
        )
        assert result is not None
        assert result.engineer_id == "u-zhang"
        assert result.name_collision is False


class TestStep0BlocksRedispatch:
    """重派拦截看首轮是否真派上，不看 specified_name。"""

    def test_pinyin_hit_still_blocks(self):
        """边界：拼音命中写了 specified_name，人已派上 → 仍拦截。"""
        from app.services.redispatch_tip_service import step0_blocks_redispatch

        log = SimpleNamespace(
            matched_pref=True,
            preferred_id="u-jia",
            assigned_id="u-jia",
            profile={"specified_name": "加双"},
        )
        assert step0_blocks_redispatch(log) == "u-jia"

    def test_multi_second_person_blocks_with_assignee(self):
        """边界：指定张三、李四实际派了李四 → 拦截 id 是李四。"""
        from app.services.redispatch_tip_service import step0_blocks_redispatch

        log = SimpleNamespace(
            matched_pref=True,
            preferred_id="u-li",
            assigned_id="u-li",
            profile={"specified_multi": True},
        )
        assert step0_blocks_redispatch(log) == "u-li"

    def test_not_found_allows(self):
        """异常流程：找不到指定人走了智能派单 → 放行。"""
        from app.services.redispatch_tip_service import step0_blocks_redispatch

        log = SimpleNamespace(
            matched_pref=None,
            preferred_id=None,
            assigned_id="u-other",
            profile={"specified_name": "赵不存在"},
        )
        assert step0_blocks_redispatch(log) is None

    def test_later_redispatch_log_not_used(self):
        """边界：只认首轮；本函数不看最新一轮表单倾向人。"""
        from app.services.redispatch_tip_service import step0_blocks_redispatch

        first = SimpleNamespace(
            matched_pref=None,
            preferred_id=None,
            assigned_id="u-smart",
            profile={"specified_name": "赵不存在"},
        )
        assert step0_blocks_redispatch(first) is None


class TestStep0LlmJson:
    """弱信号 JSON：中文引号也能解析。"""

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("好的\n{“has_preference”: true, “preferred_name”: “张三”}", "张三"),
            ('{"has_preference": true, "preferred_name": "李四"}', "李四"),
        ],
    )
    def test_loads_json_with_quotes_and_plain(self, raw, expected):
        """标准 JSON 与中文引号包 JSON 都能抽出人名。"""
        data = preferred._loads_llm_json(raw)
        assert data is not None
        assert data.get("has_preference") is True
        assert data.get("preferred_name") == expected


class TestAdmissionJobLevel:
    """智能派单准入：职级也要有，旧单责任树空不影响准入。"""

    @pytest.mark.parametrize(
        "row,expected_id",
        [
            (
                {
                    "id": "u-0",
                    "name": "零级",
                    "department": "智能规划研究院",
                    "job_level": 0,
                    "responsibility_modules": {"摇人吧服务号": {"前端": ["页面"]}},
                },
                None,
            ),
            (
                {
                    "id": "u-1",
                    "name": "一线",
                    "department": "智能规划研究院",
                    "job_level": 1,
                    "responsibility_modules": {"摇人吧服务号": {"前端": ["页面"]}},
                },
                "u-1",
            ),
            (
                {
                    "id": "u-2",
                    "name": "一线",
                    "department": "智能规划研究院",
                    "job_level": 1,
                    "responsibility_modules": {},
                },
                "u-2",
            ),
        ],
    )
    def test_build_profiles_enforces_job_level(self, row, expected_id):
        from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import _build_profiles

        out = _build_profiles([row])
        assert [p.id for p in out] == ([expected_id] if expected_id else [])


@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("project,title,expected", [
    ("摇人吧服务号", "XQE-1 无法充电", True),
    ("摇人吧服务号提单", "地图未更新", True),
    ("摇人吧服务号", "登录失败", False),
    ("现场项目", "车辆异常", False),
])
def test_project_entry_advice_preserves_assignment(direct, project, title, expected):
    from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow import DispatchFlow
    from ai.agents.AiDiagnosisPlatform.assigner.schemas import AssignmentResult

    ticket = _ticket(title, "补充信息").model_copy(update={"project_name": project})
    result = AssignmentResult(engineer_id="u-zhang", engineer_name="张三", confidence_score=0.9,
                              decision_type="auto", reasoning="按职责匹配", profile={"dual_tree": {"domain": "调度"}})
    out = DispatchFlow()._finalize_assignment(ticket, result, [_complete()], "派单", "[test]", direct=direct)
    assert bool(out.profile.get("yaorenba_field_entry")) is expected
    assert out.profile["dual_tree"] == {"domain": "调度"}
    assert (out.engineer_id, out.reasoning) == ("u-zhang", "按职责匹配")
