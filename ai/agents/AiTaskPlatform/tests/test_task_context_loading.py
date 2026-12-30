import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ai.agents.AiTaskPlatform.contexts.contexts import load_task_context
from ai.agents.AiTaskPlatform.pipeline import AiTaskAgent
from ai.agents.AiTaskPlatform.services.diagnosis_worker import _diagnose_one


@pytest.mark.parametrize("result", [{}, ModuleNotFoundError("No module named 'jwt'")])
def test_automatic_diagnosis_stops_before_analysis_and_comment(monkeypatch, result):
    reader = Mock(return_value=result)
    if isinstance(result, Exception):
        reader.side_effect = result
    monkeypatch.setitem(sys.modules, "ai.core.task_adapter", SimpleNamespace(load_task_context_dict=reader))
    monkeypatch.setattr(AiTaskAgent, "_ensure_clients", AsyncMock())
    analysis = AsyncMock()
    comment = Mock()
    monkeypatch.setattr(AiTaskAgent, "_run_analysis", analysis)
    monkeypatch.setattr(AiTaskAgent, "_add_diagnosis_comment", comment)

    assert asyncio.run(_diagnose_one(1545))["status"] == "failed"
    reader.assert_called_once_with("1545")
    analysis.assert_not_called()
    comment.assert_not_called()


def test_task_without_intake_diagnosis_still_loads(monkeypatch):
    reader = Mock(return_value={"title": "调度顺序异常", "description": "任务执行顺序与预期不符"})
    monkeypatch.setitem(sys.modules, "ai.core.task_adapter", SimpleNamespace(load_task_context_dict=reader))
    assert load_task_context("1545").title == "调度顺序异常"
