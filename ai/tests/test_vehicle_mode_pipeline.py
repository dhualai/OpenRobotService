# -*- coding: utf-8 -*-
"""pipeline 车辆定制模式单测（XQE 试点，阶段 2）。

核心断言：常规会话（无 vehicle_mode 键）路径零变化——
- _vehicle_mode_block 返回空串
- _vehicle_mode_domains 返回 (None, None)
- _three_way_retrieve 默认走 team/company/industry 三域（域参数逐字节一致）
定制会话：
- 【车辆】块注入 session_state / 收集 / 快路径
- 检索域换成车型域优先配额（ORS-1082：MatchAny 多目录 + 平台手册域追加）
"""
import pytest
from unittest.mock import AsyncMock

from ai.agents.AiDiagnosisPlatform.pipeline import (
    AiDiagnosisPlatform,
    _session_state_block,
    _vehicle_mode_block,
)
from ai.core.memory import SessionMemory


def _memory(vm=None, draft=None):
    m = SessionMemory(session_id="s-vm")
    if vm is not None:
        m.metadata["vehicle_mode"] = vm
    if draft is not None:
        m.metadata["ticket_draft"] = draft
    return m


_VM = {
    "model": "XQE", "domain": "xqe", "vehicle_code": "XQE-122",
    "project_name": "试点项目", "customer_name": "试点客户",
}


# ================================================================
# _vehicle_mode_block
# ================================================================

def test_vehicle_block_empty_for_normal_session():
    # 常规会话（无 vehicle_mode）→ 空串零注入
    assert _vehicle_mode_block(_memory()) == ""
    assert _vehicle_mode_block(_memory({})) == ""


def test_vehicle_block_renders_fields():
    out = _vehicle_mode_block(_memory(_VM))
    assert "【车辆】" in out
    assert "车型 XQE" in out
    assert "车号 XQE-122" in out
    assert "试点项目" in out
    assert "不要向用户追问" in out
    # 0930 选项引导规则
    assert "vehicle_choices" in out
    assert "不得编造" in out
    # 超上限时只给最常见的 3 个（与 _validate_vehicle_choices 的截断配套：
    # 截断取前 3，所以 prompt 必须要求模型自己排好序）
    assert "常见程度最高的 3 个" in out


def test_vehicle_block_last_choices():
    # 上轮已出选项未答：注入不重复出题 + 原文还原规则
    vm = dict(_VM, last_choices=["行驶途中停下", "在取货位停住"])
    out = _vehicle_mode_block(_memory(vm))
    assert "上一轮你已给出选项" in out
    assert "不要重复给出选项" in out
    assert "行驶途中停下" in out
    # 无 last_choices 不注入该段
    assert "上一轮你已给出选项" not in _vehicle_mode_block(_memory(_VM))


# ---- 选项已作答（0930 修 B：下一层分叉被「不要重复给出选项」压住）----
# last_choices 是**上一轮结束时**写的，本轮构建 prompt 时它还在；文案却断言
# 「用户尚未回答」。用户点了选项原文后该前提已不成立，而「不要重复给出选项」
# 会连**下一层**的新分叉一起压住（实机：点「报识别超时」沿树下钻的方向被摊
# 成正文段落、不出气泡）。判定依据＝本轮 query 是否为选项原文。

def test_vehicle_block_answered_choice_drops_stale_rule():
    vm = dict(_VM, last_choices=["报识别超时", "反复调整后任务失败"])
    out = _vehicle_mode_block(_memory(vm), "报识别超时")
    assert "用户已选择「报识别超时」" in out
    assert "且用户尚未回答" not in out
    assert "不要重复给出选项" not in out
    # 必须放行下一层选项：多层的分叉（1.1 行驶途中停下 → 界面提示 → A~F）才走得下去
    assert "出下一层选项" in out


def test_vehicle_block_answered_choice_tolerates_whitespace():
    vm = dict(_VM, last_choices=["报识别超时"])
    assert "用户已选择「报识别超时」" in _vehicle_mode_block(_memory(vm), "  报识别超时 ")


def test_vehicle_block_unanswered_keeps_stale_rule():
    """用户这轮没答选项（问的是别的）→ 保持旧规则，防重复出题。"""
    vm = dict(_VM, last_choices=["报识别超时", "反复调整后任务失败"])
    out = _vehicle_mode_block(_memory(vm), "这台车现在在几号库位")
    assert "尚未回答" in out
    assert "不要重复给出选项" in out
    assert "用户已选择" not in out


def test_vehicle_block_no_query_backward_compatible():
    """不传 query（旧调用形态）按尚未回答处理，行为零变化。"""
    vm = dict(_VM, last_choices=["报识别超时"])
    assert "尚未回答" in _vehicle_mode_block(_memory(vm))


def test_session_state_passes_query_to_vehicle_block(make_state):
    """集成：_session_state_block 是本轮 query 的透传口（主循环 prompt 的注入口）。"""
    state = make_state(original_query="报识别超时")
    mem = _memory(dict(_VM, last_choices=["报识别超时", "反复调整后任务失败"]))
    out = _session_state_block(state, mem)
    assert "用户已选择「报识别超时」" in out
    assert "且用户尚未回答" not in out


def test_collect_prompt_passes_query_to_vehicle_block():
    """收集/快路径 prompt（另一注入点）同样透传——三套 prompt 必须一致，
    否则收集轮里用户点了选项又会被当成新分叉压住。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import AgentState as _AS

    p = AiDiagnosisPlatform()
    mem = _memory(dict(_VM, last_choices=["报识别超时", "反复调整后任务失败"]))
    state = _AS(session_id="s-vm", phase="idle",
                original_query="报识别超时", problem_summary="报识别超时")
    out = p._build_diagnosis_prompt(state, mem, "")
    assert "用户已选择「报识别超时」" in out
    assert "且用户尚未回答" not in out


def test_vehicle_block_minimal_fields():
    out = _vehicle_mode_block(_memory({"model": "XQE", "domain": "xqe"}))
    assert "车型 XQE" in out
    assert "车号" not in out
    assert "项目" not in out


# ================================================================
# _vehicle_mode_domains（检索域配额）
# ================================================================

async def test_domains_none_for_normal_session():
    p = AiDiagnosisPlatform()
    p._memory_manager = MagicMockMem(_memory())
    assert await p._vehicle_mode_domains("s-vm") == (None, None)


async def test_domains_vehicle_filtered_company():
    p = AiDiagnosisPlatform()
    p._memory_manager = MagicMockMem(_memory(_VM))
    domains, files = await p._vehicle_mode_domains("s-vm")
    # 0930 定稿：company 域 + sub_domain 过滤（车型知识挂 company/{车型}/，
    # 不建独立域）——两重隔离：不捞通用域老知识，也不捞 company 其他产品线内容
    # ORS-1082：过滤值改 MatchAny（模糊匹配后的多目录并集）+ 追加平台手册域
    assert domains[0][0] == "company" and domains[0][1] == 8
    qfilter = domains[0][2]
    assert qfilter is not None
    cond = qfilter.must[0]
    assert cond.key == "sub_domain"
    assert list(cond.match.any) == ["vehicle_models/XQE"]
    # 平台操作手册域（ORS-1082）：车型会话问「USP 操作手册」时手册必须能捞到
    assert domains[1][0] == "team" and domains[1][1] == 6
    team_any = list(domains[1][2].must[0].match.any)
    assert "USP/manual" in team_any
    assert "USP/ui_pages" in team_any
    # 诊断卡（usp_cards）：目录名是 USP/diagnosis_cards/ 但入库 sub_domain 是
    # usp_cards——「机器人问题诊断页」类答案出自它，漏了就说「没有整本手册」
    assert "usp_cards" in team_any
    # 平台错误码（排障最常引用）+ FAQ + 模块文档 + 术语表
    assert "USP/error_codes" in team_any
    assert "USP/faq" in team_any
    assert "USP/overview" in team_any
    assert "USP/terminology" in team_any
    # 有意排除：算法实现 / 翻译对照 / 另一产品线（挤占名额且与手册无关）
    assert "USP/algorithm" not in team_any
    assert "USP/translation" not in team_any
    assert "ORS" not in team_any
    # 老 metadata 没有车型族文件白名单
    assert files is None


async def test_domains_vehicle_model_case_normalized():
    """档案表里的车型是小写录入串 → 过滤值仍须是大写 XQE。

    kb 侧 sub_domain 按磁盘目录名原样入库（kb_markdown 相对路径推断），目录名
    是大写；这里不归一就拼出 xqe，qdrant 命中 0（0930 实锤：company
    域 0+0，开场类目除故障码外全部零召回，模型只能拿历史工单凑答案）。
    """
    p = AiDiagnosisPlatform()
    p._memory_manager = MagicMockMem(_memory({"model": "xqe", "domain": "company"}))
    domains, _ = await p._vehicle_mode_domains("s-vm")
    assert list(domains[0][2].must[0].match.any) == ["vehicle_models/XQE"]


async def test_domains_multi_dirs_from_fuzzy_match(monkeypatch, tmp_path):
    """ORS-1082：model_dirs（模糊匹配解析出的目录，可多个）→ MatchAny 并集。

    pipeline 会调 normalize_model_dirs 把升级前会话里的裸目录名（XQE）补成
    vehicle_models/ 前缀，但只对「kb/company/vehicle_models/ 下确实存在」的
    裸名生效；CI 没有本机 kb 数据目录，这里用 tmp kb 提供该目录，
    断言不依赖本机磁盘状态。"""
    (tmp_path / "company" / "vehicle_models" / "XQE").mkdir(parents=True)
    monkeypatch.setattr("ai.api.vehicle_mode._default_kb_root", lambda: tmp_path)
    p = AiDiagnosisPlatform()
    p._memory_manager = MagicMockMem(
        _memory(dict(_VM, model="XQE122", model_dirs=["XQE"], model_files={})))
    domains, files = await p._vehicle_mode_domains("s-vm")
    assert list(domains[0][2].must[0].match.any) == ["vehicle_models/XQE"]
    assert files is None


async def test_domains_flat_dir_carries_family_file_whitelist():
    """XQC 落在平铺目录 product_catalog → 域过滤 + 文件名白名单随行返回。"""
    p = AiDiagnosisPlatform()
    p._memory_manager = MagicMockMem(_memory(dict(
        _VM, model="XQC", model_dirs=["product_catalog"],
        model_files={"product_catalog": ["XQC161.md", "XQC163.md"]})))
    domains, files = await p._vehicle_mode_domains("s-vm")
    assert list(domains[0][2].must[0].match.any) == ["product_catalog"]
    assert files == {"product_catalog": ["XQC161.md", "XQC163.md"]}


async def test_domains_none_on_memory_error():
    p = AiDiagnosisPlatform()

    class Boom:
        async def get_memory(self, sid):
            raise RuntimeError("redis down")

    p._memory_manager = Boom()
    # 读取失败按常规处理（不阻塞检索主链路）
    assert await p._vehicle_mode_domains("s-vm") == (None, None)


# ================================================================
# 车型族文件白名单 + 手册入口（ORS-1082）
# ================================================================

def test_file_in_allow_only_filters_listed_dir():
    """白名单只约束平铺目录：白名单目录外的文件被丢弃，其它目录一律放行。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import _file_in_allow

    allow = {"product_catalog": ["XQC161.md"]}

    class _R:
        def __init__(self, sd, sf):
            self.sub_domain = sd
            self.source_file = sf

    assert _file_in_allow(_R("product_catalog", "product_catalog/XQC161.md"), allow) is True
    assert _file_in_allow(_R("product_catalog", "product_catalog/XFL201.md"), allow) is False
    # 非白名单目录不受约束（XQE 车系手册照常进 prompt）
    assert _file_in_allow(_R("XQE", "XQE/36_异常处理标准流程SOP.md"), allow) is True


def test_manual_entry_url_and_guide_excluded():
    """手册入口：URL 拼静态路由；引导设施（分叉树/故障码表）不外显。"""
    p = AiDiagnosisPlatform()

    class _R:
        def __init__(self, dom, sf):
            self.domain = dom
            self.source_file = sf
            self.title = ""

    e = p._manual_entry(_R("company", "XQE/36_异常处理标准流程SOP.md"))
    assert e["title"] == "36_异常处理标准流程SOP"
    assert e["url"].endswith("/kb/company/XQE/36_异常处理标准流程SOP.md")
    # team 域的 USP 手册也要能出（车型会话问平台手册）
    e2 = p._manual_entry(_R("team", "USP/manual/manual.md"))
    assert e2["title"] == "manual"
    assert e2["url"].endswith("/kb/team/USP/manual/manual.md")
    # 引导设施不外显（入口在对话里）
    assert p._manual_entry(_R("company", "XQE/00_故障分叉树.md")) is None
    assert p._manual_entry(_R("company", "XQE/01_故障码表.md")) is None
    # 非 md 文件不是手册
    assert p._manual_entry(_R("company", "XQE/media/x.png")) is None


class MagicMockMem:
    """最小 MemoryManager 桩：只实现 get_memory。"""

    def __init__(self, mem):
        self._mem = mem
        self.max_turns = 20

    async def get_memory(self, session_id):
        return self._mem

    async def save_memory(self, mem):
        pass


# ================================================================
# _three_way_retrieve 域参数化
# ================================================================

def _platform_with_retriever(capture):
    """capture: list，记录 retrieve_domain_dual 的 (query, domain, filter) 调用。"""
    p = AiDiagnosisPlatform()
    retr = type("R", (), {})()

    async def retrieve_domain_dual(query, domain, top_k=8, query_filter=None):
        capture.append((query, domain, query_filter))
        return [], []

    retr.retrieve_domain_dual = retrieve_domain_dual
    p._retriever = retr
    return p


async def test_three_way_default_domains_unchanged():
    """常规调用（domains=None）→ 仍是 team/company/industry 三域，行为不变。"""
    capture = []
    p = _platform_with_retriever(capture)
    await p._three_way_retrieve("测试查询")
    pairs = [(d, f) for _, d, f in capture]
    assert [d for d, _ in pairs] == ["team", "company", "industry"]
    # team / industry 不过滤；company 默认排除车型专有内容（1159 检索隔离）
    assert pairs[0][1] is None and pairs[2][1] is None
    assert pairs[1][1] is not None and pairs[1][1].must_not


async def test_three_way_custom_domains():
    """定制模式传入域配额 → 按传入的域检索（二元不带 filter / 三元带 filter）。"""
    capture = []
    p = _platform_with_retriever(capture)
    _f = object()
    await p._three_way_retrieve(
        "货叉不动", domains=[("company", 8, _f), ("team", 2)])
    assert [(d, f) for _, d, f in capture] == [("company", _f), ("team", None)]


async def test_three_way_custom_domain_exception_tolerated():
    """车型域检索异常 → 降级空列表，不炸主链路。"""
    p = AiDiagnosisPlatform()
    retr = type("R", (), {})()

    async def dual(query, domain, top_k=8, query_filter=None):
        if domain == "company":
            raise TimeoutError("company timeout")
        return [], []

    retr.retrieve_domain_dual = dual
    p._retriever = retr
    results = await p._three_way_retrieve("q", domains=[("company", 8), ("team", 2)])
    assert results == []


# ================================================================
# _session_state_block 集成
# ================================================================

def test_session_state_includes_vehicle(make_state):
    state = make_state()
    out = _session_state_block(state, _memory(_VM))
    assert "【车辆】" in out
    assert "XQE-122" in out


def test_session_state_normal_no_vehicle(make_state):
    state = make_state()
    out = _session_state_block(state, _memory())
    assert "【车辆】" not in out


# ================================================================
# vehicle_choices 校验 + last_choices 记账（0930 选项引导）
# ================================================================

def test_validate_vehicle_choices_ok():
    p = AiDiagnosisPlatform()
    vc = p._validate_vehicle_choices(
        {"vehicle_choices": ["行驶途中停下", "在取货位停住"]})
    assert vc == ["行驶途中停下", "在取货位停住"]
    # 前后空白清洗
    assert p._validate_vehicle_choices({"vehicle_choices": [" a ", "b"]}) == ["a", "b"]


def test_validate_vehicle_choices_truncates():
    """超上限截前 3 而不是整批丢弃：分叉树节点最多 7 个分支，全丢 = 用户零可选
    （正文里明令不许列选项，连清单都没有），截断只少分支且输入框「其他」兜底。"""
    p = AiDiagnosisPlatform()
    got = p._validate_vehicle_choices(
        {"vehicle_choices": ["识别超时", "反复调整后失败", "货物滑动倒塌", "空库位报有物料"]})
    assert got == ["识别超时", "反复调整后失败", "货物滑动倒塌"]
    assert len(p._validate_vehicle_choices(
        {"vehicle_choices": [f"分支{i}" for i in range(7)]})) == 3
    # 清洗 + 去重后仍够 2 条 → 照样可展示（截断取模型给的顺序）
    assert p._validate_vehicle_choices(
        {"vehicle_choices": ["a", "a", "b", "c", "d"]}) == ["a", "b", "c"]


def test_validate_vehicle_choices_rejects():
    """只有机械挽救后不足 2 条才整批丢弃——一条选项不成题，无从展示。"""
    p = AiDiagnosisPlatform()
    bad = [
        None, [],                       # 非法/空
        ["只有一项"],                    # <2
        ["同", "同"],                    # 去重后只剩 1 条
        ["a", 123],                     # 非字符串被清洗掉 → 1 条
        ["a", "   "],                   # 空串被清洗掉 → 1 条
        ["x" * 31, "y"],                # 超 30 字被清洗掉 → 1 条
    ]
    for vc in bad:
        assert p._validate_vehicle_choices({"vehicle_choices": vc}) is None, vc


async def test_finalize_last_choices_accounting(monkeypatch):
    """定制会话：出题轮覆盖记录 last_choices；未出题轮清除（防陈旧选项）。"""
    p = AiDiagnosisPlatform()
    p._memory_manager = MagicMockMem(_memory(_VM))
    monkeypatch.setattr(p, "_cleanup_kb_image_urls", lambda m: m)
    monkeypatch.setattr(p, "_strip_unknown_kb_images", lambda m, sid: m)
    from ai.agents.AiDiagnosisPlatform.pipeline import AgentState
    state = AgentState(session_id="s-vm", phase="diagnosing", problem_summary="t")
    state.diagnosis_rounds = 0
    await p._finalize_diagnosis("s-vm", state, "", "ask", "好的",
                                vehicle_choices=["行驶途中停下", "在取货位停住"])
    mem = await p._memory_manager.get_memory("s-vm")
    assert mem.metadata["vehicle_mode"]["last_choices"] == ["行驶途中停下", "在取货位停住"]
    await p._finalize_diagnosis("s-vm", state, "", "ask", "好的", vehicle_choices=None)
    assert "last_choices" not in mem.metadata["vehicle_mode"]


async def test_finalize_normal_session_never_writes_vm(monkeypatch):
    """铁律：常规会话（无 vehicle_mode）即使 LLM 幻觉出选项也不写任何车辆键。"""
    p = AiDiagnosisPlatform()
    mem0 = _memory()
    p._memory_manager = MagicMockMem(mem0)
    monkeypatch.setattr(p, "_cleanup_kb_image_urls", lambda m: m)
    monkeypatch.setattr(p, "_strip_unknown_kb_images", lambda m, sid: m)
    from ai.agents.AiDiagnosisPlatform.pipeline import AgentState
    state = AgentState(session_id="s-vm", phase="diagnosing", problem_summary="t")
    state.diagnosis_rounds = 0
    await p._finalize_diagnosis("s-vm", state, "", "ask", "好的",
                                vehicle_choices=["a", "b"])
    assert "vehicle_mode" not in mem0.metadata


# ================================================================
# 开场类目短接（0930 产品定稿：点「界面报故障码」→ 引导输码，不走诊断）
# 真实入口 _agent_think_stream——此前零覆盖，是「测试环境点故障码仍回常规
# 内容」的唯一可疑点，必须走真链路口径验证。
# ================================================================

_FIXED_CODE_MSG = ("故障码比较多，就不列选项啦。\n\n"
                   "请直接把界面显示的故障码输入给我（一个或多个都行），"
                   "我帮您查处理方法。")
_OPEN_CATS = ["界面报故障码", "堆垛失败", "车辆停着不动"]


async def _drive_stream(platform, sid, query):
    """按真实入口跑一轮，返回 (token 拼接, 事件名列表)。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import AgentState

    mem = await platform._memory_manager.get_memory(sid)
    mem.metadata["vehicle_mode"] = dict(_VM, opening_choices=list(_OPEN_CATS))
    state = AgentState(session_id=sid, phase="idle",
                       original_query=query, problem_summary=query)
    request = type("R", (), {})()
    request.session_id = sid
    request.query = query
    request.skip_retrieval = False
    request.created_by = "tester"
    tokens, events = [], []
    async for ev in platform._agent_think_stream(request, state, mem):
        events.append(ev["event"])
        if ev["event"] == "token":
            data = ev["data"]
            tokens.append(data if isinstance(data, str) else data.get("token", ""))
    return "".join(tokens), events


async def test_opening_fault_code_shortcut_zero_retrieval(platform):
    """点「界面报故障码」→ 固定引导话术直出，且不碰检索/LLM。"""
    sid = "vm-open-code"
    platform._retriever.retrieve_domain_dual = _boom_async
    platform._llm_client.stream = _boom_stream
    text, events = await _drive_stream(platform, sid, "界面报故障码")
    assert text == _FIXED_CODE_MSG
    assert "result" in events


async def test_opening_non_code_category_no_shortcut(platform):
    """非故障码类目（堆垛失败，在开场选项里）不短接，仍走常规链路。"""
    sid = "vm-open-stack"
    hit = []

    async def _dual(query, domain, top_k=8, query_filter=None):
        hit.append(domain)
        return [], []

    platform._retriever.retrieve_domain_dual = _dual
    text, _ = await _drive_stream(platform, sid, "堆垛失败")
    assert text != _FIXED_CODE_MSG, "非故障码类目不得走输码引导"
    assert hit, "非故障码类目必须仍走检索"


async def test_opening_fault_code_not_in_choices_no_shortcut(platform):
    """用户自己打字（不是点气泡）→ 不在开场选项内，不短接。"""
    sid = "vm-open-typed"
    hit = []

    async def _dual(query, domain, top_k=8, query_filter=None):
        hit.append(domain)
        return [], []

    platform._retriever.retrieve_domain_dual = _dual
    text, _ = await _drive_stream(platform, sid, "界面报故障码 665")
    assert text != _FIXED_CODE_MSG, "自由输入不被类目短接（原文不等）"
    assert hit


async def _boom_async(*a, **k):
    raise AssertionError("故障码短接不应触发检索")


async def _boom_stream(*a, **k):
    raise AssertionError("故障码短接不应调用 LLM")
    yield  # pragma: no cover


# ================================================================
# 车型会话必须走主循环（0930 修复 A）
#
# 病根：车辆选项引导规则只注入主循环 prompt（_vehicle_mode_block），出选项的唯一
# 出口也只挂在主循环（JSON 顶层 vehicle_choices → _validate_vehicle_choices →
# _finalize_diagnosis → result.vehicle_choices → 前端气泡）。诊断意图默认落单轮
# 分支——纯文本流式，既没有那条规则也没有能携带选项的字段，模型只能把分叉树整张
# 表摊平在正文里（实锤：卸货/放货异常 A~G 全表直出，前端零气泡）。
# 本组用例走真实入口 _agent_think_stream，断言路由分流与 result 取数口。
# ================================================================

async def _route_probe(platform, monkeypatch, query, *, vehicle):
    """真实入口跑一轮，返回三分支各自的进入次数。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import AgentState

    calls = {"oneshot": 0, "mainloop": 0, "tool_loop": 0}

    async def _oneshot_spy(*a, **k):
        calls["oneshot"] += 1
        return
        yield  # pragma: no cover

    async def _tool_loop_spy(*a, **k):
        calls["tool_loop"] += 1
        return
        yield  # pragma: no cover

    _orig_build = platform._build_diagnosis_prompt

    def _build_spy(*a, **k):
        calls["mainloop"] += 1
        return _orig_build(*a, **k)

    async def _dual(q, domain, top_k=8, query_filter=None):
        return [], []

    monkeypatch.setattr(platform, "_diagnosis_oneshot_branch", _oneshot_spy)
    monkeypatch.setattr(platform, "_diagnosis_tool_loop_branch", _tool_loop_spy)
    monkeypatch.setattr(platform, "_build_diagnosis_prompt", _build_spy)
    platform._retriever.retrieve_domain_dual = _dual

    sid = f"route-{'vm' if vehicle else 'normal'}-{hash(query) & 0xffff}"
    mem = await platform._memory_manager.get_memory(sid)
    if vehicle:
        mem.metadata["vehicle_mode"] = dict(_VM, opening_choices=list(_OPEN_CATS))
    state = AgentState(session_id=sid, phase="idle",
                       original_query=query, problem_summary=query)
    request = type("R", (), {})()
    request.session_id = sid
    request.query = query
    request.skip_retrieval = False
    request.created_by = "tester"
    async for _ev in platform._agent_think_stream(request, state, mem):
        pass
    return calls


async def test_vehicle_session_goes_main_loop(platform, monkeypatch):
    """车型会话：点开场类目后追问分叉，必须回落主循环（车辆块+选项协议只在那儿）。
    查询串就是开场气泡的原文（= 用户点按钮发出的那条），与实机复现同形。"""
    calls = await _route_probe(platform, monkeypatch, "堆垛失败", vehicle=True)
    assert calls["mainloop"] == 1, "车型会话必须构建主循环 prompt"
    assert calls["oneshot"] == 0, "车型会话不得落单轮分支（无车辆块、无选项字段）"


async def test_normal_session_keeps_oneshot(platform, monkeypatch):
    """常规会话同一问题仍走单轮分支——守卫不得外溢影响既有路径。"""
    calls = await _route_probe(platform, monkeypatch, "堆垛失败", vehicle=False)
    assert calls["oneshot"] == 1, "常规会话默认路径零变化"
    assert calls["mainloop"] == 0


async def test_vehicle_session_ignores_diagnosis_tool_loop(platform, monkeypatch):
    """诊断工具循环开关开着也不接管车型会话（那里同样没有选项协议）。"""
    monkeypatch.setenv("AI_DIAGNOSIS_TOOL_LOOP", "1")
    calls = await _route_probe(platform, monkeypatch, "车辆停着不动", vehicle=True)
    assert calls["tool_loop"] == 0, "车型会话不得进工具循环"
    assert calls["mainloop"] == 1


async def test_vehicle_session_choices_reach_result_event(platform, monkeypatch):
    """出题轮的 vehicle_choices 必须随 result 下发并记 last_choices——
    这是前端唯一的气泡来源，也是本修复的最终产物断言。"""
    import json as _json
    from ai.agents.AiDiagnosisPlatform.pipeline import AgentState

    async def _dual(q, domain, top_k=8, query_filter=None):
        return [], []

    platform._retriever.retrieve_domain_dual = _dual
    _choices = ["货放歪/没对准", "卸货报识别超时"]
    platform._llm_client.complete = AsyncMock(side_effect=lambda *a, **k: (
        '```json\n' + _json.dumps({
            "thinking": "知识库有互斥分支",
            "action": "answer",
            "message": "具体是什么表现？",
            "vehicle_choices": _choices,
        }, ensure_ascii=False) + '\n```'))

    sid = "vm-choices-result"
    mem = await platform._memory_manager.get_memory(sid)
    mem.metadata["vehicle_mode"] = dict(_VM, opening_choices=list(_OPEN_CATS))
    state = AgentState(session_id=sid, phase="idle",
                       original_query="堆垛失败", problem_summary="堆垛失败")
    request = type("R", (), {})()
    request.session_id = sid
    request.query = "堆垛失败"
    request.skip_retrieval = False
    request.created_by = "tester"
    result = None
    async for ev in platform._agent_think_stream(request, state, mem):
        if ev["event"] == "result":
            result = ev["data"]
    assert result is not None, "必须发出 result 事件"
    assert result.get("vehicle_choices") == _choices, "选项必须随 result 下发到前端"
    assert mem.metadata["vehicle_mode"]["last_choices"] == _choices, \
        "出题轮必须记 last_choices（下一轮不重复出题）"


async def test_vehicle_session_over_limit_still_gets_buttons(platform, monkeypatch):
    """端到端兜住最坏情形：模型照抄 4 个分支（分叉树常见）→ 截前 3 下发。
    回归「用户看到一句没按钮的空问题」——那条路径上正文里没有列表，
    选项一旦被整批丢掉，用户就彻底无从选择。"""
    import json as _json
    from ai.agents.AiDiagnosisPlatform.pipeline import AgentState

    async def _dual(q, domain, top_k=8, query_filter=None):
        return [], []

    platform._retriever.retrieve_domain_dual = _dual
    # ## 4. 堆叠/堆垛失败 的 A~D 四个分支，模型原样照抄
    _branches = ["报识别超时", "反复调整后任务失败", "堆垛后货物滑动/倒塌", "空库位报识别到物料"]
    platform._llm_client.complete = AsyncMock(side_effect=lambda *a, **k: (
        '```json\n' + _json.dumps({
            "thinking": "知识库有四个互斥分支",
            "action": "answer",
            "message": "具体是什么表现？",
            "vehicle_choices": _branches,
        }, ensure_ascii=False) + '\n```'))

    sid = "vm-choices-over-limit"
    mem = await platform._memory_manager.get_memory(sid)
    mem.metadata["vehicle_mode"] = dict(_VM, opening_choices=list(_OPEN_CATS))
    state = AgentState(session_id=sid, phase="idle",
                       original_query="堆垛失败", problem_summary="堆垛失败")
    request = type("R", (), {})()
    request.session_id = sid
    request.query = "堆垛失败"
    request.skip_retrieval = False
    request.created_by = "tester"
    result = None
    async for ev in platform._agent_think_stream(request, state, mem):
        if ev["event"] == "result":
            result = ev["data"]
    assert result is not None
    assert result.get("vehicle_choices") == _branches[:3], \
        "超上限必须截前 3 下发，不得整批丢失（丢了用户就没按钮了）"
