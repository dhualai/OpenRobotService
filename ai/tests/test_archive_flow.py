# -*- coding: utf-8 -*-
"""归档流 AI 环节测试（ORS-986）。

覆盖：初稿生成的三时序（AI 先写/处理人先写/空内容拒绝）、SSE 事件序列、
标题解析、入库打标、process_ticket 的 archive_content 覆盖、幂等去重。
backend 零改动是本设计的前提——测试同时验证 SQL 条件写回的形态。
"""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai.core import archive_flow, solution_sink

# ---------------- fakes ----------------


class FakeResult:
    def __init__(self, rowcount=1, mappings_rows=()):
        self._rowcount = rowcount
        self._rows = mappings_rows

    @property
    def rowcount(self):
        return self._rowcount

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def all(self):
        return list(self._rows)


class FakeDB:
    """记录 execute 的 SQL 与参数；SELECT 按 callsite 注水。"""

    def __init__(self, select_rows=(), update_rowcount=1):
        self.executed = []
        self._select_rows = select_rows
        self._update_rowcount = update_rowcount
        self.committed = 0

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.executed.append((sql, params))
        if sql.lstrip().upper().startswith("SELECT"):
            # ORS-1035 之后归档流会额外查 task_comments 收集现场图片，若与归档
            # 报告共用同一份 select_rows，会把 7 列的报告字典塞进
            # `for atts, created_by in rows` → ValueError: too many values to unpack。
            if "task_comments" in sql:
                return FakeResult(mappings_rows=())
            return FakeResult(mappings_rows=self._select_rows)
        return FakeResult(rowcount=self._update_rowcount)

    def commit(self):
        self.committed += 1

    def close(self):
        pass


class FakeLLM:
    def __init__(self, chunks):
        self._chunks = chunks
        self.calls = []

    async def stream(self, prompt, **kw):
        self.calls.append(prompt)
        for c in self._chunks:
            yield c


@pytest.fixture
def patch_db(monkeypatch):
    """archive_flow / solution_sink 内联 import 的 SessionLocal 换成可控 fake。"""
    holder = {"db": FakeDB()}

    def factory():
        return holder["db"]

    from ai.core import database

    monkeypatch.setattr(database, "SessionLocal", factory)
    return holder


def _drain(queue: asyncio.Queue) -> list[dict]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


# ---------------- 生成：三时序 ----------------


@pytest.mark.asyncio
async def test_generate_happy_path_writes_and_emits(patch_db, monkeypatch):
    """AI 先于处理人：事件序列 title→delta→done，且 SQL 带(content='')条件写回。"""
    patch_db["db"] = FakeDB(
        select_rows=[
            {
                "id": 1,
                "title": "T",
                "description": "D",
                "metadata_info": {},
                "task_type": "problem",
                "project_name": "P",
                "status": "archiving",
                "assigned_to": "",
                "report_id": 9,
                "version": 1,
                "content": "",
                "submit_status": "draft",
                "resolution_summary": "rs",
                "comments": "c",
                "last_human": "x",
            }
        ],
        update_rowcount=1,
    )
    monkeypatch.setattr(
        archive_flow,
        "load_archive_context",
        async_stub(
            {
                "report_id": 9,
                "version": 1,
                "content": "",
                "submit_status": "draft",
                "title": "T",
                "description": "D",
                "resolution_summary": "rs",
                "task_type": "problem",
                "project_name": "P",
                "comments": "处理人：换了雷达",
                "last_human": "处理人",
                "meta": {},
            }
        ),
    )

    class LLM:
        async def stream(self, prompt, **kw):
            # 报告结构已收敛为「问题描述 + 解决方案」两节（见 archive_flow._REPORT_PROMPT）
            assert "问题描述" in prompt  # 结构约定
            for c in ["# 标题行\n", "## 问题描述\n", "内容"]:
                yield c

    monkeypatch.setattr("ai.core.solution_distiller._get_distill_llm", async_stub(LLM()))
    # 评论图片引用单独走一条 SQL，本用例只验事件序列与条件写回，替掉避免 FakeDB 串行
    monkeypatch.setattr(solution_sink, "load_comment_image_refs", lambda tid: [])

    q: asyncio.Queue = asyncio.Queue()
    await archive_flow.generate_stream_task(1, q, "tester")
    evs = _drain(q)
    types = [e["type"] for e in evs]
    assert types[0] == "status"
    assert "title" in types and "delta" in types
    assert types[-1] == "done"
    upd = [s for s, _ in patch_db["db"].executed if "UPDATE archive_reports" in s]
    assert upd and "content = ''" in upd[0]  # 条件写回防覆盖


@pytest.mark.asyncio
async def test_generate_skips_when_human_wrote_first(patch_db, monkeypatch):
    """处理人先写：写回 0 行 → skipped 事件，绝不覆盖。"""
    monkeypatch.setattr(
        archive_flow,
        "load_archive_context",
        async_stub(
            {
                "report_id": 9,
                "version": 1,
                "content": "我的版本",
                "submit_status": "draft",
                "title": "T",
                "description": "D",
                "resolution_summary": "rs",
                "task_type": "",
                "project_name": "",
                "comments": "",
                "last_human": "",
                "meta": {},
            }
        ),
    )
    patch_db["db"] = FakeDB(update_rowcount=0)  # content='' 条件不命中
    monkeypatch.setattr("ai.core.solution_distiller._get_distill_llm", async_stub(FakeLLM(["# x\n正文"])))

    q: asyncio.Queue = asyncio.Queue()
    await archive_flow.generate_stream_task(1, q, "tester")
    evs = _drain(q)
    assert evs[-1]["type"] == "skipped"


@pytest.mark.asyncio
async def test_generate_refuses_non_draft_state(patch_db, monkeypatch):
    """报告已 approved（非 draft/rejected）→ 直接拒绝，不生成。"""
    monkeypatch.setattr(
        archive_flow,
        "load_archive_context",
        async_stub(
            {
                "report_id": 9,
                "version": 2,
                "content": "已归档内容",
                "submit_status": "approved",
                "title": "T",
                "description": "",
                "resolution_summary": "",
                "task_type": "",
                "project_name": "",
                "comments": "",
                "last_human": "",
                "meta": {},
            }
        ),
    )
    patch_db["db"] = FakeDB()
    q: asyncio.Queue = asyncio.Queue()
    await archive_flow.generate_stream_task(1, q, "tester")
    evs = _drain(q)
    # approved 报告必有内容 → 走「不覆盖已有内容」跳过路径（语义上也不该重写终态报告）
    assert evs[-1]["type"] == "skipped"


# ---------------- spawn 幂等 ----------------


@pytest.mark.asyncio
async def test_spawn_is_idempotent(monkeypatch):
    monkeypatch.setattr(
        archive_flow,
        "load_archive_context",
        async_stub(
            {
                "report_id": 9,
                "version": 1,
                "content": "",
                "submit_status": "draft",
                "title": "T",
                "description": "",
                "resolution_summary": "",
                "task_type": "",
                "project_name": "",
                "comments": "",
                "last_human": "",
                "meta": {},
            }
        ),
    )
    monkeypatch.setattr(
        "ai.core.solution_distiller._get_distill_llm", async_stub(FakeLLM(["慢"]))
    )  # 永远不结束的假流太麻烦，用短流+sleep
    q1: asyncio.Queue = asyncio.Queue()
    assert archive_flow.spawn_generation(1, q1, "u") is True
    assert archive_flow.spawn_generation(1, q2 := asyncio.Queue(), "u") is False
    task = archive_flow._ACTIVE.pop(1)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# ---------------- 入库：approved 报告 → 卡 → 打标 ----------------


@pytest.mark.asyncio
async def test_ingest_worker_drives_archive_sink(patch_db, monkeypatch):
    """入库只留一条驱动：队列与处理都走 solution_sink（2026-10-16 收口）。

    此前这里自己拼 SQL、调 process_ticket(archive_content=…)、再补写
    archive_knowledge_indexed，而 knowledge_worker 里还有一套归档分支，
    两套并行（他重建向量、我们只 patch payload）。收口后：
    load_archived_candidates + process_archived_ticket，worker 自己不碰 DB。
    """
    rows = [
        {
            "id": 7,
            "report_content": "# 归档报告全文",
            "report_version": 1,
            "title": "T",
            "description": "D",
            "metadata_info": {},
            "project_name": "P",
            "task_type": "problem",
        }
    ]
    seen = {}

    def fake_load(limit):
        seen["limit"] = limit
        return rows

    async def fake_process(row, retriever, dry_run=False):
        seen["row"] = row
        return "indexed"

    async def no_process_ticket(*args, **kwargs):
        raise AssertionError("收口后不应再走 process_ticket")

    async def fake_retriever():
        return object()

    monkeypatch.setattr(solution_sink, "load_archived_candidates", fake_load)
    monkeypatch.setattr(solution_sink, "process_archived_ticket", fake_process)
    monkeypatch.setattr(solution_sink, "process_ticket", no_process_ticket)
    monkeypatch.setattr("ai.core.get_retrieval_service", fake_retriever)
    stop = asyncio.Event()
    worker = asyncio.create_task(archive_flow.run_archive_ingest_worker(stop))
    await asyncio.sleep(0.2)
    stop.set()
    await asyncio.wait_for(worker, timeout=5)

    assert seen["row"] == rows[0]  # 行原样交给 process_archived_ticket
    assert seen["limit"] == 10  # 批量大小沿用原来的 10
    upd = [s for s, _ in patch_db["db"].executed if "archive_knowledge_indexed" in s]
    assert not upd  # 打标在 process_archived_ticket 里，worker 不再自己写


@pytest.mark.asyncio
async def test_ingest_worker_failure_keeps_going_without_marking(patch_db, monkeypatch):
    """入库失败（qdrant 异常等）不打标、不打挂 worker，下轮重试。"""
    calls = []

    async def fake_process(row, retriever, dry_run=False):
        calls.append(row["id"])
        raise RuntimeError("qdrant down")

    async def fake_retriever():
        return object()

    monkeypatch.setattr(
        solution_sink,
        "load_archived_candidates",
        lambda limit: [{"id": 7, "report_content": "x", "report_version": 1}],
    )
    monkeypatch.setattr(solution_sink, "process_archived_ticket", fake_process)
    monkeypatch.setattr("ai.core.get_retrieval_service", fake_retriever)
    stop = asyncio.Event()
    worker = asyncio.create_task(archive_flow.run_archive_ingest_worker(stop))
    await asyncio.sleep(0.2)
    stop.set()
    await asyncio.wait_for(worker, timeout=5)

    assert calls  # 被调用过，异常没把 worker 打挂
    upd = [s for s, _ in patch_db["db"].executed if "UPDATE tasks" in s and "archive_knowledge_indexed" in s]
    assert not upd  # 未打标


# ---------------- process_ticket：archive_content 覆盖 ----------------


@pytest.mark.asyncio
async def test_process_ticket_archive_content_overrides_meta(monkeypatch):
    captured = {}

    async def fake_distill(title, description, resolution_summary, comments_text, llm=None, task_type=""):
        captured["rs"] = resolution_summary
        return {
            "problem_summary": "p",
            "root_cause": "r",
            "solution_steps": "s",
            "fault_code": "",
            "robot_type": "",
        }

    monkeypatch.setattr("ai.core.solution_distiller.distill_solution", fake_distill)
    monkeypatch.setattr(solution_sink, "load_comments_text", lambda tid: ("", ""))
    monkeypatch.setattr(solution_sink, "_resolver_from_oplog", lambda tid: "张三")
    monkeypatch.setattr(solution_sink, "mark_indexed", lambda tid, st: None)

    class R:
        async def index_task_resolution(self, **kw):
            return True

    row = {
        "id": 1,
        "title": "T",
        "description": "D",
        "assigned_to": "",
        "metadata_info": {"resolution_summary": "旧的敷衍总结"},
        "project_name": "",
        "task_type": "problem",
    }
    st = await solution_sink.process_ticket(row, R(), archive_content="归档报告全文（人审过）")
    assert st == "indexed"
    assert captured["rs"] == "归档报告全文（人审过）"  # 归档内容覆盖敷衍总结


# ---------------- helpers ----------------


def async_stub(value):
    """返回一个 async 函数，调用时返回 value（支持可调用 value 的形态）。"""
    if callable(value) and not isinstance(value, type):

        async def f(*a, **kw):
            return value(*a, **kw)
    else:

        async def f(*a, **kw):
            return value

    return f


# ---------------- 归档沉淀卡落 kb（ORS-1160）----------------


def _sink_row(**kw):
    row = {
        "id": 707,
        "title": "流程编排下发任务报任务状态不一致",
        "description": "任务管理下发正常，流程编排下发报状态不一致。",
        "assigned_to": "oD5oY3dpnlcz0RxuUAcr94niKaO0",
        "project_name": "某项目",
        "task_type": "problem",
        "metadata_info": json.dumps({"fault_code": "任务状态不一致", "robot_type": "XCD06"}),
        "report_content": "## 问题及背景\n\n正文一\n\n## 办法及原因\n\n正文二",
        "report_reviewer": "user_admin",
        "report_version": 2,
        "report_reviewed_at": None,
    }
    row.update(kw)
    return row


def test_sink_md_filename_matches_point_id(tmp_path, monkeypatch):
    """文件名与老流程同一约定：工单{id}_{point_id 前 12 位}.md。"""
    monkeypatch.setattr(archive_flow, "resolve_user_name", lambda raw: "")
    path = archive_flow.write_archive_sink_md(_sink_row(), out_dir=tmp_path)
    pid = archive_flow._sink_point_id(707)
    assert Path(path).name == f"工单707_{pid[:12]}.md"
    assert Path(path).parent == tmp_path


def test_sink_md_resolves_names_and_type(tmp_path, monkeypatch):
    """解决人显示姓名、类型显示中文，不把 openid / 枚举值写进档案。"""
    names = {"oD5oY3dpnlcz0RxuUAcr94niKaO0": "王卓", "user_admin": "管理员"}
    monkeypatch.setattr(archive_flow, "resolve_user_name", lambda raw: names.get(raw, ""))
    text = Path(archive_flow.write_archive_sink_md(_sink_row(), out_dir=tmp_path)).read_text(encoding="utf-8")
    assert "解决人: 王卓" in text
    assert "审核人: 管理员" in text
    assert "类型: 问题" in text
    assert "oD5oY3dpnlcz" not in text and "problem" not in text


def test_sink_md_hides_raw_openid_when_unresolved(tmp_path, monkeypatch):
    """查不到人时，openid 不往档案里写，回退成 -。"""
    monkeypatch.setattr(archive_flow, "resolve_user_name", lambda raw: "")
    text = Path(archive_flow.write_archive_sink_md(_sink_row(), out_dir=tmp_path)).read_text(encoding="utf-8")
    assert "解决人: -" in text
    assert "oD5oY3dpnlcz" not in text


def test_sink_md_idempotent_and_edge_cases(tmp_path, monkeypatch):
    """同一单重复落盘覆盖同一文件；空标题不出现「工单 #1：工单 #1」。"""
    monkeypatch.setattr(archive_flow, "resolve_user_name", lambda raw: "")
    a = archive_flow.write_archive_sink_md(_sink_row(), out_dir=tmp_path)
    b = archive_flow.write_archive_sink_md(_sink_row(), out_dir=tmp_path)
    assert a == b and len(list(tmp_path.glob("*.md"))) == 1

    p = Path(archive_flow.write_archive_sink_md(_sink_row(id=9001, title=""), out_dir=tmp_path))
    assert p.read_text(encoding="utf-8").startswith("# 工单 #9001\n")


def test_sink_md_empty_report_still_written_but_not_by_worker(tmp_path, monkeypatch):
    """空报告不会进 worker（process_archived_ticket 判 empty），
    但 write_archive_sink_md 本身不做事前判断——由调用方保证。"""
    monkeypatch.setattr(archive_flow, "resolve_user_name", lambda raw: "")
    p = archive_flow.write_archive_sink_md(_sink_row(report_content=""), out_dir=tmp_path)
    assert Path(p).exists()


def test_report_prompts_use_knowledge_capture_terminology():
    for prompt in [archive_flow._SYSTEM_PROMPT, archive_flow._REPORT_PROMPT]:
        assert "知识沉淀报告" in prompt
        assert "归档报告" not in prompt


def test_prompt_requires_two_report_sections_and_no_invented_facts():
    """报告结构已收敛为「问题描述 + 解决方案」两节（与 _REPORT_PROMPT 模板一致）。

    原八节标准 MD 结构由「审核改稿 + 机械映射知识卡」承接（solution_sink
    的 _card_from_standard_report），AI 初稿只产出两节。
    """
    for heading in ("问题描述", "解决方案"):
        assert f"## {heading}" in archive_flow._REPORT_PROMPT
    assert "不编造" in archive_flow._REPORT_PROMPT
    assert "禁止编造" in archive_flow._SYSTEM_PROMPT


def test_background_writeback_does_not_overwrite_submitted_report(monkeypatch):
    database = MagicMock()
    database.execute.return_value.rowcount = 0
    monkeypatch.setitem(sys.modules, "ai.core.database", SimpleNamespace(SessionLocal=lambda: database))
    assert not archive_flow._writeback_if_empty(7, "生成的报告")
    statement, values = database.execute.call_args.args
    assert "content = ''" in str(statement)
    assert "submit_status IN ('draft', 'rejected')" in str(statement)
    assert values == {"c": "生成的报告", "rid": 7}
    database.close.assert_called_once()


@pytest.mark.asyncio
async def test_ingest_worker_drives_solution_sink_archived_path(monkeypatch):
    """归档入库只留一条驱动：队列与处理都走 solution_sink。

    收口前这里自己拼 SQL、调 process_ticket、再补写 archive_knowledge_indexed，
    与 knowledge_worker 的归档分支各跑一遍（两套标记、两套语义）。这条钉住：
    走 load_archived_candidates + process_archived_ticket，且 worker 自己不再碰 DB、
    不再调 process_ticket。
    """
    import asyncio
    from unittest.mock import AsyncMock

    from ai.core import solution_sink

    seen: dict = {}
    row = {"id": 42, "report_version": 3}

    def fake_load(limit):
        seen["limit"] = limit
        return [row]

    async def fake_process(item, retriever, dry_run=False):
        seen["processed"] = dict(item)
        stop.set()
        return "indexed"

    async def fake_retriever():
        seen["retriever"] = True
        return object()

    database = MagicMock()
    monkeypatch.setattr(solution_sink, "load_archived_candidates", fake_load)
    monkeypatch.setattr(solution_sink, "process_archived_ticket", fake_process)
    monkeypatch.setattr(
        solution_sink, "process_ticket", AsyncMock(side_effect=AssertionError("不应再走 process_ticket"))
    )
    monkeypatch.setattr("ai.core.get_retrieval_service", fake_retriever)
    monkeypatch.setitem(sys.modules, "ai.core.database", SimpleNamespace(SessionLocal=lambda: database))

    stop = asyncio.Event()
    await asyncio.wait_for(archive_flow.run_archive_ingest_worker(stop), timeout=5)

    assert seen["processed"] == row  # 行原样交给 process_archived_ticket
    assert seen["limit"] == 10  # 批量大小沿用原来的 10
    assert seen["retriever"] is True
    solution_sink.process_ticket.assert_not_called()
    assert not database.execute.called  # 打标在 process_archived_ticket 里，worker 不自己写
