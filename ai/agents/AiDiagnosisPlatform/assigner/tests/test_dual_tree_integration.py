"""双树派单集成测试：覆盖 resp_trees 目录装载、语义提名、多人裁决、DispatchFlow 双树主链。

全本地内存 DB / mock LLM，不依赖外部网络或生产库。
运行：
    pytest ai/agents/AiDiagnosisPlatform/assigner/tests/test_dual_tree_integration.py -v
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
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
        preferred_assignee_enabled=True,
        preferred_assignee_force_keep=True,
        history_recall={},
        vague_strong_signals={"enabled": True},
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
            db.add_all(
                [
                    UserDB(
                        id="u1", username="u1", password_hash="x", name="专人甲", status="active", job_level=1
                    ),
                    UserDB(
                        id="u2", username="u2", password_hash="x", name="领导乙", status="active", job_level=2
                    ),
                    UserDB(
                        id="u3", username="u3", password_hash="x", name="虚线丙", status="active", job_level=1
                    ),
                    UserDB(
                        id="u4", username="u4", password_hash="x", name="前移丁", status="active", job_level=1
                    ),
                ]
            )
            t_skill = RespTree(kind="skill", name="技能·六域")
            t_org = RespTree(kind="org", name="公司组织")
            db.add_all([t_skill, t_org])
            db.flush()

            # 技能树：调度系统 -> 调度统筹(u2 leader) -> 路径规划(u1 specialist + u2 leader + u3 dotted)
            d_disp = RespNode(tree_id=t_skill.id, parent_id=None, name="调度系统", node_kind="umbrella")
            db.add(d_disp)
            db.flush()
            n_coord = RespNode(
                tree_id=t_skill.id,
                parent_id=d_disp.id,
                name="调度统筹",
                node_kind="module",
                description="统筹",
            )
            db.add(n_coord)
            db.flush()
            n_path = RespNode(
                tree_id=t_skill.id,
                parent_id=n_coord.id,
                name="单车路径规划",
                node_kind="leaf",
                keywords=["路径规划", "VDA5050"],
                description="单车算路",
            )
            db.add(n_path)
            db.flush()

            db.add_all(
                [
                    RespNodeLink(user_id="u2", node_id=n_coord.id, link_type="solid", role="leader"),
                    RespNodeLink(user_id="u1", node_id=n_path.id, link_type="solid", role="specialist"),
                    RespNodeLink(user_id="u2", node_id=n_path.id, link_type="solid", role="leader"),
                    RespNodeLink(user_id="u3", node_id=n_path.id, link_type="dotted", role="specialist"),
                ]
            )

            # 组织树：车体硬件 -> 中力(company) -> 前移式事业部(XQE122, u4 solid, u3 dotted)
            o_hw = RespNode(tree_id=t_org.id, parent_id=None, name="车体硬件", node_kind="umbrella")
            db.add(o_hw)
            db.flush()
            o_comp = RespNode(
                tree_id=t_org.id, parent_id=o_hw.id, name="浙江中力", node_kind="org", org_kind="company"
            )
            db.add(o_comp)
            db.flush()
            o_dept = RespNode(
                tree_id=t_org.id,
                parent_id=o_comp.id,
                name="前移式事业部",
                node_kind="org",
                org_kind="department",
                vehicle_models="XQE122、XQE150",
            )
            db.add(o_dept)
            db.flush()
            db.add_all(
                [
                    RespNodeLink(user_id="u4", node_id=o_dept.id, link_type="solid", role="member"),
                    RespNodeLink(user_id="u3", node_id=o_dept.id, link_type="dotted", role="member"),
                ]
            )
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

            # 只有旧领导挂载的统筹分组不参与技能取人。
            assert all(l.name != "调度统筹" for l in cat.leaves)
            assert path_leaf.is_actionable is True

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
                    id="s1",
                    product="调度统筹",
                    iface="路径规划",
                    name="单车路径规划",
                    keywords=["蓝路径"],
                    anchor="",
                    engineer_ids=["u1"],
                    domain="调度系统",
                    description="单车找路",
                    path="调度统筹 / 路径规划 / 单车路径规划",
                ),
            ],
            departments=[
                OrgNode(
                    id="o1",
                    name="智能规划研究院",
                    domain="调度系统",
                    profile_text="调度",
                    member_ids=["u1", "u2"],
                ),
            ],
            names={"u1": "徐浩南", "u2": "王卓"},
            source="resp_trees",
        )
        # 无关键词命中 -> 触发 semantic_nominate_and_weigh；单部门自动选定 -> 不再调 choose_department
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.95,"reason":"调度算路"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"语义匹配单车路径"}]}',
            ]
        )
        exp = DualTreeExperiment(cat, semantic_skill_fallback=True, auto_select_single_dept=True)
        res = asyncio.run(exp.run({"title": "车子一直找不到路线", "problem_description": "现场卡住"}, llm))
        assert res.issues == []
        assert len(llm.prompts) == 2
        assert res.people[0].user_id == "u1"
        assert res.people[0].sides == ["技能", "组织"]

    def test_case_insensitive_keyword_nomination(self):
        leaf = SkillLeaf(
            id="s1",
            product="车端统筹",
            iface="车端统筹",
            name="车载通信",
            keywords=["VDA5050"],
            anchor="",
            engineer_ids=["u1"],
            domain="车端软件",
        )
        assert [x.id for x in nominate([leaf], "vda5050 协议超时")] == ["s1"]

    def test_module_owner_does_not_hijack_skill_recall(self):
        cat = Catalog(
            leaves=[
                SkillLeaf(
                    id="m1",
                    product="调度统筹",
                    iface="适配层",
                    name="适配层",
                    keywords=["适配层"],
                    anchor="",
                    engineer_ids=["u_owner"],
                    domain="调度系统",
                    path="调度统筹 / 适配层",
                    node_kind="module",
                ),
                SkillLeaf(
                    id="e1",
                    product="调度统筹",
                    iface="空叶子",
                    name="空叶子",
                    keywords=["避障模式"],
                    anchor="",
                    engineer_ids=[],
                    domain="调度系统",
                    path="调度统筹 / 空叶子",
                    node_kind="leaf",
                ),
                SkillLeaf(
                    id="l1",
                    product="调度统筹",
                    iface="避障模式映射",
                    name="避障模式映射",
                    keywords=["避障模式"],
                    anchor="",
                    engineer_ids=["u_child"],
                    domain="调度系统",
                    path="调度统筹 / 适配层 / 避障模式映射",
                    node_kind="leaf",
                ),
            ],
            departments=[
                OrgNode(
                    id="o1",
                    name="智能规划研究院",
                    domain="调度系统",
                    profile_text="调度",
                    member_ids=["u_owner", "u_child"],
                ),
            ],
            names={"u_owner": "模块负责人", "u_child": "避障专人"},
            source="resp_trees",
        )
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"调度"}],'
                '"leaves":[{"id":"l1","weight":0.9,"reason":"避障模式"}]}'
            ]
        )
        exp = DualTreeExperiment(
            cat,
            semantic_skill_fallback=True,
            auto_select_single_dept=True,
            merge_judge_weigh=True,
        )
        res = asyncio.run(
            exp.run(
                {"title": "适配层避障模式异常", "problem_description": "避障不生效", "robot_type": ""},
                llm,
            )
        )
        assert "id=m1" not in llm.prompts[0]
        assert "id=e1" not in llm.prompts[0]
        people = {p.user_id: p for p in res.people}
        assert people["u_child"].sides == ["技能", "组织"]
        assert people["u_owner"].sides == ["组织"]


class TestDualTreeAdapterAndArbitration:
    """adapter.run_dual_tree：单人直出、多人 LLM 裁决、重派避开原处理人、异常降级。"""

    def _sample_catalog(self, *, with_leaves=True, members=("u1", "u2", "u_alt")):
        leaves = (
            [
                SkillLeaf(
                    id="s1",
                    product="调度统筹",
                    iface="路径规划",
                    name="单车路径规划",
                    keywords=["路径规划"],
                    anchor="",
                    engineer_ids=["u1", "u2"],
                    domain="调度系统",
                    description="单车算路",
                    path="调度统筹 / 路径规划 / 单车路径规划",
                ),
            ]
            if with_leaves
            else []
        )
        return Catalog(
            leaves=leaves,
            departments=[
                OrgNode(
                    id="o1",
                    name="智能规划研究院",
                    domain="调度系统",
                    profile_text="调度",
                    member_ids=list(members),
                ),
            ],
            names={"u1": "徐浩南", "u2": "贾爽", "u_alt": "测试小号"},
            source="resp_trees",
        )

    @pytest.mark.parametrize("domain,expected", [("调度系统","pm1"), ("摇人吧","pm2")])
    def test_vacancy_uses_business_coordinator_not_channel(self, domain, expected):
        cat = self._sample_catalog()
        cat.names.update(pm1="甲", pm2="乙")
        cat.leaves[0].domain = domain
        cat.leaves[0].engineer_ids = []
        cfg = _cfg(product_coordinators={"调度系统":"甲","摇人吧":"乙"})
        llm = _MockLlm([json.dumps({"domains":[{"name":domain,"weight":1}],
                                     "leaves":[{"id":"s1","weight":1}]})])
        result = asyncio.run(run_dual_tree(
            _ticket(project_name="摇人吧服务号"), [_eng("u1","甲1"), _eng("u2","乙1")],
            llm=llm, catalog=cat, config=cfg))
        assert result.engineer_id == expected
        assert "协助" in result.reasoning and len(llm.prompts) == 1

    def test_specialties_survive_vector_failure_without_prefix_matching(self):
        from dataclasses import replace
        from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.skill_recall import recall_skills
        leaf = self._sample_catalog().leaves[0]
        leaves = [replace(leaf, id=str(i), vehicle_models=[m])
                  for i,m in enumerate(["AB1","AB12","AB12"])]
        with patch("ai.core.embed.get_embed_client", AsyncMock(side_effect=RuntimeError)):
            assert asyncio.run(recall_skills({"robot_type":"AB12"}, leaves)) == ["1","2"]

    def test_coordinator_is_unique_active_and_never_falls_back_to_other_product(self):
        from ai.agents.AiDiagnosisPlatform.assigner.settings import product_coordinator
        cfg = _cfg(product_coordinators={"调度系统":"甲","摇人吧":"乙"})
        assert product_coordinator(cfg,"摇人吧",{"a":"甲"}) == (None,None)
        assert product_coordinator(cfg,"摇人吧",{"a":"乙","b":"乙"}) == (None,None)

    def test_vector_context_reaches_both_decisions(self):
        from dataclasses import replace
        cat = self._sample_catalog()
        cat.leaves.append(replace(cat.leaves[0], id="s2", name="厂商协议",
                                  description="指令回执由适配核对", engineer_ids=["u2"]))
        cfg = _cfg(dual_tree_perf={"skill_vectors":True, "llm_cache":False})
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":1}],"leaves":[{"id":"s1","weight":1}]}',
                        '{"engineer_id":"u2","reason":"请核对回执。"}'])
        client = AsyncMock()
        client.embed.return_value = [1,0]
        client.embed_batch.return_value = [[0,1],[1,0],[0,1],[1,0]]
        with patch("ai.core.embed.get_embed_client", AsyncMock(return_value=client)):
            res = asyncio.run(run_dual_tree(_ticket(), [_eng("u1","甲"),_eng("u2","乙")],
                                            llm=llm, catalog=cat, config=cfg))
        assert res.profile["dual_tree"]["related_skill_ids"] == ["s2"]
        assert len(llm.prompts) == 2 and all("指令回执由适配核对" in p for p in llm.prompts)

    def test_multi_candidate_triggers_llm_arbitration(self):
        cat = self._sample_catalog()
        engs = [
            _eng("u1", "徐浩南", duty="常规路径规划、充电休息"),
            _eng("u2", "贾爽", duty="单车路径规划、智能派单"),
        ]
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"调度"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
                '{"engineer_id":"u2","confidence":0.91,"reason":"贾爽负责单车路径规划且非原处理人"}',
            ]
        )
        res = asyncio.run(
            run_dual_tree(
                _ticket(),
                engs,
                prev_assignee_id="u1",
                llm=llm,
                catalog=cat,
            )
        )
        assert res is not None
        assert res.engineer_id == "u2"
        assert res.engineer_name == "贾爽"
        assert res.confidence_score == 0.91
        assert res.reasoning == "贾爽负责单车路径规划且非原处理人"
        assert res.profile["dual_tree"]["source"] == "resp_trees"
        assert res.candidates[0]["engineer_id"] == "u2"
        # 裁决 prompt 应带上原不满意处理人标签
        assert "原不满意处理人" in llm.prompts[2]
        # 裁决依据双树节点和职责，不引入旧单树数据。
        assert "责任模块=" not in llm.prompts[2]
        assert "命中节点=[" in llm.prompts[2]
        assert len(llm.prompts) == 3
        assert llm.prompts[2].count("当前职责=单车路径规划（目录：路径规划）") == 2
        assert "当前职责=调度统筹" not in llm.prompts[2]
        assert llm.prompts[2].count("：单车算路") == 1
        assert "常规路径规划、充电休息" not in llm.prompts[2]
        assert "直接给接单同事" in llm.prompts[2]
        assert "省去寒暄和身份介绍" in llm.prompts[2]
        assert "直接维护" in llm.prompts[2] and "项目协调" in llm.prompts[2]
        assert "联系对应厂家" in llm.prompts[2] and "自研车" in llm.prompts[2]

    def test_unassigned_skill_explains_handoff_without_inheriting_an_owner(self):
        from dataclasses import replace
        cat = self._sample_catalog()
        cat.leaves.append(replace(cat.leaves[0], id="gap", name="业务规则维护",
                                  keywords=[], description="核实有效期与范围", engineer_ids=[]))
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9}],'
            '"intake":{"product":"调度系统","channel":"服务号"},'
            '"leaves":[{"id":"gap","weight":0.95}]}',
            '{"engineer_id":"u2","reason":"请协助确认承接团队。"}',
        ])
        res = asyncio.run(run_dual_tree(
            _ticket(title="在哪天到期", problem_description="想确认适用条件", project_name="摇人吧服务号"),
            [_eng("u1", "甲"), _eng("u2", "乙")], llm=llm, catalog=cat,
        ))
        assert len(llm.prompts) == 2
        assert "gap 业务规则维护" in llm.prompts[0] and "强提示" not in llm.prompts[0]
        assert "未登记维护人的业务" in llm.prompts[1]
        assert "核实有效期与范围" in llm.prompts[1]
        trace = res.profile["dual_tree"]
        assert trace["unassigned_skills"] == ["业务规则维护"]
        assert trace["channel"] == "服务号" and trace["product"] == "调度系统"
        assert all("技能" not in c["sides"] for c in res.candidates)

    def test_no_second_lookup_for_explicit_empty_business_match(self):
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":1}],"leaves":[]}'])
        exp = DualTreeExperiment(self._sample_catalog(), semantic_skill_fallback=True,
                                 auto_select_single_dept=True, merge_judge_weigh=True)
        result = asyncio.run(exp.run({"title":"请确认范围"}, llm))
        assert len(llm.prompts) == 1 and not result.unassigned_skills
        assert all(p.sides == ["组织"] for p in result.people)

    def test_unstaffed_domain_keeps_context_for_fallback(self):
        cat = self._sample_catalog()
        cat.departments.clear()
        cat.leaves[0].engineer_ids.clear()
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":1}],'
                        '"intake":{"channel":"服务号","product":"调度系统"},'
                        '"leaves":[{"id":"s1","weight":1}]}'])
        route = {}
        res = asyncio.run(run_dual_tree(_ticket(), [], catalog=cat, llm=llm, routing=route))
        assert res is None and len(llm.prompts) == 1
        assert route["channel"] == "服务号" and route["domains"] == "调度系统"
        assert route["unassigned_skills"] == ["单车路径规划"]

    @pytest.mark.parametrize("picked,reason", [
        ("u2", "现场升级到 2.11.3 后，车辆在 80% 电量时仍申请充电。先由项目对接人核实现场配置与升级前的差异。\n如果调度未下发充电任务，再请适配同事协调厂家核对车端记录，现阶段还不能确定是哪一侧的问题。"),
        ("u2", "先核实账号是否已开通。"),
        ("u2", {"invalid": True}),
        ("outside", "这是候选名单之外的理由。"),
    ])
    def test_arbitration_preserves_only_selected_text(self, picked, reason):
        llm = _MockLlm([
            '{"domains":[{"name":"调度系统","weight":0.9}]}',
            '{"leaves":[{"id":"s1","weight":0.9}]}',
            json.dumps({"engineer_id": picked, "reason": reason}, ensure_ascii=False),
        ])
        res = asyncio.run(run_dual_tree(
            _ticket(), [_eng("u1", "徐浩南"), _eng("u2", "贾爽")],
            llm=llm, catalog=self._sample_catalog(),
        ))
        assert len(llm.prompts) == 3
        if picked == "u2" and isinstance(reason, str):
            assert res.engineer_id == picked
            assert res.reasoning == reason
        else:
            assert res.engineer_id in {"u1", "u2"}
            assert res.reasoning == "本次未获得可展示的派单理由。"

    def test_reason_redacts_values_without_replacing_the_explanation(self):
        from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import _public_reason

        public = "请先查看 task-12345678 在 2.11.3 的执行记录，进度为 11%。"
        assert _public_reason(public, [SimpleNamespace(user_id="11")]) == public
        text = ("请 u1 协调厂家核实，地址 https://example.invalid/a，"
                "密码为测试值，电话 13800000000，邮箱 a@example.invalid，"
                "Authorization: Bearer example_only，先核实接口。")
        result = _public_reason(text, [SimpleNamespace(user_id="u1")])
        assert result.startswith("请 [人员标识] 协调厂家核实")
        assert result.endswith("，先核实接口。")
        assert all(v not in result for v in ("example", "测试值", "13800000000", "Bearer"))

    def test_explicit_preferred_leader_wins_over_skill_rank(self):
        cat = self._sample_catalog()
        # 双树取人时同节点优先非 leader；但用户明确选了 leader，必须按用户选择派。
        cat.leaves[0].role_by_user = {"u1": "specialist", "u2": "leader"}
        engs = [
            _eng("u1", "徐浩南", duty="常规路径规划"),
            _eng("u2", "贾爽", job_level=2, duty="调度统筹领导"),
        ]
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"调度"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
            ]
        )
        res = asyncio.run(
            run_dual_tree(
                _ticket(),
                engs,
                preferred_assignee_id="u2",
                prev_assignee_id="u1",
                llm=llm,
                catalog=cat,
            )
        )
        assert res is not None
        assert res.engineer_id == "u2"
        assert res.confidence_score >= 0.9
        assert "你的选择" in res.reasoning
        assert "双树" not in res.reasoning
        assert all("裁决规则" not in prompt for prompt in llm.prompts)

    def test_arbitration_failure_falls_back_skipping_prev_assignee(self):
        cat = self._sample_catalog()
        engs = [_eng("u1", "徐浩南"), _eng("u2", "贾爽")]
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"调度"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
                "invalid json",
            ]
        )
        res = asyncio.run(
            run_dual_tree(
                _ticket(),
                engs,
                prev_assignee_id="u1",
                llm=llm,
                catalog=cat,
            )
        )
        assert res is not None
        assert res.engineer_id == "u2"  # 避开 prev_assignee u1

    def test_org_only_filters_out_unprofiled_alt_accounts(self):
        cat = self._sample_catalog(with_leaves=False, members=["u_alt", "u1"])
        engs = [_eng("u1", "徐浩南")]
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"调度"}]}',
            ]
        )
        res = asyncio.run(run_dual_tree(_ticket(), engs, llm=llm, catalog=cat))
        assert res is not None
        assert res.engineer_id == "u1"
        assert all(c["engineer_id"] != "u_alt" for c in res.candidates)


class TestDispatchFlowDualTreeFlow:
    """DispatchFlow 双树主链与护栏回归。"""

    def test_dual_tree_result_preserves_profile(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "徐浩南"), _eng("u2", "贾爽")]

        dt_res = AssignmentResult(
            engineer_id="u1",
            engineer_name="徐浩南",
            confidence_score=0.88,
            reasoning="问题现象与负责范围匹配。",
            decision_type="auto",
            profile={"dual_tree": {"source": "resp_trees", "sides": ["技能", "组织"], "domains": "调度系统"}},
            candidates=[{"rank": 1, "engineer_id": "u1", "name": "徐浩南", "tags": ["双路命中"]}],
        )

        async def _go():
            with (
                patch(
                    "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                    AsyncMock(return_value=dt_res),
                ),
                patch.object(flow, "_resolve_contact_assignee", return_value=None),
                patch.object(flow, "_resolve_creator_id", return_value=None),
                patch.object(flow, "_resolve_prev_assignee_id", return_value=None),
            ):
                return await flow.aassign(_ticket(), engs)

        out = asyncio.run(_go())
        assert out.engineer_id == "u1"
        assert out.profile["dept"] == "智能规划研究院"
        assert out.profile["dual_tree"]["source"] == "resp_trees"
        assert out.candidates[0]["tags"] == ["双路命中"]

    @staticmethod
    def _run_step7_fallback(engs, ticket, contact_assignee, active_ids):
        flow = DispatchFlow()
        flow._config = _cfg()
        dt_mock = AsyncMock(return_value=None)

        async def _go():
            with (
                patch(
                    "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                    dt_mock,
                ),
                patch.object(flow, "_resolve_contact_assignee", return_value=contact_assignee),
                patch.object(flow, "_resolve_creator_id", return_value=None),
                patch.object(flow, "_resolve_prev_assignee_id", return_value=None),
                patch.object(flow, "_load_project_row", return_value=None),
                patch.object(flow, "_config_project_manager", return_value=None),
                patch.object(flow, "_active_users", return_value=dict.fromkeys(active_ids, "")),
            ):
                return await flow.aassign(ticket, engs)

        return asyncio.run(_go()), dt_mock

    def test_dual_tree_none_falls_back_to_step7(self):
        out, _ = self._run_step7_fallback([_eng("u1", "甲"), _eng("u2", "乙")], _ticket(), "u2", ["u2"])
        assert out.engineer_id == "u2"
        assert out.decision_type == "fallback"

    @pytest.mark.parametrize("code,name,scope,expected", [
        ("000", "USP产品", "USP产品", "cfg"),
        ("Leo_test", "已改名", "内部项目", "cfg"),
        ("p1", "摇人吧服务号提单", "内部项目", "cfg"),
        ("p2", "USP产品线交付", "现场项目", "contact"),
    ])
    def test_project_roles_only_apply_to_delivery(self, code, name, scope, expected):
        flow = DispatchFlow()
        flow._config = _cfg()
        project = SimpleNamespace(code=code, name=name, contact_person_id="contact",
                                  project_manager_id="pm", project_manager="负责人")
        with (
            patch.object(flow, "_load_project_row", return_value=project),
            patch.object(flow, "_config_project_manager", return_value=("cfg", "兜底")),
            patch.object(flow, "_active_users", return_value={"pm":"负责人", "contact":"对接", "cfg":"兜底"}),
            patch.object(flow, "_resolve_creator_id", return_value=None),
            patch.object(flow, "_resolve_prev_assignee_id", return_value=None),
            patch("ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                  new=AsyncMock(return_value=None)) as dt,
        ):
            out = asyncio.run(flow.aassign(_ticket(project_id=code), [_eng("u1", "甲")]))
        assert out.engineer_id == expected
        assert dt.await_args.args[0].project_scope == scope
        assert dt.await_args.args[0].project_manager_id == ("pm" if expected == "contact" else None)

    def test_severe_vague_honors_step7_without_dual_tree(self):
        out, dt_mock = self._run_step7_fallback(
            [_eng("u1", "甲")], _ticket(dispatch_hint="severe"), "u1", ["u1"]
        )
        assert out.decision_type == "fallback"
        assert out.engineer_id == "u1"
        dt_mock.assert_not_awaited()


class TestUspProductKnowledgePrompts:
    """USP 产品概念进入双树各环节的 prompt（领域判定边界、打权、多人裁决）。"""

    def _avoid_catalog(self):
        return Catalog(
            leaves=[
                SkillLeaf(
                    id="s1",
                    product="适配层",
                    iface="适配层",
                    name="避障模式映射",
                    keywords=["避障模式"],
                    anchor="",
                    engineer_ids=["u1", "u2"],
                    domain="调度系统",
                    description="避障模式由适配层按厂家协议翻译",
                    path="适配层 / 避障模式映射",
                ),
            ],
            departments=[
                OrgNode(
                    id="o1",
                    name="智能规划研究院",
                    domain="调度系统",
                    profile_text="调度",
                    member_ids=["u1", "u2"],
                ),
            ],
            names={"u1": "刘青源", "u2": "齐子谦"},
            source="resp_trees",
        )

    def test_domain_judge_prompt_carries_boundaries_not_truncated(self):
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":0.9,"reason":"适配层"}]}'])
        exp = DualTreeExperiment(
            self._avoid_catalog(), semantic_skill_fallback=False, auto_select_single_dept=True
        )
        asyncio.run(exp.run({"title": "科钛车避障模式不对", "problem_description": "库区里不避障"}, llm))
        judge_prompt = llm.prompts[0]
        assert "适配层" in judge_prompt
        assert "WMS/DAS" in judge_prompt
        assert "避障宽度或范围" in judge_prompt
        assert "睿芯行" in judge_prompt

    def test_weigh_prompt_uses_scoped_rules_and_candidate_skills(self):
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"适配层"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"避障模式"}]}',
            ]
        )
        exp = DualTreeExperiment(
            self._avoid_catalog(), semantic_skill_fallback=False, auto_select_single_dept=True
        )
        asyncio.run(exp.run({"title": "避障模式不对", "problem_description": "库区里不避障"}, llm))
        weigh_prompt = llm.prompts[1]
        assert "【USP 产品结构】" not in weigh_prompt
        assert "按能完成的具体工作选技能" in weigh_prompt
        assert "s1" in weigh_prompt and "避障模式" in weigh_prompt

    def test_arbitration_prompt_adds_vendor_rule_for_usp_domains(self):
        cat = self._avoid_catalog()
        engs = [_eng("u1", "刘青源", duty="自研车适配"), _eng("u2", "齐子谦", duty="科钛适配")]
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"适配层"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"避障模式"}]}',
                '{"engineer_id":"u2","confidence":0.8,"reason":"科钛车选科钛适配负责人"}',
            ]
        )
        res = asyncio.run(
            run_dual_tree(
                _ticket(title="科钛车避障模式不对", problem_description="库区里不避障"),
                engs,
                llm=llm,
                catalog=cat,
            )
        )
        assert res is not None and res.engineer_id == "u2"
        assert "厂家规则" in llm.prompts[2]
        assert "【USP 产品结构】" in llm.prompts[2]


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
        res = asyncio.run(
            run_dual_tree(
                _ticket(title="任务模板接口报错"),
                [_eng("u1", "徐浩南")],
                llm=self._domain_llm(),
                catalog=cat,
            )
        )
        assert res is None

    def test_unprofiled_org_members_kept_when_vehicle_anchored(self):
        # 车型锚点精确指向某个暂无画像的新事业部：仍保留组织树实线成员
        cat = self._upstream_catalog(vehicle_map={"XQE122": "o1"})
        res = asyncio.run(
            run_dual_tree(
                _ticket(title="XQE122 异常", robot_type="XQE122"),
                [_eng("u1", "徐浩南")],
                llm=self._domain_llm(),
                catalog=cat,
            )
        )
        assert res is not None
        assert res.engineer_id == "u_das"

    def test_domain_judge_prompt_routes_vehicle_symptoms_to_adapter_first(self):
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":0.9,"reason":"适配层"}]}'])
        cat = Catalog(
            leaves=[],
            departments=[
                OrgNode(
                    id="o1", name="智能规划研究院", domain="调度系统", profile_text="调度", member_ids=["u1"]
                )
            ],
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
)
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import _recall_history as _real_recall_history
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import PersonHit  # noqa: E402


class TestDualTreeHistoryRoute:
    """第三路：历史相似工单。树没覆盖到的人，只要旧的相似单是他结的，也能进候选并被选中。"""

    def _catalog(self, members=("u1",)):
        return Catalog(
            leaves=[
                SkillLeaf(
                    id="s1",
                    product="调度统筹",
                    iface="路径规划",
                    name="单车路径规划",
                    keywords=["路径规划"],
                    anchor="",
                    engineer_ids=["u1"],
                    domain="调度系统",
                    description="单车算路",
                    path="调度统筹 / 路径规划 / 单车路径规划",
                ),
            ],
            departments=[
                OrgNode(
                    id="o1",
                    name="智能规划研究院",
                    domain="调度系统",
                    profile_text="调度",
                    member_ids=list(members),
                ),
            ],
            names={"u1": "徐浩南", "u2": "夏泽龙"},
            source="resp_trees",
        )

    def _engs(self):
        return [_eng("u1", "徐浩南"), _eng("u2", "夏泽龙")]

    def _patch_history(self, monkeypatch, scores, hits):
        async def _fake(ticket, config=None):
            return scores, hits

        monkeypatch.setattr("ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter._recall_history", _fake)

    def test_apply_history_attaches_scores_and_adds_only_profiled_extras(self):
        tree_people = [PersonHit(user_id="u1", name="徐浩南", sides=["技能", "组织"], nodes=["单车路径规划"])]
        eng_map = {e.id: e for e in self._engs()}
        extras = _apply_history(
            tree_people,
            {"u1": 0.7, "u2": 0.8, "ghost": 0.9, "u3": 0.2},  # ghost 不在画像池；u3 分数太低
            eng_map,
            {"u2": "夏泽龙"},
            min_score=0.5,
            top_n=3,
        )
        assert tree_people[0].history_score == 0.7
        assert [(p.user_id, p.name, p.sides) for p in extras] == [("u2", "夏泽龙", [])]
        assert extras[0].history_score == 0.8

    def test_shared_department_and_history_do_not_give_cross_product_duties(self, monkeypatch):
        from dataclasses import replace
        cat = self._catalog(members=["u1", "u2"])
        cat.leaves.append(replace(cat.leaves[0], id="s2", domain="摇人吧",
                                  name="工单详情", engineer_ids=["u1", "u2"]))
        cat.departments.append(replace(cat.departments[0], id="o2", domain="摇人吧"))
        self._patch_history(monkeypatch, {"u2": .99}, [{"engineer_id":"u2", "title":"旧单", "score":.99}])
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":0.9}]}',
                        '{"leaves":[{"id":"s1","weight":0.9}]}'])
        res = asyncio.run(run_dual_tree(_ticket(), self._engs(), llm=llm, catalog=cat))
        assert [c["engineer_id"] for c in res.candidates] == ["u1"]
        assert len(llm.prompts) == 2

    def test_scope_preserves_mixed_roles_and_vehicle_department(self):
        from dataclasses import replace
        from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import _product_scope, _skill_context
        cat = self._catalog(members=["u1", "u2", "unmapped"])
        cat.leaves.append(replace(cat.leaves[0], id="s2", domain="摇人吧",
                                  name="工单详情", engineer_ids=["u1", "u2"]))
        cat.departments.extend([
            replace(cat.departments[0], id="o2", domain="摇人吧"),
            OrgNode("car", "车辆部", "车端软件", "", ["car-only", "u2"]),
        ])
        result = SimpleNamespace(domains=[{"name":"调度系统"}], events=[])
        assert _product_scope(cat, result)[0] == {"u2", "unmapped", "car-only"}
        person = PersonHit("u1", "甲", ["技能"], [])
        assert _skill_context(cat, result, [person])[0]["u1"] == "单车路径规划"
        result.domains.append({"name":"车端软件"})
        excluded, org = _product_scope(cat, result, "car")
        assert "u2" not in excluded and "car-only" in org
        result.domains.append({"name":"摇人吧"})
        duties = _skill_context(cat, result, [person])[0]["u1"]
        assert "摇人吧/工单详情" in duties and "调度系统/单车路径规划" in duties

    @pytest.mark.parametrize("project,expected", [("delivery", "u2"), ("Leo_test", "u1")])
    def test_project_coordination_does_not_grant_product_ownership(self, project, expected):
        from dataclasses import replace
        cat = self._catalog(members=["u1", "u2"])
        cat.leaves.append(replace(cat.leaves[0], id="s2", domain="摇人吧",
                                  name="工单详情", engineer_ids=["u2"]))
        llm = _MockLlm(['{"domains":[{"name":"调度系统","weight":0.9}],"intake":{"intent":"项目咨询"}}',
                        '{"leaves":[{"id":"s1","weight":0.9}]}'])
        res = asyncio.run(run_dual_tree(
            _ticket(project_verified=True, project_id=project), self._engs(),
            llm=llm, catalog=cat, contact_assignee_id="u2",
        ))
        assert res.engineer_id == expected
        assert len(llm.prompts) == 2
        assert all("工单详情" not in c["nodes"] for c in res.candidates)

    def test_apply_history_respects_top_n(self):
        eng_map = {f"u{i}": _eng(f"u{i}", f"人{i}") for i in range(5)}
        extras = _apply_history(
            [],
            {f"u{i}": 0.9 - i * 0.05 for i in range(5)},
            eng_map,
            {},
            min_score=0.5,
            top_n=2,
        )
        assert [p.user_id for p in extras] == ["u0", "u1"]

    def test_pool_adds_history_extras_and_orders_by_history_within_tier(self):
        a = PersonHit(user_id="a", name="甲", sides=["技能", "组织"], nodes=[])
        b = PersonHit(user_id="b", name="乙", sides=["技能", "组织"], nodes=[], history_score=0.9)
        extra = PersonHit(user_id="h", name="历史人", sides=[], nodes=[], history_score=0.8)
        eng_map = {x: _eng(x, x) for x in ("a", "b", "h")}
        pool = _build_candidate_pool([a, b], eng_map, history_extras=[extra])
        assert [p.user_id for p in pool] == ["b", "a", "h"]

    def test_pool_keeps_org_only_candidates_when_both_side_exists(self):
        both = PersonHit(user_id="b", name="双路", sides=["技能", "组织"], nodes=[])
        org = PersonHit(user_id="o", name="仅组织", sides=["组织"], nodes=[])
        eng_map = {x: _eng(x, x) for x in ("b", "o")}
        pool = _build_candidate_pool([both, org], eng_map)
        assert [p.user_id for p in pool] == ["b", "o"]

    def test_candidate_pool_is_capped_and_keeps_preferred(self):
        from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import MAX_CANDIDATE_POOL

        people = [
            PersonHit(user_id=f"b{i}", name=f"双路{i}", sides=["技能", "组织"], nodes=[]) for i in range(12)
        ]
        people += [PersonHit(user_id=f"s{i}", name=f"仅技能{i}", sides=["技能"], nodes=[]) for i in range(4)]
        people += [PersonHit(user_id=f"o{i}", name=f"仅组织{i}", sides=["组织"], nodes=[]) for i in range(25)]
        eng_map = {p.user_id: _eng(p.user_id, p.name) for p in people}
        pool = _build_candidate_pool(people, eng_map, preferred_assignee_id="o24")
        assert len(pool) == MAX_CANDIDATE_POOL == 20
        assert pool[-1].user_id == "o24"
        assert len({p.user_id for p in pool}) == len(pool)

    def test_tree_and_history_candidates_go_to_arbitration(self, monkeypatch):
        hits = [{"engineer_id": "u2", "title": "路径规划中排查", "score": 0.82}]
        self._patch_history(monkeypatch, {"u2": 0.82}, hits)
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"路径"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
                '{"engineer_id":"u2","confidence":0.8,"reason":"相似旧单都是夏泽龙处理的"}',
            ]
        )
        res = asyncio.run(
            run_dual_tree(
                _ticket(title="路径规划中卡住"),
                self._engs(),
                llm=llm,
                catalog=self._catalog(),
            )
        )
        assert res is not None
        assert res.engineer_id == "u2"
        assert res.reasoning
        assert "裁决" in llm.prompts[-1]
        assert "不要执行" in llm.prompts[-1]
        assert res.profile["dual_tree"]["history"]["added"] == ["夏泽龙"]
        assert res.profile["dual_tree"]["history"]["hits"][0]["engineer_id"] == "u2"

    def test_org_only_candidate_can_win_over_dual_tree_hit_via_arbitration(self):
        cat = self._catalog(members=["u1", "u2"])
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"路径"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
                '{"engineer_id":"u2","confidence":0.86,"reason":"职责描述更匹配路径规划"}',
            ]
        )
        res = asyncio.run(run_dual_tree(_ticket(), self._engs(), llm=llm, catalog=cat))
        assert res is not None
        assert res.engineer_id == "u2"
        assert len(llm.prompts) == 3
        assert "职责描述" in llm.prompts[-1] or "责任模块" in llm.prompts[-1]

    def test_history_alone_can_dispatch_when_trees_find_nobody(self, monkeypatch):
        self._patch_history(monkeypatch, {"u2": 0.8}, [{"engineer_id": "u2", "title": "旧单", "score": 0.8}])
        llm = _MockLlm(['{"domains":[]}'])  # 领域判不出 -> 树这边没有人
        res = asyncio.run(
            run_dual_tree(
                _ticket(title="很短的标题"),
                self._engs(),
                llm=llm,
                catalog=self._catalog(),
            )
        )
        assert res is not None and res.engineer_id == "u2"
        assert res.reasoning
        assert "历史相似命中" in res.candidates[0]["tags"]
        assert not res.candidates[0]["sides"]
        assert res.confidence_score == round(min(0.78, 0.45 + 0.4 * 0.8), 2)

    def test_no_history_keeps_original_behavior(self):
        # conftest 默认把历史召回置空：行为必须和接入前一致
        llm = _MockLlm(
            [
                '{"domains":[{"name":"调度系统","weight":0.9,"reason":"路径"}]}',
                '{"leaves":[{"id":"s1","weight":0.9,"reason":"路径规划"}]}',
            ]
        )
        res = asyncio.run(run_dual_tree(_ticket(), self._engs(), llm=llm, catalog=self._catalog()))
        assert res is not None and res.engineer_id == "u1"
        assert len(llm.prompts) == 2
        assert all("技能判断" not in prompt for prompt in llm.prompts)
        assert res.profile["dual_tree"]["history"]["added"] == []

    @pytest.mark.parametrize(
        "enabled,side_effect",
        [
            (False, AssertionError("不应被调用")),
            (True, RuntimeError("qdrant down")),
        ],
        ids=["disabled_by_config", "failure_swallowed"],
    )
    def test_history_disabled_or_failing_returns_empty(self, enabled, side_effect):
        cfg = SimpleNamespace(dual_tree_history={"enabled": enabled}, history_recall={})
        with patch(
            "ai.agents.AiDiagnosisPlatform.assigner.recall.history_recall.HistoryRecall.arecall_with_hits",
            AsyncMock(side_effect=side_effect),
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
        # 无命中 → 空对
        assert asyncio.run(self._recall([]).arecall_with_hits(_ticket())) == ({}, [])
