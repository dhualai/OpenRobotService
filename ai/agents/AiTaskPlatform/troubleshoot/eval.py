"""调度领域排查框架的离线回归（确定性，不调 LLM、不读库）。

判三件事：
  1. 工单性质（fault / feature / question / unknown）；
  2. 调度问题领域（含「不属于调度」这一负例）；
  3. 该领域是否应该加载排查 playbook（只有 fault + 调度领域才加载）。

用法：
    python -m ai.agents.AiTaskPlatform.troubleshoot.eval
    python -m ai.agents.AiTaskPlatform.troubleshoot.eval --json out.json --verbose
    python -m ai.agents.AiTaskPlatform.troubleshoot.eval --min-kind 0.9 --min-domain 0.85

退出码：0 达标 / 1 低于阈值（可直接当 CI 卡口）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from ai.agents.AiTaskPlatform.troubleshoot.playbook import load_playbook
from ai.agents.AiTaskPlatform.troubleshoot.resolver import classify_kind, resolve_domain

CASES_PATH = Path(__file__).with_name("eval_cases.json")


def load_cases(path: Optional[str] = None) -> List[Dict[str, Any]]:
    data = json.loads(Path(path or CASES_PATH).read_text(encoding="utf-8"))
    return list(data.get("cases") or [])


def _expected_playbook(case: Dict[str, Any]) -> bool:
    if "expect_playbook" in case:
        return bool(case["expect_playbook"])
    return case.get("expect_kind") == "fault" and bool(case.get("expect_domain"))


def evaluate(cases: List[Dict[str, Any]]) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    kind_hits = domain_hits = playbook_hits = 0

    for case in cases:
        title = str(case.get("title") or "")
        description = str(case.get("description") or "")
        kind, kind_reason = classify_kind(str(case.get("task_type") or ""), title, description)
        domain, domain_reason = resolve_domain(title, description)

        expect_kind = str(case.get("expect_kind") or "")
        expect_domain = str(case.get("expect_domain") or "")
        # 与线上一致：只有故障 + 调度领域才注入领域排查流程
        actual_playbook = bool(load_playbook(domain)) if kind == "fault" and domain else False
        expect_playbook = _expected_playbook(case)

        kind_ok = kind == expect_kind
        domain_ok = domain == expect_domain
        playbook_ok = actual_playbook == expect_playbook
        kind_hits += kind_ok
        domain_hits += domain_ok
        playbook_hits += playbook_ok

        rows.append({
            "id": case.get("id") or "",
            "kind": kind,
            "expect_kind": expect_kind,
            "kind_ok": kind_ok,
            "kind_reason": kind_reason,
            "domain": domain,
            "expect_domain": expect_domain,
            "domain_ok": domain_ok,
            "domain_reason": domain_reason,
            "playbook_ok": playbook_ok,
            "actual_playbook": actual_playbook,
            "expect_playbook": expect_playbook,
        })

    total = len(rows)
    failures = [r for r in rows if not (r["kind_ok"] and r["domain_ok"] and r["playbook_ok"])]
    return {
        "total": total,
        "kind_accuracy": round(kind_hits / total, 4) if total else 0.0,
        "domain_accuracy": round(domain_hits / total, 4) if total else 0.0,
        "playbook_accuracy": round(playbook_hits / total, 4) if total else 0.0,
        "failures": failures,
        "rows": rows,
    }


def _print_report(result: Dict[str, Any], verbose: bool = False) -> None:
    print(f"用例数: {result['total']}")
    print(f"性质准确率: {result['kind_accuracy']:.2%}")
    print(f"领域准确率: {result['domain_accuracy']:.2%}")
    print(f"playbook 选择准确率: {result['playbook_accuracy']:.2%}")
    if result["failures"]:
        print("\n失败用例:")
        for row in result["failures"]:
            print(
                f"- {row['id']}: kind {row['kind']}（期望 {row['expect_kind']}，{row['kind_reason']}）; "
                f"domain {row['domain'] or '空'}（期望 {row['expect_domain'] or '空'}，{row['domain_reason']}）; "
                f"playbook={row['actual_playbook']}（期望 {row['expect_playbook']}）"
            )
    if verbose:
        print("\n全部用例:")
        for row in result["rows"]:
            flag = "OK" if row["kind_ok"] and row["domain_ok"] and row["playbook_ok"] else "FAIL"
            print(
                f"[{flag}] {row['id']}: kind={row['kind']} domain={row['domain'] or '-'} "
                f"playbook={row['actual_playbook']}"
            )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="调度领域排查框架离线回归")
    parser.add_argument("--cases", help="用例文件路径（默认 troubleshoot/eval_cases.json）")
    parser.add_argument("--json", help="把逐条结果写入指定 JSON 文件")
    parser.add_argument("--verbose", action="store_true", help="打印全部用例")
    parser.add_argument("--min-kind", type=float, default=0.9, help="性质准确率下限")
    parser.add_argument("--min-domain", type=float, default=0.85, help="领域准确率下限")
    args = parser.parse_args(argv)

    result = evaluate(load_cases(args.cases))
    _print_report(result, verbose=args.verbose)

    if args.json:
        Path(args.json).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    if result["kind_accuracy"] < args.min_kind or result["domain_accuracy"] < args.min_domain:
        print(
            f"\n未达标：kind {result['kind_accuracy']:.2%} < {args.min_kind:.0%} "
            f"或 domain {result['domain_accuracy']:.2%} < {args.min_domain:.0%}"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
