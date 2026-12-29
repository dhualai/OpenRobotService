"""Read the role-based menu checks from one verified test-site UI run."""

import re

if __package__:
    from .report_data import read_object
else:
    from report_data import read_object


MODULE_ENTRY_ID = "test-site-module-entry"
MODULE_ENTRY_TITLE = "核心模块入口检查"


def load_module_entry_evidence(path, *, commit, run_id, attempt):
    payload = read_object(path)
    run = payload.get("run")
    if not isinstance(run, dict) or not (
        run.get("deployment_commit") == commit
        and run.get("run_id") == run_id
        and run.get("attempt") == attempt
        and run.get("environment") == "service-account-test"
        and run.get("application_trees_match") is True
        and run.get("deployment_drift") is False
    ):
        return None
    return payload


def module_entry_results(evidence):
    """Return the report steps and explicitly count missing roles as unverified."""
    evidence = evidence or {}
    steps = []
    missing_roles = []
    cases = evidence.get("roles", {})
    for key, role in (("reporter", "提单人"), ("handler", "处理人"), ("admin", "测试管理员")):
        case_steps = cases.get(key, {}).get("steps", {})
        if not case_steps:
            missing_roles.append(role)
        steps.extend((role, step) for step in case_steps.values())
    return steps, missing_roles


def module_entry_summary(evidence):
    steps, missing = module_entry_results(evidence)
    checks = [(role, step) for role, step in steps if step["action"] != "登录测试站"]
    passed = sum(step.get("outcome") == "passed" for _, step in checks)
    failure = next(((role, step) for role, step in steps if step.get("outcome") in {"failed", "broken"}), None)
    coverage = f"测试站页面 · {passed}/{len(checks)} 个入口通过" if checks else "测试站页面 · 本次未验证"
    if failure:
        role, step = failure
        status, tone, reason = "受阻", "failure", f"{role} · {step['action']} · {step['actual']}"
    elif missing or not checks or passed != len(checks):
        status, tone = ("部分验证", "neutral") if passed else ("未验证", "neutral")
        reason = f"本次无结果角色 · {'、'.join(missing)}" if missing else "部分入口本次未执行"
    else:
        status, tone, reason = "通过", "success", ""
    return "工作台", MODULE_ENTRY_TITLE, status, tone, coverage, reason, MODULE_ENTRY_ID


def module_entry_screenshot_url(evidence):
    url = (evidence or {}).get("screenshot_artifact_url", "")
    run_id = (evidence or {}).get("run", {}).get("run_id", "")
    return url if re.fullmatch(rf"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/{re.escape(run_id)}/artifacts/\d+", url) else ""
