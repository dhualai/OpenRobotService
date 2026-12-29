"""DispatchFlow 辅助函数：画像字典 / 候选快照 / 同名检测 / 画像完整性。

不调 LLM、不连库。
运行（仓库根）：
    pytest ai/agents/AiDiagnosisPlatform/assigner/tests/test_helpers.py -v
"""

from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow import (
    _dup_names,
    _fallback_candidates,
)
from ai.agents.AiDiagnosisPlatform.assigner.pipeline.preferred import _step0_winner_profile
from ai.agents.AiDiagnosisPlatform.assigner.schemas import EngineerProfile


def _eng(
    eid="u1",
    name="张三",
    dept="智能规划研究院",
    job_level=1,
    modules=None,
    duty="负责前端",
) -> EngineerProfile:
    return EngineerProfile(
        id=eid,
        name=name,
        department=dept,
        job_level=job_level,
        responsibility_modules=modules or {"调度USP": {"监控": ["路径规划"]}},
        duty_text=duty,
    )


class TestEngineerProfileDict:
    """dispatch_profile：画像字典 + missing 判定。"""

    def test_complete_profile_no_missing(self):
        eng = _eng()
        d = eng.dispatch_profile()
        assert d["dept"] == "智能规划研究院"
        assert d["job_level"] == 1
        assert d["modules"] == ["路径规划"]
        assert d["duty"] == "负责前端"
        assert d["missing"] == []

    def test_missing_department(self):
        eng = EngineerProfile(
            id="u1", name="张三", job_level=1, responsibility_modules={"调度USP": {"监控": ["路径规划"]}}
        )
        d = eng.dispatch_profile()
        assert "department" in d["missing"]

    def test_missing_job_level(self):
        """异常流程：job_level=0 视为缺失。"""
        eng = EngineerProfile(
            id="u1",
            name="张三",
            department="dept",
            job_level=0,
            responsibility_modules={"调度USP": {"监控": ["路径规划"]}},
        )
        d = eng.dispatch_profile()
        assert "job_level" in d["missing"]

    def test_missing_responsibility_modules(self):
        """旧单树字段为空不影响双树准入。"""
        eng = EngineerProfile(id="u1", name="张三", department="dept", job_level=1)
        d = eng.dispatch_profile()
        assert d["missing"] == []

    def test_all_missing(self):
        eng = EngineerProfile(id="u1", name="张三", job_level=0)
        d = eng.dispatch_profile()
        assert set(d["missing"]) == {"department", "job_level"}


class TestStep0WinnerProfile:
    """_step0_winner_profile：Step0 落库画像特殊字段。"""

    def test_basic(self):
        eng = _eng()
        prof = _step0_winner_profile(eng)
        assert prof["dept"] == "智能规划研究院"
        assert prof["missing"] == []

    def test_collision_random_flag(self):
        eng = _eng()
        prof = _step0_winner_profile(eng, collision_random=True)
        assert prof["collision_random"] is True

    def test_specified_name_when_different(self):
        """正常流程：用户原文与工程师名不同时写入 specified_name。"""
        eng = _eng(name="贾爽")
        prof = _step0_winner_profile(eng, specified_name="加双")
        assert prof["specified_name"] == "加双"

    def test_specified_name_not_written_when_same(self):
        """正常流程：用户原文与工程师名相同时不写 specified_name。"""
        eng = _eng(name="张三")
        prof = _step0_winner_profile(eng, specified_name="张三")
        assert "specified_name" not in prof

    def test_specified_multi_flag(self):
        eng = _eng()
        prof = _step0_winner_profile(eng, specified_multi=True)
        assert prof["specified_multi"] is True


class TestCandidatesSnapshot:
    """兜底候选只服务于重派弹窗，不能产生模型分数或命中标签。"""

    def test_stable_order(self):
        shot = _fallback_candidates([_eng("u2", "乙"), _eng("u1", "甲")])
        assert [(row["rank"], row["engineer_id"]) for row in shot] == [(1, "u2"), (2, "u1")]

    def test_topk_limit(self):
        engs = [_eng(f"u{i}", f"名{i}") for i in range(15)]
        assert len(_fallback_candidates(engs, topk=5)) == 5
        assert len(_fallback_candidates(engs)) == 10

    def test_empty_pool(self):
        assert _fallback_candidates([]) == []

    def test_profile_priority_before_limit(self):
        bare = EngineerProfile(id="u2", name="乙", job_level=0)
        shot = _fallback_candidates([bare, _eng("u1", "甲")], topk=1)
        assert [row["engineer_id"] for row in shot] == ["u1"]

    def test_missing_profile_preserved(self):
        row = _fallback_candidates([EngineerProfile(id="u2", name="乙", job_level=0)])[0]
        assert set(row["missing"]) == {"department", "job_level"}

    def test_fallback_schema(self):
        row = _fallback_candidates([_eng()])[0]
        assert row["scores"] == dict(llm=0, similar=0, cluster=0, history=0, total=0)
        assert row["tags"] == []


class TestDualTreeProfile:
    def test_department_only(self):
        assert _eng(job_level=0).missing_fields() == ["job_level"]

    def test_job_level_only(self):
        assert _eng(dept=None).missing_fields() == ["department"]

    def test_legacy_modules_cannot_replace_both_fields(self):
        assert _eng(dept=None, job_level=0).missing_fields() == ["department", "job_level"]

    def test_complete_before_partial_before_empty(self):
        partial = _eng("partial", job_level=0)
        empty = _eng("empty", dept=None, job_level=0)
        full = EngineerProfile(id="full", name="甲", department="研发", job_level=1)
        rows = _fallback_candidates([empty, partial, full])
        assert [row["engineer_id"] for row in rows] == ["full", "partial", "empty"]

    def test_blank_department_rejected_even_with_modules(self):
        from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import _build_profiles

        rows = [
            dict(
                id="empty", name="乙", department="  ", job_level=1, responsibility_modules={"旧": ["模块"]}
            ),
            dict(id="full", name="甲", department="研发", job_level=1),
        ]
        assert [e.id for e in _build_profiles(rows)] == ["full"]


class TestDupNames:
    """_dup_names：同名检测。"""

    def test_no_duplicates(self):
        engs = [_eng("u1", "甲"), _eng("u2", "乙")]
        assert _dup_names(engs) == set()

    def test_duplicates_found(self):
        engs = [_eng("u1", "张三"), _eng("u2", "张三"), _eng("u3", "李四")]
        assert _dup_names(engs) == {"张三"}

    def test_empty_name_not_counted(self):
        engs = [EngineerProfile(id="u1", name=""), EngineerProfile(id="u2", name="")]
        assert _dup_names(engs) == set()

    def test_multiple_dup_names(self):
        engs = [
            _eng("u1", "张三"),
            _eng("u2", "张三"),
            _eng("u3", "李四"),
            _eng("u4", "李四"),
        ]
        assert _dup_names(engs) == {"张三", "李四"}
