"""Record and validate the shared stage-advance failure from test-site UI runs."""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from playwright.sync_api import Response


S13_ERROR_DETAIL = "所选下一阶段处理人不存在"
SCENARIOS = ("lifecycle", "rework", "transfer")
_FIELDS = {"scenario", "phase", "ticket_id", "http_status", "detail"}
_LOGGER = logging.getLogger(__name__)


def _valid_observation(observation: object) -> bool:
    if not isinstance(observation, dict) or observation.keys() != _FIELDS:
        return False
    return (
        observation["scenario"] in SCENARIOS
        and observation["phase"] in ("initial", "recheck")
        and (observation["phase"] == "initial" or observation["scenario"] == "lifecycle")
        and type(observation["ticket_id"]) is int
        and observation["ticket_id"] > 0
        and type(observation["http_status"]) is int
        and observation["http_status"] == 400
        and observation["detail"] == S13_ERROR_DETAIL
    )


def record_s13_failure(response: Response, ticket_id: int, scenario: str) -> None:
    """Retain only the allowlisted rejection from the requested test ticket."""
    output = os.getenv("UI_S13_EVIDENCE_FILE", "")
    if not output or os.getenv("UI_REGRESSION_DEPLOYED") != "1":
        return
    url = urlsplit(response.url)
    if (
        response.status != 400
        or response.request.method != "POST"
        or url.scheme != "https"
        or url.netloc != "usp.ep-zl.com"
        or url.path != f"/t/api/tasks/{ticket_id}/complete-step"
    ):
        return

    from playwright.sync_api import Error as PlaywrightError

    try:
        body = response.json()
    except (ValueError, PlaywrightError):
        return
    if not isinstance(body, dict):
        return
    observation = {
        "scenario": scenario,
        "phase": os.getenv("UI_S13_PHASE", ""),
        "ticket_id": ticket_id,
        "http_status": response.status,
        "detail": body.get("detail"),
    }
    if not _valid_observation(observation):
        return
    path = Path(output)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(observation, ensure_ascii=False) + "\n")
    except OSError:
        _LOGGER.warning("S13 脱敏证据未能写入")


def read_s13_observations(path: Path) -> list[dict]:
    """Read a complete append-only file. Reject malformed or unrelated rows."""
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    except (OSError, ValueError):
        return []
    return rows if all(_valid_observation(row) for row in rows) else []


def initial_observations(rows: list[dict]) -> list[dict]:
    return [
        row for row in rows
        if _valid_observation(row) and row["phase"] == "initial"
    ]


def load_confirmed_s13(evidence: dict) -> list[dict] | None:
    """Return the initial rows only when one fresh-ticket replay also failed."""
    rows = evidence.get("observations") if isinstance(evidence, dict) else None
    if not isinstance(rows, list) or len(rows) < 2 or not all(map(_valid_observation, rows)):
        return None
    initial, replay = rows[:-1], rows[-1]
    if replay["phase"] != "recheck" or any(row["phase"] != "initial" for row in initial):
        return None
    if any(row["ticket_id"] == replay["ticket_id"] for row in initial):
        return None
    return initial


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["needs-recheck"])
    parser.add_argument("evidence_file", type=Path)
    args = parser.parse_args()
    return 0 if initial_observations(read_s13_observations(args.evidence_file)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
