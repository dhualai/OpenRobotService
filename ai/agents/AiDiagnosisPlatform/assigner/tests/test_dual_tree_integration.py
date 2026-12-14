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
        assert res.reasoning == "贾爽负责单车路径规划且非原处理人"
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


class TestUspProductKnowledgePrompts:
    """USP 产品概念进入双树各环节的 prompt（领域判定边界、打权、多人裁决）。"""

    def _avoid_catalog(self):
        return Catalog(
            leaves=[
                SkillLeaf(
                    id="s1", product="适配层", iface="适配层", name="避障模式映射",
                    keywords=["避障模式"], anchor="", engineer_ids=["u1", "u2"], domain="调度系统",
                    description="避障模式由适配层按厂家协议翻译", path="适配层 / 避障模式映射",
                ),
            ],
            departments=[
                OrgNode(id="o1", name="智能规划研究院", domain="调度系统", profile_text="调度", member_ids=["u1", "u2"]),
            ],
            names={"u1": "刘青源", "u2": "齐子谦"},
            source="resp_trees",
        )

    def test_domain_judge_prompt_carries_boundaries_not_truncated(self):
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":0.9,"reason":"适配层"}]}'])
        exp = DualTreeExperiment(self._avoid_catalog(), semantic_skill_fallback=False, auto_select_single_dept=True)
        asyncio.run(exp.run({"title": "科钛车避障模式不对", "problem_description": "库区里不避障"}, llm))
        judge_prompt = llm.prompts[0]
        assert "适配层" in judge_prompt
        assert "WMS/DAS" in judge_prompt
        assert "避障宽度或范围" in judge_prompt
        assert "睿芯行" in judge_prompt

    def test_weigh_prompt_includes_usp_product_knowledge(self):
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9,"reason":"适配层"}]}',
            '{"leaves":[{"id":"s1","weight":0.9,"reason":"避障模式"}]}',
        ])
        exp = DualTreeExperiment(self._avoid_catalog(), semantic_skill_fallback=False, auto_select_single_dept=True)
        asyncio.run(exp.run({"title": "避障模式不对", "problem_description": "库区里不避障"}, llm))
        weigh_prompt = llm.prompts[1]
        assert "【USP 产品结构】" in weigh_prompt
        assert "避让是多车交通层面" in weigh_prompt

    def test_arbitration_prompt_adds_vendor_rule_for_usp_domains(self):
        cat = self._avoid_catalog()
        engs = [_eng("u1", "刘青源", duty="自研车适配"), _eng("u2", "齐子谦", duty="科钛适配")]
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9,"reason":"适配层"}]}',
            '{"leaves":[{"id":"s1","weight":0.9,"reason":"避障模式"}]}',
            '{"engineer_id":"u2","confidence":0.8,"reason":"科钛车选科钛适配负责人"}',
        ])
        res = asyncio.run(run_dual_tree(
            _ticket(title="科钛车避障模式不对", problem_description="库区里不避障"),
            engs, llm=llm, catalog=cat,
        ))
        assert res is not None and res.engineer_id == "u2"
        assert "厂家规则" in llm.prompts[2]
        assert "【USP 产品结构】" in llm.prompts[2]


class TestEnrichUspConcepts:
    """融合脚本的 USP 概念补强：厂家短关键词、避障模式映射、感知避障口径，幂等。"""

    def _load_fuser_cls(self):
        import importlib.util
        import sys
        from pathlib import Path

        repo = Path(__file__).resolve().parents[5]
        path = repo / "backend" / "scripts" / "fuse_engineers_to_resp_trees.py"
        spec = importlib.util.spec_from_file_location("fuse_engineers_to_resp_trees_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod.TreeFuser

    def test_enrich_creates_avoidance_leaf_with_brand_owners_and_is_idempotent(self):
        TreeFuser = self._load_fuser_cls()

        from app.models.base import Base
        from app.models.identity import UserDB
        from app.models.organization import Company, Department
        from app.models.resp_tree import RespNode, RespNodeLink, RespTree

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(
            engine,
            tables=[
                UserDB.__table__, Company.__table__, Department.__table__,
                RespTree.__table__, RespNode.__table__, RespNodeLink.__table__,
            ],
        )
        db = sessionmaker(bind=engine)()
        try:
            db.add_all([
                UserDB(id="u1", username="u1", password_hash="x", name="刘青源", status="active", job_level=1),
                UserDB(id="u2", username="u2", password_hash="x", name="齐子谦", status="active", job_level=1),
                UserDB(id="u3", username="u3", password_hash="x", name="陈连鑫", status="active", job_level=1),
            ])
            t_skill = RespTree(kind="skill", name="技能")
            t_org = RespTree(kind="org", name="组织")
            db.add_all([t_skill, t_org])
            db.flush()
            root = RespNode(tree_id=t_skill.id, parent_id=None, name="调度系统", node_kind="umbrella")
            sensor_root = RespNode(tree_id=t_skill.id, parent_id=None, name="车端软件", node_kind="umbrella")
            db.add_all([root, sensor_root])
            db.flush()
            product = RespNode(tree_id=t_skill.id, parent_id=root.id, name="调度产品", node_kind="module")
            db.add(product)
            db.flush()
            # 真实库里 调度统筹 下还有一个同名的旧「适配层」叶子（外设适配器），不能被误当成适配层子平台
            db.add(RespNode(tree_id=t_skill.id, parent_id=product.id, name="适配层", node_kind="leaf"))
            adapter = RespNode(tree_id=t_skill.id, parent_id=product.id, name="适配层", node_kind="module")
            sensing = RespNode(tree_id=t_skill.id, parent_id=sensor_root.id, name="感知", node_kind="module")
            db.add_all([adapter, sensing])
            db.flush()
            sensor_leaf = RespNode(tree_id=t_skill.id, parent_id=sensing.id, name="感知避障", node_kind="leaf", keywords=["避障"])
            db.add(sensor_leaf)
            owners = {"自研车适配": "u1", "科钛适配": "u2", "睿芯行适配": "u3"}
            for leaf_name, uid in owners.items():
                leaf = RespNode(
                    tree_id=t_skill.id, parent_id=adapter.id, name=leaf_name, node_kind="leaf",
                    keywords=[f"车端对接{leaf_name[:-2]}"],
                )
                db.add(leaf)
                db.flush()
                db.add(RespNodeLink(user_id=uid, node_id=leaf.id, link_type="solid", role="specialist"))
            db.add(RespNode(tree_id=t_skill.id, parent_id=adapter.id, name="有光适配", node_kind="leaf"))
            db.commit()

            fuser = TreeFuser(db)
            fuser.enrich_usp_concepts()
            db.commit()

            avoid = db.query(RespNode).filter(RespNode.name == "避障模式映射").one()
            assert avoid.parent_id == adapter.id
            assert "避障模式" in avoid.keywords and "obstacleAvoidanceMode" in avoid.keywords
            linked = {
                l.user_id: l.role for l in db.query(RespNodeLink).filter(RespNodeLink.node_id == avoid.id).all()
            }
            assert linked == {"u1": "specialist", "u2": "specialist", "u3": "specialist"}

            kt = db.query(RespNode).filter(RespNode.name == "科钛适配").one()
            assert "科钛" in kt.keywords and "COTEK" in kt.keywords and "车端对接科钛" in kt.keywords
            assert "科泰" in kt.keywords and "科泰车" in kt.keywords
            youguang = db.query(RespNode).filter(RespNode.name == "有光适配").one()
            assert "有光" in youguang.keywords

            sensor = db.query(RespNode).filter(RespNode.id == sensor_leaf.id).one()
            assert "障碍物误检" in sensor.keywords and "避障" in sensor.keywords

            # 第二次执行：不再新增或更新任何东西
            before = dict(fuser.stats)
            fuser2 = TreeFuser(db)
            fuser2.enrich_usp_concepts()
            assert fuser2.stats == {k: 0 for k in before}
            assert db.query(RespNode).filter(RespNode.name == "避障模式映射").count() == 1
        finally:
            db.close()


class TestHistoryDrivenFalsePositiveFixes:
    """历史工单评测暴露的误报：无画像的部门共用账号被派出、车端/硬件/DAS 边界不清。"""

    def _upstream_catalog(self, vehicle_map=None):
        return Catalog(
            leaves=[],
            departments=[
                OrgNode(id="o1", name="DAS部", domain="上游对接", profile_text="DAS", member_ids=["u_das"]),
            ],
            names={"u_das": "DAS", "u1": "徐浩南"},
            source="resp_trees",
            vehicle_map=vehicle_map or {},
        )

    def _domain_llm(self):
        return _MockLlm(['{"domains":[{"name":"上游对接","weight":0.9,"reason":"接口"}]}'])

    def test_unprofiled_shared_account_not_dispatched_without_vehicle_anchor(self):
        # 部门里只有没入画像池的共用账号，且工单没有车型锚点：返回 None，由调用方降级旧流水线
        cat = self._upstream_catalog()
        res = asyncio.run(run_dual_tree(
            _ticket(title="任务模板接口报错"), [_eng("u1", "徐浩南")], llm=self._domain_llm(), catalog=cat,
        ))
        assert res is None

    def test_unprofiled_org_members_kept_when_vehicle_anchored(self):
        # 车型锚点精确指向某个暂无画像的新事业部：仍保留组织树实线成员
        cat = self._upstream_catalog(vehicle_map={"XQE122": "o1"})
        res = asyncio.run(run_dual_tree(
            _ticket(title="XQE122 异常", robot_type="XQE122"), [_eng("u1", "徐浩南")],
            llm=self._domain_llm(), catalog=cat,
        ))
        assert res is not None
        assert res.engineer_id == "u_das"

    def test_domain_judge_prompt_routes_vehicle_symptoms_to_adapter_first(self):
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":0.9,"reason":"适配层"}]}'])
        cat = Catalog(
            leaves=[],
            departments=[OrgNode(id="o1", name="智能规划研究院", domain="调度系统", profile_text="调度", member_ids=["u1"])],
            names={"u1": "徐浩南"},
            source="resp_trees",
        )
        exp = DualTreeExperiment(cat, semantic_skill_fallback=False, auto_select_single_dept=True)
        asyncio.run(exp.run({"title": "货叉复位异常", "problem_description": "货叉不下降"}, llm))
        judge_prompt = llm.prompts[0]
        assert "先由这里的适配层查下发日志" in judge_prompt
        assert "货叉机械卡滞或异响" in judge_prompt
        assert "USP 自己的接口报错" in judge_prompt

    def test_usp_knowledge_covers_history_gaps(self):
        from ai.agents.AiDiagnosisPlatform.assigner.prompts.shared import USP_PRODUCT_KNOWLEDGE as K
        assert "避让任务是算法生成的让路任务" in K
        assert "先由适配层查下发日志和任务链" in K
        assert "库位载具参数" in K
        assert "不是上游 DAS 系统" in K


# 模块导入时先抓住真实的 _recall_history（conftest 的 autouse 会把 adapter 上的同名函数替换成空实现）
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import (  # noqa: E402
    _apply_history,
    _build_candidate_pool,
    _recall_history as _real_recall_history,
)
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import PersonHit  # noqa: E402


class TestDualTreeHistoryRoute:
    """第三路：历史相似工单。树没覆盖到的人，只要旧的相似单是他结的，也能进候选并被选中。"""

    def _catalog(self):
        return Catalog(
            leaves=[
                SkillLeaf(
                    id="s1", product="调度统筹", iface="路径规划", name="单车路径规划",
                    keywords=["路径规划"], anchor="", engineer_ids=["u1"], domain="调度系统",
                    description="单车算路", path="调度统筹 / 路径规划 / 单车路径规划",
                ),
            ],
            departments=[
                OrgNode(id="o1", name="智能规划研究院", domain="调度系统", profile_text="调度", member_ids=["u1"]),
            ],
            names={"u1": "徐浩南", "u2": "夏泽龙"},
            source="resp_trees",
        )

    def _engs(self):
        return [_eng("u1", "徐浩南"), _eng("u2", "夏泽龙")]

    def _patch_history(self, monkeypatch, scores, hits):
        async def _fake(ticket, config=None):
            return scores, hits

        monkeypatch.setattr(
            "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter._recall_history", _fake
        )

    def test_apply_history_attaches_scores_and_adds_only_profiled_extras(self):
        tree_people = [PersonHit(user_id="u1", name="徐浩南", sides=["技能", "组织"], nodes=["单车路径规划"])]
        eng_map = {e.id: e for e in self._engs()}
        extras = _apply_history(
            tree_people,
            {"u1": 0.7, "u2": 0.8, "ghost": 0.9, "u3": 0.2},   # ghost 不在画像池；u3 分数太低
            eng_map,
            {"u2": "夏泽龙"},
            min_score=0.5,
            top_n=3,
        )
        assert tree_people[0].history_score == 0.7
        assert [(p.user_id, p.name, p.sides) for p in extras] == [("u2", "夏泽龙", [])]
        assert extras[0].history_score == 0.8

    def test_apply_history_respects_top_n(self):
        eng_map = {f"u{i}": _eng(f"u{i}", f"人{i}") for i in range(5)}
        extras = _apply_history(
            [], {f"u{i}": 0.9 - i * 0.05 for i in range(5)}, eng_map, {}, min_score=0.5, top_n=2,
        )
        assert [p.user_id for p in extras] == ["u0", "u1"]

    def test_pool_adds_history_extras_and_orders_by_history_within_tier(self):
        a = PersonHit(user_id="a", name="甲", sides=["技能", "组织"], nodes=[])
        b = PersonHit(user_id="b", name="乙", sides=["技能", "组织"], nodes=[], history_score=0.9)
        extra = PersonHit(user_id="h", name="历史人", sides=[], nodes=[], history_score=0.8)
        eng_map = {x: _eng(x, x) for x in ("a", "b", "h")}
        pool = _build_candidate_pool([a, b], eng_map, history_extras=[extra])
        assert [p.user_id for p in pool] == ["b", "a", "h"]

    def test_clear_tree_hit_beats_history_only_without_arbitration(self, monkeypatch):
        hits = [{"engineer_id": "u2", "title": "路径规划中排查", "score": 0.82}]
        self._patch_history(monkeypatch, {"u2": 0.82}, hits)
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9,"reason":"路径"}]}',
            '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
            '{"engineer_id":"u2","confidence":0.8,"reason":"相似旧单都是夏泽龙处理的"}',
        ])
        res = asyncio.run(run_dual_tree(
            _ticket(title="路径规划中卡住"), self._engs(), llm=llm, catalog=self._catalog(),
        ))
        assert res is not None
        assert res.engineer_id == "u1"
        assert "裁决" not in res.reasoning
        assert "技能判断" in llm.prompts[-1]
        assert res.profile["dual_tree"]["history"]["added"] == ["夏泽龙"]
        assert res.profile["dual_tree"]["history"]["hits"][0]["engineer_id"] == "u2"

    def test_history_alone_can_dispatch_when_trees_find_nobody(self, monkeypatch):
        self._patch_history(monkeypatch, {"u2": 0.8}, [{"engineer_id": "u2", "title": "旧单", "score": 0.8}])
        llm = _MockLlm(['{"domains":[]}'])   # 领域判不出 -> 树这边没有人
        res = asyncio.run(run_dual_tree(
            _ticket(title="很短的标题"), self._engs(), llm=llm, catalog=self._catalog(),
        ))
        assert res is not None and res.engineer_id == "u2"
        assert "历史相似工单" in res.reasoning
        assert "历史相似命中" in res.candidates[0]["tags"]
        assert not res.candidates[0]["sides"]
        assert res.confidence_score == round(min(0.78, 0.45 + 0.4 * 0.8), 2)

    def test_no_history_keeps_original_behavior(self):
        # conftest 默认把历史召回置空：行为必须和接入前一致
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9,"reason":"路径"}]}',
            '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
        ])
        res = asyncio.run(run_dual_tree(_ticket(), self._engs(), llm=llm, catalog=self._catalog()))
        assert res is not None and res.engineer_id == "u1"
        assert len(llm.prompts) == 3
        assert "技能判断" in llm.prompts[-1]
        assert res.profile["dual_tree"]["history"]["added"] == []

    def test_history_disabled_by_config_never_touches_retriever(self):
        cfg = SimpleNamespace(dual_tree_history={"enabled": False})
        with patch(
            "ai.agents.AiDiagnosisPlatform.assigner.recall.history_recall.HistoryRecall.arecall_with_hits",
            AsyncMock(side_effect=AssertionError("不应被调用")),
        ):
            out = asyncio.run(_real_recall_history(_ticket(), cfg))
        assert out == ({}, [])

    def test_history_failure_is_swallowed(self):
        cfg = SimpleNamespace(dual_tree_history={"enabled": True}, history_recall={})
        with patch(
            "ai.agents.AiDiagnosisPlatform.assigner.recall.history_recall.HistoryRecall.arecall_with_hits",
            AsyncMock(side_effect=RuntimeError("qdrant down")),
        ):
            out = asyncio.run(_real_recall_history(_ticket(), cfg))
        assert out == ({}, [])


class TestHistoryRecallWithHits:
    """HistoryRecall.arecall_with_hits：在原 arecall 基础上多返回过阈值的命中明细；arecall 行为不变。"""

    def _recall(self, hits):
        from ai.agents.AiDiagnosisPlatform.assigner.recall.history_recall import HistoryRecall

        r = HistoryRecall(config=SimpleNamespace(history_recall={"sim_threshold": 0.3}))
        retriever = SimpleNamespace(retrieve_dispatch_history=AsyncMock(return_value=hits))
        r._retriever = retriever
        return r

    def test_returns_only_hits_over_threshold_and_same_scores_as_arecall(self):
        hits = [
            {"engineer_id": "u1", "score": 0.8, "title": "A", "ticket_id": "1"},
            {"engineer_id": "u2", "score": 0.2, "title": "B", "ticket_id": "2"},
        ]
        with patch(
            "ai.agents.AiDiagnosisPlatform.assigner.sync.reassign_stats.load_correction_pairs",
            return_value=[],
        ):
            r = self._recall(hits)
            scores, passed = asyncio.run(r.arecall_with_hits(_ticket()))
            only_scores = asyncio.run(self._recall(hits).arecall(_ticket()))
        assert [h["title"] for h in passed] == ["A"]
        assert scores == only_scores
        assert "u1" in scores and "u2" not in scores

    def test_no_hits_returns_empty_pair(self):
        r = self._recall([])
        assert asyncio.run(r.arecall_with_hits(_ticket())) == ({}, [])
