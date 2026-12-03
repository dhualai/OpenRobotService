"""双树派单集成测试：覆盖 resp_trees 目录装载、语义提名、多人裁决、DispatchFlow primary/shadow 分流。

全本地内存 DB / mock LLM，不依赖外部网络或生产库。
运行：
    pytest ai/agents/AiDiagnosisPlatform/assigner/tests/test_dual_tree_integration.py -v
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.dialects.mysql import TINYINT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker


@compiles(TINYINT, "sqlite")
def _compile_tinyint_sqlite(type_, compiler, **kw):
    return "INTEGER"

from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import run_dual_tree
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import (
    DualTreeExperiment,
    match_vehicle,
    nominate,
)
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.catalog import (
    Catalog,
    OrgNode,
    SkillLeaf,
    load_catalog,
    parse_vehicle_models,
)
from ai.agents.AiDiagnosisPlatform.assigner.filtering.routing_schemas import (
    DeptRoutingResult,
    ProductRoutingResult,
    TightenResult,
)
from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow import DispatchFlow
from ai.agents.AiDiagnosisPlatform.assigner.schemas import (
    AssignmentResult,
    EngineerProfile,
    TicketContext,
)


class _MockLlm:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    async def complete(self, prompt, **kwargs):
        self.prompts.append(prompt)
        if not self.responses:
            return "{}"
        return self.responses.pop(0)


def _eng(eid, name, dept="智能规划研究院", job_level=1, duty="负责日常排查"):
    return EngineerProfile(
        id=eid,
        name=name,
        department=dept,
        job_level=job_level,
        responsibility_modules={"调度USP": {"监控": ["路径规划"]}},
        duty_text=duty,
    )


def _ticket(**kw):
    base = dict(
        id="t-dt",
        title="调度路径异常",
        problem_description="车一直规划不出路径",
        status="new",
    )
    base.update(kw)
    return TicketContext(**base)


def _cfg(**kw):
    data = dict(
        job_level_penalty={1: 1.0, 2: 0.90, 3: 0.90},
        preferred_floor=0.9,
        llm_decision_topk=0,
        preferred_assignee_enabled=True,
        preferred_assignee_force_keep=True,
        department_routing={},
        product_routing={},
        history_recall={},
        vague_strong_signals={"enabled": True},
        dual_tree_mode="primary",
    )
    data.update(kw)
    return SimpleNamespace(**data)


class TestCatalogFromRespTrees:
    """从 resp_trees / resp_nodes / resp_node_links 装载双树目录。"""

    def test_load_resp_trees_solid_only_and_vehicle_map(self):
        import sys
        from pathlib import Path
        backend_dir = str(Path(__file__).resolve().parents[5] / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)

        from app.models.base import Base
        from app.models.identity import UserDB
        from app.models.organization import Company, Department
        from app.models.resp_tree import RespNode, RespNodeLink, RespTree

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(
            engine,
            tables=[
                UserDB.__table__,
                Company.__table__,
                Department.__table__,
                RespTree.__table__,
                RespNode.__table__,
                RespNodeLink.__table__,
            ],
        )
        Session = sessionmaker(bind=engine)
        db = Session()
        try:
            db.add_all([
                UserDB(id="u1", username="u1", password_hash="x", name="专人甲", status="active", job_level=1),
                UserDB(id="u2", username="u2", password_hash="x", name="领导乙", status="active", job_level=2),
                UserDB(id="u3", username="u3", password_hash="x", name="虚线丙", status="active", job_level=1),
                UserDB(id="u4", username="u4", password_hash="x", name="前移丁", status="active", job_level=1),
            ])
            t_skill = RespTree(kind="skill", name="技能·六域")
            t_org = RespTree(kind="org", name="公司组织")
            db.add_all([t_skill, t_org])
            db.flush()

            # 技能树：调度系统 -> 调度统筹(u2 leader) -> 路径规划(u1 specialist + u2 leader + u3 dotted)
            d_disp = RespNode(tree_id=t_skill.id, parent_id=None, name="调度系统", node_kind="umbrella")
            db.add(d_disp)
            db.flush()
            n_coord = RespNode(tree_id=t_skill.id, parent_id=d_disp.id, name="调度统筹", node_kind="module", description="统筹")
            db.add(n_coord)
            db.flush()
            n_path = RespNode(
                tree_id=t_skill.id, parent_id=n_coord.id, name="单车路径规划",
                node_kind="leaf", keywords=["路径规划", "VDA5050"], description="单车算路",
            )
            db.add(n_path)
            db.flush()

            db.add_all([
                RespNodeLink(user_id="u2", node_id=n_coord.id, link_type="solid", role="leader"),
                RespNodeLink(user_id="u1", node_id=n_path.id, link_type="solid", role="specialist"),
                RespNodeLink(user_id="u2", node_id=n_path.id, link_type="solid", role="leader"),
                RespNodeLink(user_id="u3", node_id=n_path.id, link_type="dotted", role="specialist"),
            ])

            # 组织树：车体硬件 -> 中力(company) -> 前移式事业部(XQE122, u4 solid, u3 dotted)
            o_hw = RespNode(tree_id=t_org.id, parent_id=None, name="车体硬件", node_kind="umbrella")
            db.add(o_hw)
            db.flush()
            o_comp = RespNode(tree_id=t_org.id, parent_id=o_hw.id, name="浙江中力", node_kind="org", org_kind="company")
            db.add(o_comp)
            db.flush()
            o_dept = RespNode(
                tree_id=t_org.id, parent_id=o_comp.id, name="前移式事业部",
                node_kind="org", org_kind="department", vehicle_models="XQE122、XQE150",
            )
            db.add(o_dept)
            db.flush()
            db.add_all([
                RespNodeLink(user_id="u4", node_id=o_dept.id, link_type="solid", role="member"),
                RespNodeLink(user_id="u3", node_id=o_dept.id, link_type="dotted", role="member"),
            ])
            db.commit()

            cat = load_catalog(db)
            assert cat.source == "resp_trees"
            assert cat.vehicle_map["XQE122"] == str(o_dept.id)
            assert cat.vehicle_map["XQE150"] == str(o_dept.id)

            # 技能节点：虚线 u3 不进 engineer_ids；同节点优先非 leader（仅 u1）
            path_leaf = next(l for l in cat.leaves if l.name == "单车路径规划")
            assert "u3" not in path_leaf.engineer_ids
            assert "u3" in path_leaf.dotted_engineer_ids
            assert path_leaf.effective_engineer_ids() == ["u1"]

            # 仅挂 leader 的统筹节点，effective_engineer_ids 返回 leader u2
            coord_leaf = next(l for l in cat.leaves if l.name == "调度统筹")
            assert coord_leaf.effective_engineer_ids() == ["u2"]

            # 组织节点：虚线 u3 不进 member_ids
            hw_dept = next(d for d in cat.departments if d.name == "前移式事业部")
            assert hw_dept.member_ids == ["u4"]
            assert hw_dept.dotted_member_ids == ["u3"]
            assert hw_dept.company_name == "浙江中力"
        finally:
            db.close()

    def test_parse_vehicle_models_and_case_insensitive_match(self):
        assert parse_vehicle_models("XSC121、XS081, XCS151") == ["XSC121", "XS081", "XCS151"]
        assert match_vehicle("xqe122-标准版", {"XQE122": "366"}) == "366"


class TestDualTreeProductionAlgorithm:
    """生产模式双树搜索：语义兜底、单部门直选、大小写不敏感匹配。"""

    def test_semantic_fallback_and_auto_single_dept(self):
        cat = Catalog(
            leaves=[
                SkillLeaf(
                    id="s1", product="调度统筹", iface="路径规划", name="单车路径规划",
                    keywords=["蓝路径"], anchor="", engineer_ids=["u1"], domain="调度系统",
                    description="单车找路", path="调度统筹 / 路径规划 / 单车路径规划",
                ),
            ],
            departments=[
                OrgNode(id="o1", name="智能规划研究院", domain="调度系统", profile_text="调度", member_ids=["u1", "u2"]),
            ],
            names={"u1": "徐浩南", "u2": "王卓"},
            source="resp_trees",
        )
        # 无关键词命中 -> 触发 semantic_nominate_and_weigh；单部门自动选定 -> 不再调 choose_department
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.95,"reason":"调度算路"}]}',
            '{"leaves":[{"id":"s1","weight":0.9,"reason":"语义匹配单车路径"}]}',
        ])
        exp = DualTreeExperiment(cat, semantic_skill_fallback=True, auto_select_single_dept=True)
        res = asyncio.run(exp.run({"title": "车子一直找不到路线", "problem_description": "现场卡住"}, llm))
        assert res.issues == []
        assert len(llm.prompts) == 2
        assert res.people[0].user_id == "u1"
        assert res.people[0].sides == ["技能", "组织"]

    def test_case_insensitive_keyword_nomination(self):
        leaf = SkillLeaf(
            id="s1", product="车端统筹", iface="车端统筹", name="车载通信",
            keywords=["VDA5050"], anchor="", engineer_ids=["u1"], domain="车端软件",
        )
        assert [x.id for x in nominate([leaf], "vda5050 协议超时")] == ["s1"]


class TestDualTreeAdapterAndArbitration:
    """adapter.run_dual_tree：单人直出、多人 LLM 裁决、重派避开原处理人、异常降级。"""

    def _sample_catalog(self):
        return Catalog(
            leaves=[
                SkillLeaf(
                    id="s1", product="调度统筹", iface="路径规划", name="单车路径规划",
                    keywords=["路径规划"], anchor="", engineer_ids=["u1", "u2"], domain="调度系统",
                    description="单车算路", path="调度统筹 / 路径规划 / 单车路径规划",
                ),
            ],
            departments=[
                OrgNode(id="o1", name="智能规划研究院", domain="调度系统", profile_text="调度", member_ids=["u1", "u2", "u_alt"]),
            ],
            names={"u1": "徐浩南", "u2": "贾爽", "u_alt": "测试小号"},
            source="resp_trees",
        )

    def test_multi_candidate_triggers_llm_arbitration(self):
        cat = self._sample_catalog()
        engs = [
            _eng("u1", "徐浩南", duty="常规路径规划、充电休息"),
            _eng("u2", "贾爽", duty="单车路径规划、智能派单"),
        ]
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9,"reason":"调度"}]}',
            '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
            '{"engineer_id":"u2","confidence":0.91,"reason":"贾爽负责单车路径规划且非原处理人"}',
        ])
        res = asyncio.run(run_dual_tree(
            _ticket(), engs,
            prev_assignee_id="u1",
            llm=llm, catalog=cat,
        ))
        assert res is not None
        assert res.engineer_id == "u2"
        assert res.engineer_name == "贾爽"
        assert res.confidence_score == 0.91
        assert "双树派单" in res.reasoning
        assert res.profile["dual_tree"]["source"] == "resp_trees"
        assert res.candidates[0]["engineer_id"] == "u2"
        # 裁决 prompt 应带上原不满意处理人标签
        assert "原不满意处理人" in llm.prompts[2]

    def test_arbitration_failure_falls_back_skipping_prev_assignee(self):
        cat = self._sample_catalog()
        engs = [_eng("u1", "徐浩南"), _eng("u2", "贾爽")]
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9,"reason":"调度"}]}',
            '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
            'invalid json',
        ])
        res = asyncio.run(run_dual_tree(
            _ticket(), engs,
            prev_assignee_id="u1",
            llm=llm, catalog=cat,
        ))
        assert res is not None
        assert res.engineer_id == "u2"  # 避开 prev_assignee u1

    def test_org_only_filters_out_unprofiled_alt_accounts(self):
        cat = Catalog(
            leaves=[],
            departments=[
                OrgNode(id="o1", name="智能规划研究院", domain="调度系统", profile_text="调度", member_ids=["u_alt", "u1"]),
            ],
            names={"u1": "徐浩南", "u_alt": "测试小号"},
            source="resp_trees",
        )
        engs = [_eng("u1", "徐浩南")]
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9,"reason":"调度"}]}',
        ])
        res = asyncio.run(run_dual_tree(_ticket(), engs, llm=llm, catalog=cat))
        assert res is not None
        assert res.engineer_id == "u1"
        assert all(c["engineer_id"] != "u_alt" for c in res.candidates)


class TestDispatchFlowDualTreeSwitch:
    """DispatchFlow 中 primary / shadow 切换与护栏回归。"""

    def test_primary_mode_uses_dual_tree_and_preserves_profile(self):
        flow = DispatchFlow()
        flow._config = _cfg(dual_tree_mode="primary")
        engs = [_eng("u1", "徐浩南"), _eng("u2", "贾爽")]

        dt_res = AssignmentResult(
            engineer_id="u1",
            engineer_name="徐浩南",
            confidence_score=0.88,
            reasoning="双树派单（技能树和组织树双路命中）。",
            decision_type="auto",
            profile={"dual_tree": {"source": "resp_trees", "sides": ["技能", "组织"], "domains": "调度系统"}},
            candidates=[{"rank": 1, "engineer_id": "u1", "name": "徐浩南", "tags": ["双路命中"]}],
        )

        async def _go():
            with patch(
                "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                AsyncMock(return_value=dt_res),
            ), patch.object(flow, "_resolve_contact_assignee", return_value=None), \
               patch.object(flow, "_resolve_creator_id", return_value=None), \
               patch.object(flow, "_resolve_prev_assignee_id", return_value=None):
                return await flow.aassign(_ticket(), engs)

        out = asyncio.run(_go())
        assert out.engineer_id == "u1"
        assert out.profile["dept"] == "智能规划研究院"
        # _finalize_assignment 必须保留 dual_tree 痕迹与候选快照
        assert out.profile["dual_tree"]["source"] == "resp_trees"
        assert out.candidates[0]["tags"] == ["双路命中"]

    def test_primary_mode_falls_back_to_legacy_when_dual_tree_returns_none(self):
        flow = DispatchFlow()
        flow._config = _cfg(dual_tree_mode="primary")
        engs = [_eng("u1", "甲"), _eng("u2", "乙")]
        tighten_ret = TightenResult(
            candidates=engs, before_count=2, after_count=2,
            dept=DeptRoutingResult(mode="no_filter", primary_dept="", confidence=0.0),
            product=ProductRoutingResult(product="", source="test"),
        )
        legacy_res = AssignmentResult(
            engineer_id="u2", engineer_name="乙",
            confidence_score=0.8, reasoning="旧流水线兜底", decision_type="auto",
        )

        async def _go():
            with patch(
                "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                AsyncMock(return_value=None),
            ), patch.object(flow._tightener, "tighten", AsyncMock(return_value=tighten_ret)), \
               patch.object(flow, "_resolve_contact_assignee", return_value=None), \
               patch.object(flow, "_resolve_creator_id", return_value=None), \
               patch.object(flow, "_resolve_prev_assignee_id", return_value=None), \
               patch.object(flow._llm_recall, "arecall", AsyncMock(return_value=({"u2": 0.9}, {"u2": "match"}))), \
               patch.object(flow._history_recall, "arecall", AsyncMock(return_value={})), \
               patch.object(flow._expertise_recall, "arecall", AsyncMock(return_value={})), \
               patch.object(flow._llm_decision, "adecide", AsyncMock(return_value=legacy_res)):
                return await flow.aassign(_ticket(), engs)

        out = asyncio.run(_go())
        assert out.engineer_id == "u2"
        assert out.reasoning == "旧流水线兜底"

    def test_primary_mode_still_honors_severe_vague_step7(self):
        flow = DispatchFlow()
        flow._config = _cfg(dual_tree_mode="primary")
        engs = [_eng("u1", "甲")]
        tighten_ret = TightenResult(
            candidates=engs, before_count=1, after_count=1,
            dept=DeptRoutingResult(mode="no_filter", primary_dept="", confidence=0.0),
            product=ProductRoutingResult(product="", source="test"),
        )
        dt_mock = AsyncMock(return_value=None)

        async def _go():
            with patch(
                "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                dt_mock,
            ), patch.object(flow._tightener, "tighten", AsyncMock(return_value=tighten_ret)), \
               patch.object(flow, "_resolve_contact_assignee", return_value="u1"), \
               patch.object(flow, "_resolve_creator_id", return_value=None), \
               patch.object(flow, "_resolve_prev_assignee_id", return_value=None), \
               patch.object(flow, "_load_project_row", return_value=None), \
               patch.object(flow, "_config_project_manager", return_value=None):
                return await flow.aassign(_ticket(dispatch_hint="severe"), engs)

        out = asyncio.run(_go())
        assert out.decision_type == "fallback"
        assert out.engineer_id == "u1"
        dt_mock.assert_not_awaited()
