"""把现场机排队事件映射到当前运行的进度区。"""

from __future__ import annotations

from typing import Callable

from ai.agents.AiTaskPlatform.runtime import run_registry


def attach_host_queue_progress(
    run: run_registry.Run | None,
    *,
    add_wait: Callable[[str], None],
    complete_wait: Callable[[str, str], None],
) -> None:
    """把 host_wait / host_acquired / host_wait_timeout 转成进度项。

    add_wait(description) 负责新增一条「等待现场机」进度；
    complete_wait(description, result_summary) 负责把该条标为完成。
    """
    if run is None:
        return

    def _on_event(ev: dict) -> None:
        event_type = ev.get("type")
        if event_type == "host_wait":
            ahead = max(0, int(ev.get("position") or 1) - 1)
            add_wait(f"等待现场机 {ev.get('host')} 空闲（前方 {ahead} 个查询）")
        elif event_type == "host_acquired":
            complete_wait("已获得现场会话", "")
        elif event_type == "host_wait_timeout":
            complete_wait(
                f"等待现场机 {ev.get('host')} 超时，本次未取证",
                f"前方仍有 {ev.get('ahead')} 个查询",
            )

    run.on_event = _on_event
