"""生成业务视角测试结论报告（四层 + 步骤详情）。

层次：业务模块 → 功能场景(story) → 具体场景(title) → 执行步骤(steps)
每个步骤展示：中文动作 + 入参 + 出参 + 断言（附件内容内联）

用法：
    python automation/src/reporting/business_report.py \\
        --results automation/output/allure-results \\
        --out automation/output/test-report-business.html
"""
import argparse
import pathlib
import collections
import datetime
import html
import json
import os
import re
from urllib.parse import quote

if __package__:
    from .module_entry_evidence import (
        MODULE_ENTRY_ID, MODULE_ENTRY_TITLE, load_module_entry_evidence, module_entry_results,
        module_entry_screenshot_url, module_entry_summary,
    )
    from .api_acceptance_report import (
        API_ACCEPTANCE_STYLE, api_acceptance_totals, api_pass_text, render_api_acceptance,
    )
    from .business_scenarios import (
        BUSINESS_VALUES, BusinessStep, EVIDENCE_ATTACHMENT, OBSERVATION_SOURCES, SCENARIO_LABEL, SCENARIOS,
        TICKET_TRACE_ATTACHMENT,
        SERVICE_ACCOUNT_SCENARIOS, SOURCE_LABELS, describe_actual,
    )
    from .report_data import (
        STATUS_CN, _linked_text, actions_step_links, case_duration_ms, count_statuses, describe_counts, load_results,
        read_object, report_overview, run_metadata,
    )
    from .ticket_return_evidence import (
        CLEANUP_RESULTS, TICKET_RETURN_CASE_ID, TICKET_RETURN_FLOW, TICKET_RETURN_ID,
        UI_FAILURE_REASONS, load_ticket_return_evidence, parse_ticket_flow_evidence,
        ticket_return_screenshot_files, ticket_return_steps, ui_failure_code,
    )
    from .ticket_rework_evidence import (
        TICKET_REWORK_ID, TICKET_REWORK_STEPS, TICKET_REWORK_TITLE, load_ticket_rework_evidence,
    )
    from .ticket_transfer_evidence import (
        TEMPORARY_ACTOR_RESULTS, TICKET_TRANSFER_ID, TICKET_TRANSFER_STEPS, TICKET_TRANSFER_TITLE,
        load_ticket_transfer_evidence,
    )
else:
    from module_entry_evidence import (
        MODULE_ENTRY_ID, MODULE_ENTRY_TITLE, load_module_entry_evidence, module_entry_results,
        module_entry_screenshot_url, module_entry_summary,
    )
    from api_acceptance_report import (
        API_ACCEPTANCE_STYLE, api_acceptance_totals, api_pass_text, render_api_acceptance,
    )
    from business_scenarios import (
        BUSINESS_VALUES, BusinessStep, EVIDENCE_ATTACHMENT, OBSERVATION_SOURCES, SCENARIO_LABEL, SCENARIOS,
        TICKET_TRACE_ATTACHMENT,
        SERVICE_ACCOUNT_SCENARIOS, SOURCE_LABELS, describe_actual,
    )
    from report_data import (
        STATUS_CN, _linked_text, actions_step_links, case_duration_ms, count_statuses, describe_counts, load_results,
        read_object, report_overview, run_metadata,
    )

    from ticket_return_evidence import (
        CLEANUP_RESULTS, TICKET_RETURN_CASE_ID, TICKET_RETURN_FLOW, TICKET_RETURN_ID,
        UI_FAILURE_REASONS, load_ticket_return_evidence, parse_ticket_flow_evidence,
        ticket_return_screenshot_files, ticket_return_steps, ui_failure_code,
    )
    from ticket_rework_evidence import (
        TICKET_REWORK_ID, TICKET_REWORK_STEPS, TICKET_REWORK_TITLE, load_ticket_rework_evidence,
    )
    from ticket_transfer_evidence import (
        TEMPORARY_ACTOR_RESULTS, TICKET_TRANSFER_ID, TICKET_TRANSFER_STEPS, TICKET_TRANSFER_TITLE,
        load_ticket_transfer_evidence,
    )

DEFAULT_RESULTS = pathlib.Path('output/allure-results')
DEFAULT_OUT = pathlib.Path('output/test-report-business.html')
UI_RUN_FILE = 'service-account-ui-run.json'
LEARNER_RUN_FILE = 'learner-course-run.json'
LEARNER_READBACK_FILE = 'course-progress-run.json'
TICKET_SCENARIO = 'service-ticket-lifecycle'
LEARNING_SCENARIO = 'service-learning'
_UI_LOG_JOB = "Test-site acceptance / UI chain and real environment smoke"
_UI_LOG_STEPS = {
    **dict.fromkeys((TICKET_SCENARIO, TICKET_RETURN_ID, TICKET_REWORK_ID, LEARNING_SCENARIO),
                    (_UI_LOG_JOB, "Run UI regression")),
    TICKET_TRANSFER_ID: (_UI_LOG_JOB, "Run ticket transfer UI regression"),
}
TICKET_PHASES = {
    **dict.fromkeys(('S01', 'S02', 'S03', 'S04', 'S05'), '提单'),
    **dict.fromkeys(('S06', 'S07', 'S08', 'S09'), '派单'),
    **dict.fromkeys(('S10', 'S11', 'S12', 'S13', 'S14', 'S15', 'S16'), '处理'),
    'S17': '关闭',
}
PAGE_GAPS = {
    'service-knowledge-finance': '提交沉淀至奖励可申领的页面闭环待验证',
    LEARNING_SCENARIO: '学员答题、评分与进度待验证',
    'service-challenge': '发布至奖励待财务审核的页面闭环待验证',
}
BUSINESS_MODULES = {
    'incident-create': '我要摇人',
    'work-order-pause': '系统任务',
    'admin-permissions': '后台管理',
    TICKET_SCENARIO: '我要摇人',
    'service-knowledge-finance': '知识库',
    'service-learning': '题目生成',
    'service-challenge': '高价值问题',
}
SUMMARY_MODULE_ORDER = {
    module: index for index, module in enumerate((
        "我要摇人", "系统业务", "后台管理", "知识库", "服务号学习", "服务号高价值问题",
    ))
}
SOURCE_KINDS = {
    SOURCE_LABELS['quality-api']: 'mock',
    SOURCE_LABELS['quality-infra']: 'mock',
    SOURCE_LABELS['scenarios']: 'contract',
    SOURCE_LABELS['service-account-rules']: 'rules',
    SOURCE_LABELS['service-account-ui']: 'ui',
}
SOURCE_KIND_LABELS = {
    'mock': 'Mock 验证',
    'contract': '接口契约验证',
    'rules': '后台规则验证',
    'ui': '测试站页面',
}


def _current_ticket_evidence(ui_run):
    if not ui_run or not ui_run['current']:
        return {}
    return {
        key: evidence for key, evidence in ui_run['evidence'].items()
        if evidence['outcome'] in {'passed', 'failed', 'broken'}
    }


def _source_kind(source_label):
    return SOURCE_KINDS.get(source_label, 'other')


def _source_tag(source_label, kind):
    label = SOURCE_KIND_LABELS.get(kind, source_label)
    return (f'<span class="src-tag {kind}" title="{esc(source_label)}">'
            f'{esc(label)}</span>')


def _mock_only(scenario_id):
    """该流程是否只有 Mock 车道证据：是则不进摘要页，只留完整报告。"""
    scenario = SCENARIOS.get(scenario_id)
    return bool(scenario) and _source_kind(scenario.source) == 'mock'


# 页面暂无入口、只能由接口触发的流程：不进摘要页，
# 否则读者会以为页面上能这么操作。
CONTRACT_ONLY_SCENARIOS = {
    'work-order-pause': '页面暂无暂停入口，仅接口可触发',
}


def _summary_excluded(scenario_id):
    """Mock 和仅有接口契约的场景留在完整报告。"""
    return _mock_only(scenario_id) or scenario_id in CONTRACT_ONLY_SCENARIOS


TICKET_API_EVIDENCE = (
    ('test_call_to_ticket_close.TestCallToTicketClose#test_call_qa_to_ticket_close',
     'quality-api', ('S03', 'S04', 'S05', 'S08', 'S09', 'S10', 'S11', 'S12',
                     'S13', 'S14', 'S15', 'S16', 'S17')),
    ('test_real_backend_smoke#test_task_create_and_get', 'real', ('S05',)),
    ('test_ticket_lifecycle_real.TestTicketLifecycleReal#test_ticket_lifecycle_real',
     'real', ('S09', 'S10', 'S11', 'S12', 'S13', 'S14', 'S15', 'S16', 'S17')),
)

# 技术明细按「摇人吧」服务号的功能入口命名；键仍用用例里的 allure feature 标签。
MODULE_DISPLAY = {
    '后台管理': '知识库',
}

FEATURE_INFO = {
    '我要摇人': ('用户端入口', '用户通过智能对话描述问题，系统识别意图后自动创建工单'),
    '系统任务': ('工单全生命周期', '创建、查询、指派、状态流转、催办、评论、关闭等核心处理流程'),
    '后台管理': ('管理后台', '项目、用户、角色权限、知识库、统计日报等配置与运营能力'),
    '认证': ('登录与鉴权', '登录、令牌刷新、权限校验、越权访问拦截'),
    '业务链路': ('端到端流程', '跨模块串联：对话 → AI 问答 → 转工单 → 处理 → 关闭'),
}

STORY_LABEL = {
    '用户': '用户管理', '消息': '消息收发', '会话': '通话会话', '创建工单': '创建工单',
    '角色': '角色权限', '指派工单': '工单指派', '风险': '风险识别', '登录': '登录认证',
    '项目': '项目管理', '查询工单': '工单查询', '催办': '工单催办', '问答': 'AI 问答',
    '认证': '认证机制', '点赞': '点赞互动', '状态流转': '状态流转', '更新工单': '更新工单',
    '删除工单': '删除工单', '评论': '工单评论', '统计': '数据统计', '日报': '日报导出',
    '全链路': '全流程串联', '权限': '权限校验', '阶段响应': '阶段协商',
    '阶段完成': '阶段推进', '规格文档': '问题文档', '操作日志': '操作记录',
    '工单关联': '工单关联关系', '知识发布': '知识发布', '知识检索': '知识检索',
}

# 路径 → 业务对象（正则）
RESOURCES = [
    (r'^/api/tasks/\d+/status$', '工单状态'),
    (r'^/api/tasks/\d+/assign$', '工单指派'),
    (r'^/api/tasks/\d+/comments', '工单评论'),
    (r'^/api/tasks/\d+/spec-doc', '问题文档'),
    (r'^/api/tasks/\d+/relations', '工单关联'),
    (r'^/api/tasks/\d+/operation-logs', '操作记录'),
    (r'^/api/tasks/\d+/respond', '阶段协商'),
    (r'^/api/tasks/\d+/complete-step', '阶段推进'),
    (r'^/api/tasks/\d+', '工单'),
    (r'^/api/tasks/cuiban-notification', '工单催办'),
    (r'^/api/tasks/assignable-users', '可指派人员'),
    (r'^/api/tasks/filter', '工单筛选'),
    (r'^/api/tasks/stats', '工单统计'),
    (r'^/api/tasks', '工单'),
    (r'^/api/call/conversations', '通话会话'),
    (r'^/api/call/messages', '通话消息'),
    (r'^/api/call/qa/ask', 'AI 问答'),
    (r'^/api/call/qa/submit', '问题提交'),
    (r'^/api/call/qa/ticket', '转工单'),
    (r'^/api/call', '通话'),
    (r'^/api/admin/projects/\w+/risks', '项目风险'),
    (r'^/api/admin/projects', '项目'),
    (r'^/api/admin/users', '用户'),
    (r'^/api/admin/roles', '角色'),
    (r'^/api/admin/knowledge', '知识库'),
    (r'^/api/admin/daily-reports', '日报'),
    (r'^/api/admin/tickets', '后台工单'),
    (r'^/api/admin', '后台配置'),
    (r'^/api/auth/login', '登录'),
    (r'^/api/auth/refresh', '令牌刷新'),
    (r'^/api/auth', '认证'),
    (r'^/api/health', '健康检查'),
]

VERBS = {'GET': '查询', 'POST': '提交', 'PUT': '更新', 'PATCH': '更新', 'DELETE': '删除'}
SPECIAL = {
    ('POST', '/api/tasks'): '提交建单请求',
    ('POST', '/api/auth/login'): '提交登录请求',
    ('DELETE', '/api/tasks'): '删除工单',
}


def translate_step(raw):
    """把 "POST /api/tasks/1/status" 翻译成 "更新工单状态"。"""
    if not raw:
        return '(未命名步骤)'
    parts = raw.split(' ', 1)
    if len(parts) != 2:
        return raw
    method, path = parts[0].upper(), parts[1].split('?')[0]
    if (method, path) in SPECIAL:
        return SPECIAL[(method, path)]
    for pattern, label in RESOURCES:
        if re.match(pattern, path):
            return VERBS.get(method, method) + label
    return raw


def load_att(root, step):
    """读取步骤附件：{'Request': text, 'Response': text, '断言信息': text}"""
    out = {}
    attachments = step.get('attachments')
    if not isinstance(attachments, list):
        return out
    for a in attachments:
        if not isinstance(a, dict):
            continue
        src, name = a.get('source'), a.get('name')
        if not isinstance(src, str) or not src or pathlib.Path(src).name != src or not name:
            continue
        p = root / src
        if p.exists():
            try:
                out[name] = p.read_text(encoding='utf-8')
            except Exception:
                pass
    return out


def extract_steps(root, steps, depth=0):
    out = []
    if not isinstance(steps, list):
        return out
    for s in steps:
        if not isinstance(s, dict):
            continue
        out.append({
            'raw': s.get('name') or '',
            'label': translate_step(s.get('name') or ''),
            'status': s.get('status') or 'unknown',
            'depth': depth,
            'att': load_att(root, s),
        })
        out.extend(extract_steps(root, s.get('steps'), depth + 1))
    return out


def result_labels(result):
    labels = result.get('labels')
    if not isinstance(labels, list):
        return {}
    return {
        item['name']: item['value'] for item in labels if isinstance(item, dict)
        and isinstance(item.get('name'), str) and isinstance(item.get('value'), str)
    }


def case_anchor(result):
    uid = result.get('uuid')
    return f'case-{uid}' if isinstance(uid, str) and re.fullmatch(r'[a-fA-F0-9-]+', uid) else ''


def collect(root=DEFAULT_RESULTS, *, results=None):
    scenes = collections.defaultdict(lambda: collections.defaultdict(list))
    for d in load_results(root) if results is None else results:
        labels = result_labels(d)
        source = d['source']
        module = BUSINESS_MODULES.get(labels.get(SCENARIO_LABEL))
        if module:
            feat = module
        elif source in OBSERVATION_SOURCES:
            feat = source
        else:
            feat = labels.get('feature') or source or '来源未标注'
        story = labels.get('story') or '未标注场景'
        details = d.get('statusDetails')
        details = details if isinstance(details, dict) else {}
        scenes[feat][story].append({
            'title': d['name'],
            'status': d['status'],
            'source': source,
            'anchor': case_anchor(d),
            'steps': extract_steps(d['directory'], d.get('steps')),
            'message': str(details.get('message') or '').strip(),
            'duration': case_duration_ms(d),
        })
    return scenes


def esc(x):
    return (str(x).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


def _business_evidence(result, scenario_id):
    found = {}
    nodes = [result]
    while nodes:
        node = nodes.pop()
        attachments = node.get('attachments')
        if isinstance(attachments, list):
            for attachment in attachments:
                if not isinstance(attachment, dict) or attachment.get('name') != EVIDENCE_ATTACHMENT:
                    continue
                source = attachment.get('source')
                if not isinstance(source, str) or not source or pathlib.Path(source).name != source:
                    continue
                evidence = read_object(result['directory'] / source)
                step = evidence.get('step')
                if evidence.get('scenario') == scenario_id and isinstance(step, str):
                    found[step] = evidence
        steps = node.get('steps')
        if isinstance(steps, list):
            nodes.extend(step for step in steps if isinstance(step, dict))
    return found


def _load_raw_service_account_ui(root):
    """Read only the known lifecycle result and its assertion outcomes."""
    scenario_id = TICKET_SCENARIO
    scenario = SERVICE_ACCOUNT_SCENARIOS[scenario_id]
    case_names = {
        f'{package}.{test}#{test}'
        for package in ('tests.ui', 'automation.tests.ui')
        for test in ('test_call_qa_to_ticket_close_regression', 'test_service_account_ticket_lifecycle')
    }
    cases = [
        result for result in load_results(root)
        if result.get('name') == '测试环境双角色工单闭环' and result.get('fullName') in case_names
    ]
    if not cases:
        return None
    latest = max(
        cases, key=lambda result: result['start'] if type(result.get('start')) is int else 0,
    )
    evidence = {}
    seen = set()
    steps = latest.get('steps')
    for node in steps if isinstance(steps, list) else []:
        if not isinstance(node, dict):
            continue
        step_id = str(node.get('name', '')).partition(' ')[0]
        if step_id not in scenario.steps:
            continue
        if step_id in seen:
            evidence[step_id] = {'outcome': 'broken'}
            continue
        seen.add(step_id)
        status = node.get('status')
        if status in ('failed', 'broken', 'skipped'):
            evidence[step_id] = {'outcome': status}
            details = node.get('statusDetails')
            if status == 'failed' and isinstance(details, dict):
                message = details.get('message')
                if isinstance(message, str) and (code := ui_failure_code(message)):
                    evidence[step_id]['reason'] = code
            continue
        attachments = node.get('attachments')
        for attachment in attachments if isinstance(attachments, list) else []:
            if not isinstance(attachment, dict):
                continue
            label = attachment.get('name')
            if label not in (EVIDENCE_ATTACHMENT, f'{step_id}-断言与响应摘要'):
                continue
            source = attachment.get('source')
            if not isinstance(source, str) or not re.fullmatch(r'[0-9a-f-]+-attachment\.json', source):
                continue
            summary = read_object(latest['directory'] / source)
            if label == EVIDENCE_ATTACHMENT:
                if (
                    status == 'passed' and summary.get('scenario') == scenario_id
                    and summary.get('step') == step_id and summary.get('outcome') == 'passed'
                ):
                    evidence[step_id] = {'outcome': 'passed'}
                continue
            assertion = summary.get('assertion')
            if summary.get('step_id') == step_id and isinstance(assertion, dict):
                if assertion.get('result') == '失败':
                    evidence[step_id] = {'outcome': 'failed'}
                elif status == 'passed' and assertion.get('result') == '通过' and assertion.get('actual'):
                    evidence[step_id] = {'outcome': 'passed'}
    trace_attachments = [
        attachment.get('source') for attachment in latest.get('attachments') or ()
        if isinstance(attachment, dict) and attachment.get('name') == TICKET_TRACE_ATTACHMENT
    ]
    trace = {}
    if (
        len(trace_attachments) == 1 and isinstance(trace_attachments[0], str)
        and re.fullmatch(r'[0-9a-f-]+-attachment\.json', trace_attachments[0])
    ):
        attachment = read_object(latest['directory'] / trace_attachments[0])
        ticket_id = attachment.get('ticket_id')
        cleanup = attachment.get('cleanup')
        status = attachment.get('status_before_cleanup')
        if type(ticket_id) is int and ticket_id > 0:
            trace['ticket_id'] = ticket_id
            if isinstance(cleanup, str) and cleanup in CLEANUP_RESULTS and cleanup != 'not_created':
                trace['cleanup'] = cleanup
            if isinstance(status, str) and status in BUSINESS_VALUES:
                trace['status_before_cleanup'] = status
        elif cleanup == 'not_created':
            trace['cleanup'] = cleanup
    return {
        'fullName': latest['fullName'], 'status': latest['status'],
        'start': latest.get('start'), 'evidence': evidence, **trace,
    }


def export_service_account_ui(root, out, run):
    """Publish only step outcomes and provenance from the UI regression."""
    case = _load_raw_service_account_ui(root)
    if case:
        out.mkdir(parents=True, exist_ok=True)
        payload = {**run, 'case': case}
        (out / UI_RUN_FILE).write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')


def load_service_account_ui(root, *, commit='', environment=''):
    run = read_object(root / UI_RUN_FILE)
    artifact_case = run.get('case')
    case = artifact_case if isinstance(artifact_case, dict) else _load_raw_service_account_ui(root)
    if not case:
        return None
    full_name = case.get('fullName')
    deployed = run.get('deployment_commit')
    matching_deployment = (
        deployed == commit
        or (
            run.get('application_trees_match') is True and isinstance(deployed, str)
            and bool(re.fullmatch(r'[a-fA-F0-9]{40}|[a-fA-F0-9]{64}', deployed))
        )
    )
    fresh = (
        isinstance(artifact_case, dict)
        and isinstance(commit, str)
        and bool(re.fullmatch(r'[a-fA-F0-9]{40}|[a-fA-F0-9]{64}', commit))
        and run.get('commit') == commit
        and bool(environment) and run.get('environment') == environment
        and isinstance(run.get('run_id'), str) and run['run_id'].isdigit()
        and isinstance(full_name, str)
        and full_name.endswith('.test_service_account_ticket_lifecycle#test_service_account_ticket_lifecycle')
    )
    current = fresh and matching_deployment and run.get('deployment_drift') is not True
    evidence = {}
    if isinstance(case.get('evidence'), dict):
        for key, outcome in case['evidence'].items():
            value = outcome.get('outcome') if isinstance(outcome, dict) else None
            if key in TICKET_PHASES and isinstance(value, str) and value in STATUS_CN:
                evidence[key] = {'outcome': value}
                reason = outcome.get('reason')
                if value == 'failed' and isinstance(reason, str) and reason in UI_FAILURE_REASONS:
                    evidence[key]['reason'] = reason
    status = case.get('status')
    start = case.get('start')
    run_time = ''
    if type(start) is int and 0 < start < 4102444800000:
        china_time = datetime.timezone(datetime.timedelta(hours=8))
        run_time = datetime.datetime.fromtimestamp(start / 1000, china_time).strftime(
            ' · %Y-%m-%d %H:%M (UTC+8)',
        )
    run_url = run.get('run_url', '')
    if not fresh or not isinstance(run_url, str) or not re.fullmatch(
        rf'https://[\w.-]+/[\w.-]+/[\w.-]+/actions/runs/{run.get("run_id", "")}', run_url,
    ):
        run_url = ''
    deploy_note = f' · 测试站部署 {deployed[:8]}' if current and deployed != commit else ''
    if current:
        provenance = f'本次提交页面实跑 · 运行 {run["run_id"]} · {environment}{deploy_note}{run_time}'
    elif fresh:
        provenance = f'本次提交的测试脚本已实跑 · 运行 {run["run_id"]} · 站点部署提交待核对{run_time}'
    else:
        provenance = f'测试站独立实跑{run_time}（历史参考）'
    return {
        'source': SOURCE_LABELS['service-account-ui'],
        'status': status if isinstance(status, str) and status in STATUS_CN else 'unknown',
        'evidence': evidence,
        'current': current,
        'fresh': fresh,
        'provenance': provenance,
        'run_url': run_url,
        'ticket_trace': parse_ticket_flow_evidence(
            {'run': run, 'flow': case}, (), commit=commit, environment=environment,
        ) if current else None,
    }


def _business_result(case, judgements):
    if case is None:
        return '本次未运行', 'neutral', '本次没有收到场景结果。'
    status = case['status']
    if status == 'skipped':
        detail = case.get('statusDetails')
        message = str(detail.get('message') or '') if isinstance(detail, dict) else ''
        if 'XFAIL' in message:
            return '未验证', 'neutral', '预期失败，计入跳过。'
        if 'USE_MOCK=0 required' in message:
            return '未验证', 'neutral', '本次没有启用真实后端验证。'
        return '本次未运行', 'neutral', '本次用例已跳过。'
    if status in ('failed', 'broken') or (status == 'passed' and False in judgements):
        return '受阻', 'failure', '用例断言未通过。'
    if status != 'passed' or None in judgements:
        return '部分验证', 'neutral', '步骤证据不完整。'
    label = '模拟通过' if case['source'] == SOURCE_LABELS['quality-api'] else '通过'
    return label, 'success', ''


def _ticket_api_evidence(results):
    evidence = collections.defaultdict(list)
    for result in results:
        full_name = result.get('fullName')
        if not isinstance(full_name, str):
            continue
        for case_name, source, steps in TICKET_API_EVIDENCE:
            if full_name.endswith(case_name) and result['source'] == SOURCE_LABELS[source]:
                for step_id in steps:
                    evidence[step_id].append(result)
    return evidence


def _evidence_links(cases):
    links = []
    for case in cases:
        label = f'{case["name"]}（{case["source"]} · {STATUS_CN[case["status"]]}）'
        anchor = case_anchor(case)
        if anchor:
            links.append(
                f'<a href="#{anchor}" '
                'onclick="document.getElementById(this.hash.slice(1)).open = true">'
                f'{esc(label)}</a>'
            )
        else:
            links.append(esc(label))
    return '<br>'.join(links)


def load_learner_course(root, *, environment='', commit=''):
    data = read_object(root / LEARNER_RUN_FILE)
    run, course = data.get('run'), data.get('course')
    if (
        not isinstance(run, dict) or not isinstance(course, dict) or not environment
        or run.get('environment') != environment
    ):
        return None
    revision = run.get('commit')
    run_id = run.get('run_id')
    if (
        not isinstance(revision, str) or not re.fullmatch(r'[a-fA-F0-9]{40}|[a-fA-F0-9]{64}', revision)
        or not isinstance(run_id, str) or not re.fullmatch(r'\d+', run_id)
        or not isinstance(course.get('course_title'), str)
        or type(course.get('course_version')) is not int
    ):
        return None
    counters = ('total', 'submitted', 'scored', 'correct', 'persisted')
    if any(type(course.get(key)) is not int or course[key] < 0 for key in counters):
        return None
    total, submitted, scored, correct, persisted = (course[key] for key in counters)
    if not 0 <= correct <= scored <= submitted <= total or persisted > total:
        return None
    http_status = course.get('submit_http_status')
    rejected = type(http_status) is int and 400 <= http_status <= 599
    list_progress = course.get('list_progress') == 'passed' and total > 0 and persisted == total
    detail_progress = course.get('detail_progress')
    detail_answered = course.get('detail_answered')
    detail_text = '重新打开后的页面进度待验证'
    if type(detail_answered) is int and 0 <= detail_answered <= total:
        detail_text = f'重新打开后的页面显示 {detail_answered}/{total} 题'
    elif detail_progress == 'passed':
        detail_text = f'重新打开后的页面显示 {total}/{total} 题'
    if course.get('list_progress') == 'failed' or detail_progress == 'failed':
        outcome = False
    else:
        outcome = (list_progress and detail_answered in (None, total)) if detail_progress == 'passed' else None
    submit_outcome = bool(total and submitted == total and not rejected)
    score_outcome = False if scored < submitted else True if total and scored == total else None
    run_url = run.get('run_url', '')
    if not isinstance(run_url, str) or not re.fullmatch(
        rf'https://[\w.-]+/[\w.-]+/[\w.-]+/actions/runs/{run_id}', run_url,
    ):
        run_url = ''
    deployment = run.get('deployment_commit')
    verified_deployment = (
        isinstance(deployment, str) and bool(re.fullmatch(r'[a-fA-F0-9]{40}', deployment))
        and run.get('application_trees_match') is True and run.get('deployment_drift') is False
        and run_url == f'https://github.com/dhualai/OpenRobotService/actions/runs/{run_id}'
    )
    current = bool(commit and verified_deployment and deployment == commit)
    progress = f'课程列表回查 {persisted}/{total} 题，显示已完成。' if list_progress else ''
    readback = read_object(root / LEARNER_READBACK_FILE)
    check, check_run = readback.get('course_progress'), readback.get('run')
    readback_link = ''
    if (
        not verified_deployment and total and isinstance(check, dict) and isinstance(check_run, dict)
        and check_run.get('environment') == environment and check_run.get('run_id') != run_id
        and course.get('course_id') and readback.get('course_id') == course['course_id']
        and readback.get('article_version') == course['course_version'] and check.get('total_count') == total
        and all(type(check.get(key)) is int and 0 <= check[key] <= total for key in ('answered_count', 'detail_answered'))
    ):
        progress = f'只读回查：课程列表显示 {check["answered_count"]}/{total} 题，'
        detail_text = f'重新打开后页面显示 {check["detail_answered"]}/{total} 题'
        check_id, check_url = check_run.get('run_id'), check_run.get('run_url')
        if (
            isinstance(check_id, str) and check_id.isdigit() and isinstance(check_url, str)
            and re.fullmatch(rf'https://[\w.-]+/[\w.-]+/[\w.-]+/actions/runs/{check_id}', check_url)
        ):
            readback_link = _linked_text(f'课程进度只读回查 · 运行 {check_id}', check_url)
    submit_text = f'提交成功 {submitted}/{total} 题' if total else '未取得课程详情'
    if rejected:
        submit_text += f'，提交接口返回 HTTP {http_status}'
    deployment_note = f'部署提交 {deployment[:8]} 已核对' if verified_deployment else '站点版本归属待核对'
    reason = '学员实跑的站点版本归属待核对'
    if verified_deployment:
        reason = '普通学员链路已通过，后台完整页面流程待验证' if (
            outcome is True and submitted == scored == detail_answered == total
            and http_status == 200 and course.get('outcome') == 'passed'
        ) else '普通学员页面证据待补全'
    if outcome is False:
        reason = '重新打开课程后，答题进度显示不一致'
    elif score_outcome is False:
        reason = '学员页面评分反馈核对未通过'
    if total and submitted < total:
        reason = f'提交答案受阻（HTTP {http_status}）' if rejected else '答题提交未完成，评分与进度保存未验证'
    return {
        'provenance': f'测试站学员实跑 · {course["course_title"][:150]} v{course["course_version"]}'
                      f' · 测试脚本 {revision[:8]} · 运行 {run_id} · {deployment_note}',
        'run_url': run_url,
        'readback_link': readback_link,
        'deployment_commit': deployment if current else '',
        'summary': f'学员提交 {submitted}/{total} 题，评分反馈核对 {scored}/{total} 题' if total else '学员侧实跑未完成',
        'reason': reason,
        'blocked': rejected or outcome is False or (current and (not submit_outcome or score_outcome is False)),
        'current': current,
        'steps': [
            ('', BusinessStep('学员', '打开课程并提交答案', '课程接收本次提交'),
             submit_text, submit_outcome),
            ('', BusinessStep('学员', '查看评分和答题反馈', '页面反馈与提交后返回的评分一致'),
             f'核对 {scored}/{total} 题，实际答对 {correct} 题' if scored else '未完成评分核对',
             score_outcome),
            ('', BusinessStep('学员', '返回学习中心并重新打开课程', '课程列表和答题页均能回查进度'),
             progress + detail_text, outcome),
        ],
    }


def load_current_learner_course(root, *, commit, environment='service-account-test'):
    learner = load_learner_course(root, environment=environment, commit=commit)
    return learner if learner and learner['current'] else None


def render_business_scenarios(results, *, service_account_ui=None, learner_course=None, scenario_notes=None):
    if not isinstance(scenario_notes, dict):
        scenario_notes = {}
    cases = collections.defaultdict(list)
    for result in results:
        scenario_id = result_labels(result).get(SCENARIO_LABEL)
        if scenario_id in SCENARIOS:
            cases[scenario_id].append(result)

    priority = {'failed': 0, 'broken': 1, 'passed': 2, 'skipped': 3, 'unknown': 4}
    ticket_api = _ticket_api_evidence(results)
    ticket_evidence = _current_ticket_evidence(service_account_ui)
    parts = ['<section class="business-list"><h3>业务场景一览</h3>']
    for scenario_id, scenario in SCENARIOS.items():
        learner = learner_course if scenario_id == LEARNING_SCENARIO else None
        # A Mock run can collect a real-only case and skip it. Use the designated evidence source.
        candidates = [case for case in cases[scenario_id] if case['source'] == scenario.source]
        case = min(candidates, key=lambda record: priority[record['status']], default=None)
        if scenario_id == TICKET_SCENARIO:
            case = service_account_ui if service_account_ui and service_account_ui['current'] else None
            evidence = ticket_evidence
        else:
            evidence = _business_evidence(case, scenario_id) if case else {}
        observations = [
            (step_id, step, *describe_actual(step, evidence.get(step_id, {})))
            for step_id, step in scenario.steps.items()
        ]
        verdict, colour, reason = _business_result(case, [match for _, _, _, match in observations])
        if scenario_id == TICKET_SCENARIO:
            if case is None and service_account_ui and service_account_ui['fresh']:
                verdict, colour, reason = '部分验证', 'neutral', '测试站部署提交待核对'
            elif case is None and any(
                check['status'] in ('passed', 'failed', 'broken')
                for checks in ticket_api.values() for check in checks
            ):
                verdict, colour, reason = '部分验证', 'neutral', '本次提交的页面闭环待验证'
            elif case is not None:
                target = False if colour == 'failure' else None
                first_problem = next(((key, step) for key, step, _, match in observations
                                      if match is target), None)
                if first_problem and colour != 'success':
                    key, step = first_problem
                    detail = '本次缺少验证证据'
                    if target is False:
                        outcome = ticket_evidence.get(key, {})
                        detail = UI_FAILURE_REASONS.get(outcome.get('reason'), '')
                        detail = detail or ('执行中断' if outcome.get('outcome') == 'broken' else '断言未通过')
                    reason = f'{key} {step.action} · {detail}'
        if scenario_id in PAGE_GAPS and colour == 'success':
            verdict, colour, reason = '部分验证', 'neutral', PAGE_GAPS[scenario_id]
        summary_attrs = ''
        if learner and not learner['current']:
            # The detailed report retains independent real-site observations, but
            # their verdict cannot replace this deployment's verification outcome.
            summary_attrs = (
                f' data-summary-status="{esc(verdict)}" data-summary-colour="{esc(colour)}"'
                f' data-summary-reason="{esc(reason)}"'
            )
        if learner and colour != 'failure':
            verdict, colour = ('受阻', 'failure') if learner['blocked'] else ('部分验证', 'neutral')
            reason = learner['reason']
        passed = sum(match is True for _, _, _, match in observations)
        kind = _source_kind(scenario.source)
        validation = '本次未验证'
        if case:
            scope = SOURCE_KIND_LABELS.get(kind, scenario.source)
            validation = f'{scope} · {passed}/{len(observations)} 步通过'
        elif scenario_id == TICKET_SCENARIO and service_account_ui and service_account_ui['fresh']:
            validation = '测试站已执行 · 部署版本待核对'
        elif scenario_id == TICKET_SCENARIO and verdict == '部分验证':
            validation = '接口检查 · 页面待验证'
        if learner and learner['current']:
            page_validation = f'测试站学员 · {learner["summary"]}'
            validation = f'{validation} · {page_validation}' if case else page_validation
        if learner:
            checked = learner['summary']
        elif case:
            checked = f'{passed}/{len(observations)} 个断言通过'
        elif scenario_id == TICKET_SCENARIO and service_account_ui and service_account_ui['fresh']:
            completed = sum(step['outcome'] == 'passed' for step in service_account_ui['evidence'].values())
            checked = f'测试站实跑 {completed}/{len(observations)} 步通过'
        else:
            checked = '有接口检查结果' if verdict == '部分验证' else '无本次验证结果'
        if learner:
            observations.extend(learner['steps'])
        else:
            observations.extend(
                ('', step, f'未验证（{source}）', None) for step, source in scenario.planned_steps
            )
        head_bits = []
        if len(scenario.steps) <= 2 and scenario.title:
            head_bits.append(f'说明：{esc(scenario.title)}')
        if scenario.trigger:
            head_bits.append(f'场景入口：{esc(scenario.trigger)}')
        head_line = '<br>'.join(head_bits)
        snapshot = f'{_source_tag(scenario.source, kind)} {esc(scenario.source)}'
        if head_line:
            snapshot += f'<br>{head_line}'
        snapshot += f'<br>{"测试站独立实跑" if learner else "本次验证"} · {esc(checked)}'
        parts.append(
            f'<details class="business-scenario" id="scenario-{scenario_id}"{summary_attrs}>'
            f'<summary><span class="module-name">{esc(scenario.module)}</span>'
            f'<strong>{esc(scenario.flow_title or scenario.title)}</strong>'
            f'<span class="business-status {colour}">{verdict}</span>'
            f'<span class="coverage">{esc(validation)}</span>'
            f'<span class="business-snapshot">{snapshot}'
            f'{f"<br>卡点 · {esc(reason)}" if reason else ""}</span>'
            '</summary><div class="business-body">'
        )
        if kind == 'mock':
            parts.append('<p class="meta">模拟车道验证 · 结论不计入摘要页</p>')
        elif scenario_id in CONTRACT_ONLY_SCENARIOS:
            parts.append(
                f'<p class="meta">接口契约验证 · {esc(CONTRACT_ONLY_SCENARIOS[scenario_id])}'
                ' · 结论不计入摘要页</p>'
            )
        if case and case.get('provenance'):
            parts.append(f'<p class="meta">{_linked_text(case["provenance"], case.get("run_url", ""))}</p>')
        history = service_account_ui if scenario_id == TICKET_SCENARIO and case is None else None
        if history:
            parts.append(f'<p class="meta">{_linked_text(history["provenance"], history["run_url"])}</p>')
        if learner:
            provenance = learner['provenance']
            if not learner['current']:
                provenance += ' · 独立实跑参考'
            parts.append(f'<p class="meta">{_linked_text(provenance, learner["run_url"])}</p>')
            if learner['readback_link']:
                parts.append(f'<p class="meta">{learner["readback_link"]}</p>')
        notes = scenario_notes.get(scenario_id)
        if isinstance(notes, list):
            for note in notes:
                if isinstance(note, dict) and isinstance(note.get('text'), str) and note['text'].strip():
                    reference = _linked_text('查看依据', note.get('url', ''))
                    link = f' {reference}' if reference.startswith('<a ') else ''
                    parts.append(f'<p class="meta">{esc(note["text"])}{link}</p>')
        observation_heading = '实际结果'
        if history:
            observation_heading = '测试站实际' if history['fresh'] else '历史实际'
        parts.append(
            '<table><thead><tr><th>步骤</th><th>预期结果</th>'
            f'<th>{observation_heading}</th><th>相关测试</th></tr></thead><tbody>'
        )
        for key, step, actual, match in observations:
            if history:
                actual, match = describe_actual(step, history['evidence'].get(key, {}))
            step_color = 'failure' if match is False else ''
            if scenario_id == TICKET_SCENARIO:
                related = ticket_api.get(key, [])
            else:
                related = [case] if case and key else []
            parts.append(
                f'<tr><td><span class="step-role">{esc(step.role)}</span>{esc(step.action)}</td>'
                f'<td>{esc(step.expected)}</td><td class="{step_color}">{esc(actual)}</td>'
                f'<td>{_evidence_links(related)}</td></tr>'
            )
        parts.append('</tbody></table>')
        anchor = case_anchor(case) if case else ''
        if anchor:
            parts.append(
                f'<p><a href="#{anchor}" '
                'onclick="document.getElementById(this.hash.slice(1)).open = true">'
                '查看技术详情</a></p>'
            )
        parts.append('</div></details>')
    parts.append('</section>')
    return '\n'.join(parts)


def clip(text, limit=1800):
    t = text.strip()
    return t if len(t) <= limit else t[:limit] + f'\n…（已截断，原文 {len(t)} 字符）'


def render_att(att):
    """渲染入参/出参/断言三块。"""
    parts = []
    order = [('Request', '入参'), ('Response', '出参'), ('断言信息', '断言')]
    for key, label in order:
        if key in att:
            parts.append(f'<div class="att"><span class="att-label">{label}</span>'
                         f'<pre>{esc(clip(att[key]))}</pre></div>')
    return ''.join(parts)




SUMMARY_STYLE = (
    'body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:0;'
    'padding:28px 20px;color:#1f2328;background:#f6f8fa}'
    '.wrap{max-width:880px;margin:0 auto}h1{font-size:22px;margin:0 0 6px}'
    '.sub{color:#6e7781;font-size:13px;margin-bottom:18px}'
    'table{border-collapse:collapse;width:100%;font-size:14px;background:#fff}'
    'th{background:#f0f3f6;text-align:left;padding:9px 12px;font-size:12px;color:#57606a}'
    'td{padding:10px 12px;border-top:1px solid #eaeef2}'
    '.badge{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}'
    '.table-wrap{overflow-x:auto}.success{background:#e8f5ec;color:#146c2e}.failure{background:#fdeeee;color:#b3261e}'
    '.neutral{background:#fdf6e3;color:#8a6d00}'
    '.flow-steps{margin-top:24px}.flow-steps h2{font-size:18px}'
    '.flow-steps details{background:#fff;border:1px solid #d8dee4;border-radius:8px;margin:8px 0}'
    '.flow-steps summary{padding:12px;cursor:pointer;font-weight:600}'
    '.flow-steps details p{padding:0 12px;color:#57606a;font-size:13px}'
    '.step-role{display:inline-block;margin-right:8px;padding:1px 7px;border-radius:9px;'
    'background:#eef1f4;color:#57606a;font-size:12px;font-weight:400;white-space:nowrap}'
    '.flow-note{color:#6e7781;font-size:12px}'
    '.src-tag{display:inline-block;margin-left:8px;padding:0 6px;border-radius:9px;font-size:11px;'
    'font-weight:400;border:1px solid #d1d9e0;background:#f6f8fa;color:#57606a;white-space:nowrap}'
    '.src-tag.mock{background:#fff8e6;border-color:#e6c98a;color:#8a5b00}'
    '.src-tag.ui{background:#edf4ff;border-color:#b4cdf0;color:#1d4f86}'
    '.flow-source{margin-top:-4px}'
)


_SCENARIO_CARD = re.compile(r'<details class="business-scenario"[\s\S]*?</summary>', re.I)


_OVERDUE_DAG_MODULE = "test_ticket_deadline_notification"
_OVERDUE_OUTBOX_MODULE = "test_ticket_overdue_outbox"
_OVERDUE_TEST_MODULES = {_OVERDUE_DAG_MODULE, _OVERDUE_OUTBOX_MODULE}
_STEP_UNVERIFIED = "本次未验证"
_OVERDUE_FLOW_ID = "overdue-notifications"
_OVERDUE_FLOW_NAME = "超时工单每日通知"
_OVERDUE_FLOW_STEPS = (
    (
        "准备工单",
        "准备一张处理中的工单，设置截止时间、受理人和受理人的上级。在截止前运行扫描。",
        "未到期工单不产生逾期提醒。",
    ),
    (
        "核对首次提醒",
        "将测试时钟推进到截止后第一个小时内，运行整点扫描。",
        "只为受理人安排一条逾期提醒。",
    ),
    (
        "核对后续每日提醒",
        "保持工单未完成，在逾期满 24、48 小时后的首小时内分别运行扫描，并重复执行同一轮。",
        "系统分别为受理人和上级安排一条提醒。同一轮重跑不重复，上级与受理人相同时只安排一条。",
    ),
    (
        "核对工作时间投递",
        "在收件人的工作时间运行投递任务，并用模拟微信回执返回成功。",
        "每人只投递一次。收到成功回执后，该条提醒标记为已发送。",
    ),
    (
        "核对周末顺延",
        "用周末逾期的数据连续扫描两天，再把测试时钟推进到下一工作日的上班时间。",
        "提醒顺延到上班后发送。同一收件人积压到同一时刻的提醒合并为一条。",
    ),
    (
        "核对完结后停止提醒",
        "工单完结后取消尚未发送的提醒，再运行扫描和投递任务。",
        "完结工单不进入逾期扫描，已取消的提醒不再投递。",
    ),
)


def _case_key(module, name, parameters=()):
    return module, name, tuple(sorted(parameters))


_OVERDUE_IN_WINDOW = "test_overdue_window_sends_occurrence_to_each_recipient"
_OVERDUE_DEDUPLICATE = "test_overdue_escalation_deduplicates_recipient"
_OVERDUE_DAILY_DELIVERY = _case_key(
    _OVERDUE_OUTBOX_MODULE, "test_each_workday_delivers_one_reminder_per_recipient",
)
_OVERDUE_STEP_EVIDENCE = (
    (
        (_case_key(_OVERDUE_DAG_MODULE, "test_does_not_schedule_outside_daily_window", (("seconds", "-1"),)),),
        "模拟排程通过 · 截止前扫描没有提交逾期提醒。",
    ),
    (
        (
            _case_key(_OVERDUE_DAG_MODULE, _OVERDUE_IN_WINDOW, (("day", "0"), ("seconds", "0"))),
            _case_key(_OVERDUE_DAG_MODULE, _OVERDUE_IN_WINDOW, (("day", "0"), ("seconds", "3599"))),
            _OVERDUE_DAILY_DELIVERY,
        ),
        "模拟排程通过 · 首次扫描只为受理人排程，测试库生成一条待发记录。",
    ),
    (
        (
            _case_key(_OVERDUE_DAG_MODULE, _OVERDUE_IN_WINDOW, (("day", "1"), ("seconds", "86400"))),
            _case_key(_OVERDUE_DAG_MODULE, _OVERDUE_IN_WINDOW, (("day", "1"), ("seconds", "89999"))),
            _case_key(_OVERDUE_DAG_MODULE, _OVERDUE_IN_WINDOW, (("day", "2"), ("seconds", "172800"))),
            _case_key(_OVERDUE_DAG_MODULE, _OVERDUE_DEDUPLICATE, (("supervisor", "None"),)),
            _case_key(_OVERDUE_DAG_MODULE, _OVERDUE_DEDUPLICATE, (("supervisor", "'test-assignee'"),)),
            _OVERDUE_DAILY_DELIVERY,
        ),
        "模拟排程通过 · 第 1、2 天分别请求通知受理人和上级，同一收件人去重。首日重复排程复用原记录。",
    ),
    (
        (_OVERDUE_DAILY_DELIVERY,),
        "模拟投递通过 · 每人投递一次，模拟微信回执成功后标记已发送。\n真实微信送达本次未验证。",
    ),
    (
        (_case_key(_OVERDUE_OUTBOX_MODULE, "test_weekend_reminders_merge_and_wait_until_working_time"),),
        "模拟顺延通过 · 周末积压提醒合并，下一工作日上班后才触发模拟投递。\n真实微信送达本次未验证。",
    ),
    (
        (
            _case_key(_OVERDUE_DAG_MODULE, "test_fetches_only_active_statuses_across_pages"),
            _case_key(_OVERDUE_OUTBOX_MODULE, "test_cancelled_reminders_are_not_delivered"),
        ),
        "离线验证通过 · 扫描只查询活跃工单，测试库两条提醒取消后未触发模拟投递。",
    ),
)


def _collect_step_evidence(results):
    scenario_outcomes = collections.defaultdict(set)
    overdue_outcomes = collections.defaultdict(set)
    for result in results:
        labels = result_labels(result)
        source = result["source"]
        scenario_id = labels.get(SCENARIO_LABEL)
        scenario = SCENARIOS.get(scenario_id)
        if (scenario and scenario_id != TICKET_SCENARIO and source == scenario.source
                and result["status"] in {"passed", "failed", "broken"}):
            for step_id, evidence in _business_evidence(result, scenario_id).items():
                outcome = evidence.get("outcome")
                if step_id in scenario.steps and isinstance(outcome, str):
                    scenario_outcomes[scenario_id, step_id].add(outcome)

        package = labels.get("package", "").rsplit(".", 1)[-1]
        full_name = result.get("fullName")
        if source != SOURCE_LABELS["quality-infra"] or package not in _OVERDUE_TEST_MODULES:
            continue
        if not isinstance(full_name, str):
            continue
        module, _, name = full_name.partition("#")
        if module.rsplit(".", 1)[-1] != package or not name:
            continue
        raw_parameters = result.get("parameters")
        parameters = tuple(
            (param["name"], param["value"])
            for param in (raw_parameters if isinstance(raw_parameters, list) else ())
            if isinstance(param, dict) and isinstance(param.get("name"), str)
            and isinstance(param.get("value"), str)
        )
        overdue_outcomes[_case_key(package, name, parameters)].add(result["status"])

    return scenario_outcomes, overdue_outcomes


def _scenario_actual_result(step, outcomes, scope, failure_detail=""):
    for outcome, label in (("failed", "未通过"), ("broken", "中断"), ("passed", "通过")):
        if outcome in outcomes:
            actual, _ = describe_actual(step, {"outcome": outcome})
            if outcome == "failed" and failure_detail:
                actual = failure_detail
            return f"{scope}{label} · {actual}"
    return _STEP_UNVERIFIED


def _overdue_actual_results(evidence):
    for required, passed_result in _OVERDUE_STEP_EVIDENCE:
        outcomes = [evidence.get(key, set()) for key in required]
        if any("failed" in outcome for outcome in outcomes):
            yield "离线断言未通过"
        elif any("broken" in outcome for outcome in outcomes):
            yield "离线检查中断"
        elif all("passed" in outcome for outcome in outcomes):
            yield passed_result
        else:
            yield _STEP_UNVERIFIED


def _overdue_notification_row(results):
    selected = (
        result for result in results
        if result["source"] == SOURCE_LABELS["quality-infra"]
        and result_labels(result).get("package", "").rsplit(".", 1)[-1] in _OVERDUE_TEST_MODULES
    )
    counts = count_statuses(selected)
    total = sum(counts.values())
    if counts["failed"] or counts["broken"]:
        status, tone = "受阻", "failure"
    elif counts["passed"]:
        status, tone = "部分验证", "neutral"
    else:
        status, tone = "未验证", "neutral"
    coverage = f"离线规则 · {counts['passed']}/{total} 通过" if total else "本次无专项结果"
    reason = "真实微信送达待验证。"
    if total:
        reason += "排程失败时，调度可能误记为成功。"
    if counts["failed"] or counts["broken"]:
        reason = "有专项用例失败或中断。" + reason
    return "系统业务", _OVERDUE_FLOW_NAME, status, tone, coverage, reason, _OVERDUE_FLOW_ID


def _ticket_flow_summary_row(evidence, flow_id, title, steps):
    module = SCENARIOS[TICKET_SCENARIO].module
    if evidence is None:
        return (
            module, title, "未验证", "neutral",
            "测试站页面 · 本次未验证", "本次无对应版本的实跑证据。", flow_id,
        )
    status, tone, reason = "未验证", "neutral", "本次未取得步骤证据。"
    passed = sum(result.outcome == "passed" for result in evidence.steps.values())
    for index, (key, step) in enumerate(steps.items(), 1):
        result = evidence.steps.get(key)
        if result is not None and result.outcome != "passed":
            status, tone = "受阻", "failure"
            detail = result.reason or ("执行中断" if result.outcome == "broken" else "断言未通过")
            reason = f"S{index:02d} {step.action} · {detail}"
            if result.http_status is not None and result.http_status >= 400:
                detail = f"（{result.reason}）" if result.reason else ""
                reason = f"S{index:02d} {step.action}返回 HTTP {result.http_status}{detail}。"
            break
    else:
        if evidence.cleanup == "failed":
            status, tone, reason = "受阻", "failure", "测试工单清理未确认。"
        elif flow_id == TICKET_TRANSFER_ID and (
            evidence.temporary_actor == "unconfirmed" or passed == len(steps) and evidence.temporary_actor != "disabled"
        ):
            status, tone, reason = "受阻", "failure", "临时转派账号停用未确认。"
        elif passed == len(steps):
            status, tone, reason = "通过", "success", ""
        elif passed:
            status, tone, reason = "部分验证", "neutral", "后续步骤本次未验证。"
    coverage = f"测试站页面 · {passed}/{len(steps)} 步通过"
    return module, title, status, tone, coverage, reason, flow_id


def _ticket_flow_actual(step, result, *, show_http=False):
    if result is None:
        return _STEP_UNVERIFIED
    if result.outcome == "passed":
        http = f" · HTTP {result.http_status}" if show_http and result.http_status is not None else ""
        actual = f"通过 · {result.detail or step.expected}{http}"
    elif result.http_status is not None and result.http_status >= 400:
        detail = f" · {result.reason}" if result.reason else ""
        actual = f"未通过 · HTTP {result.http_status}{detail}"
    else:
        actual = result.reason or ("执行中断" if result.outcome == "broken" else "断言未通过")
    if result.outcome != "passed" and result.detail:
        actual += f" · {result.detail}"
    return actual


def _summary_rows(
    html_text: str, results=None, *, ticket_return_evidence=None, ticket_transfer_evidence=None,
    show_ticket_transfer=False, ticket_rework_evidence=None, show_ticket_rework=False,
):
    cards = _SCENARIO_CARD.findall(html_text)
    for block in cards:
        scenario_id = re.match(r'<details\b[^>]*\bid="scenario-([a-z0-9-]+)"', block)
        module = re.search(r'<span class="module-name">([\s\S]*?)</span>', block)
        flow = re.search(r"<strong>([\s\S]*?)</strong>", block)
        status = re.search(r'class="business-status ([a-z]+)">([\s\S]*?)</span>', block)
        coverage = re.search(r'class="coverage">([\s\S]*?)</span>', block)
        reason = re.search(r'卡点 · ([\s\S]*?)</span>', block)
        flow_id = scenario_id.group(1) if scenario_id else ''
        if module and flow and status and not _summary_excluded(flow_id):
            opening = block.split('>', 1)[0]
            overrides = dict(re.findall(r' data-summary-(status|colour|reason)="([^"]*)"', opening))
            yield (
                html.unescape(module.group(1)).strip(),
                html.unescape(flow.group(1)).strip(),
                html.unescape(overrides.get('status', status.group(2))).strip(),
                overrides.get('colour', status.group(1)),
                html.unescape(coverage.group(1)).strip() if coverage else '—',
                html.unescape(overrides.get('reason', reason.group(1) if reason else '')).strip(),
                flow_id,
            )
    if results is not None:
        yield _overdue_notification_row(results)
    if cards or results is not None or ticket_return_evidence is not None:
        yield _ticket_flow_summary_row(
            ticket_return_evidence, TICKET_RETURN_ID, TICKET_RETURN_FLOW, ticket_return_steps(ticket_return_evidence),
        )
    if show_ticket_transfer or ticket_transfer_evidence is not None:
        yield _ticket_flow_summary_row(
            ticket_transfer_evidence, TICKET_TRANSFER_ID, TICKET_TRANSFER_TITLE, TICKET_TRANSFER_STEPS,
        )
    if show_ticket_rework or ticket_rework_evidence is not None:
        yield _ticket_flow_summary_row(
            ticket_rework_evidence, TICKET_REWORK_ID, TICKET_REWORK_TITLE, TICKET_REWORK_STEPS,
        )


def _order_summary_rows(rows):
    modules = collections.defaultdict(list)
    for row in rows:
        modules[row[0]].append(row)
    order = sorted(modules, key=lambda module: SUMMARY_MODULE_ORDER.get(module, len(SUMMARY_MODULE_ORDER)))
    return [row for module in order for row in modules[module]]


def _summary_flow_card(
    flow_id, title, steps, *, source_badge="", notes="", case_id="", evidence_links=None,
):
    rows = []
    for number, (step_html, expected, actual) in enumerate(steps, 1):
        step_number = f"S{number:02d}" if case_id else str(number)
        evidence = (evidence_links or {}).get(number, "")
        rows.append(
            f'<tr><th scope="row">{step_number}. {step_html}</th>'
            f"<td>{esc(expected)}</td><td>{'<br>'.join(esc(line) for line in actual.splitlines())}{evidence}</td></tr>"
        )
    case_note = f'<p class="flow-source">用例编号 · {esc(case_id)}</p>' if case_id else ""
    return (
        f'<details id="{esc(flow_id)}"><summary>{esc(title)}（{len(steps)} 步）'
        f'{source_badge}</summary>'
        f'{case_note}{notes}<div class="table-wrap"><table><thead>'
        '<tr><th>步骤</th><th>预期结果</th><th>本次结果</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div></details>"
    )


def _module_entry_card(evidence):
    checks, missing = module_entry_results(evidence)
    artifact_url = module_entry_screenshot_url(evidence)
    steps, screenshots = [], {}
    for number, (role, step) in enumerate(checks, 1):
        outcome = step.get("outcome", "unverified")
        actual = {
            "passed": "通过", "failed": "未通过", "broken": "执行中断",
        }.get(outcome, "本次未验证")
        if step.get("actual"):
            actual += f" · {step['actual']}"
        steps.append((f'<span class="step-role">{esc(role)}</span>{esc(step["action"])}', step["expected"], actual))
        if outcome in {"failed", "broken"} and step.get("screenshots") and artifact_url:
            names = "、".join(pathlib.PurePosixPath(shot["path"]).name for shot in step["screenshots"])
            screenshots[number] = f'<br>{_linked_text("下载失败截图", artifact_url)}<br><small>{esc(names)}</small>'
    notes = f'<p class="flow-note">本次无结果角色 · {esc("、".join(missing))}</p>' if missing else ""
    return _summary_flow_card(
        f"flow-{MODULE_ENTRY_ID}", MODULE_ENTRY_TITLE, steps, notes=notes, evidence_links=screenshots,
    )


def _ticket_flow_steps(definitions, evidence, *, show_http=False):
    outcomes = evidence.steps if evidence else {}
    return [
        (
            f'<span class="step-role">{esc(step.role)}</span>{esc(step.action)}',
            step.expected, _ticket_flow_actual(step, outcomes.get(key), show_http=show_http),
        )
        for key, step in definitions.items()
    ]


def _ticket_return_screenshot_links(evidence, local_screenshots=None):
    if not evidence:
        return {}
    local_screenshots = local_screenshots or {}
    links = {}
    for number, key in enumerate(ticket_return_steps(evidence), 1):
        step = evidence.steps.get(key)
        if not step or not step.screenshots:
            continue
        rows = []
        missing = []
        for name in step.screenshots:
            if name in local_screenshots:
                path = quote(local_screenshots[name])
                rows.append(f'<a href="{esc(path)}">查看截图 · {esc(name)}</a>')
            else:
                missing.append(name)
        if missing and evidence.screenshot_artifact_url:
            label = "下载步骤截图" if step.outcome == "passed" else "下载失败截图"
            rows.append(_linked_text(label, evidence.screenshot_artifact_url))
            rows.append(f'<small>{esc("、".join(missing))}</small>')
        if rows:
            links[number] = '<br>' + '<br>'.join(rows)
    return links


def _local_return_screenshot_paths(evidence_path, evidence, report_path):
    if not evidence_path or not evidence:
        return {}
    directory = report_path.parent.resolve()
    result = {}
    for name, image in ticket_return_screenshot_files(evidence_path, evidence).items():
        try:
            result[name] = image.resolve().relative_to(directory).as_posix()
        except ValueError:
            continue
    return result


def _ticket_flow_notes(
    evidence=None, *, report_deployment="", verified_deployment="", ticket_flow=True,
    uses_temporary_actor=False,
):
    if evidence:
        run_link = _linked_text(f"UI 实跑 #{evidence.run_id}", evidence.run_url)
        version = f"{esc(evidence.deployment_commit[:12])} · {run_link}"
    elif verified_deployment:
        version = esc(verified_deployment[:12])
    elif report_deployment:
        version = f"{esc(report_deployment[:12])}（报告关联）"
    else:
        version = "未核对"

    ticket = before_cleanup = cleanup = "未记录" if ticket_flow else "不适用"
    if evidence:
        if evidence.ticket_id is not None:
            ticket = f"#{evidence.ticket_id}"
        elif evidence.cleanup == "not_created":
            ticket = "未创建"
        if evidence.status_before_cleanup:
            before_cleanup = evidence.status_before_cleanup
        elif evidence.cleanup in ("not_needed", "not_created"):
            before_cleanup = "不适用"
        if evidence.cleanup:
            cleanup = CLEANUP_RESULTS[evidence.cleanup]
    actor = "不适用"
    if uses_temporary_actor:
        actor = TEMPORARY_ACTOR_RESULTS.get(getattr(evidence, "temporary_actor", ""), "未记录")

    return (
        f'<p class="flow-source">测试站版本 · {version}</p>'
        f'<p class="flow-note">测试工单 {esc(ticket)}</p>'
        f'<p class="flow-note">清理前回查 · {esc(before_cleanup)}</p>'
        f'<p class="flow-note">测试数据清理 · {esc(cleanup)}</p>'
        f'<p class="flow-note">临时普通账号 · {esc(actor)}</p>'
    )


def _render_summary_flows(
    rows, results, service_account_ui, ticket_return_evidence=None, learner_course=None,
    ticket_transfer_evidence=None, ticket_rework_evidence=None, *, deployment_commit="", local_return_screenshots=None,
):
    """Render public, allowlisted outcomes from this run alongside the step definitions."""
    scenario_evidence, overdue_evidence = _collect_step_evidence(results or ())
    ticket_evidence = _current_ticket_evidence(service_account_ui)
    for key, evidence in ticket_evidence.items():
        scenario_evidence[TICKET_SCENARIO, key].add(evidence['outcome'])
    flows = []
    ticket_flows = {
        TICKET_SCENARIO: service_account_ui.get('ticket_trace') if service_account_ui else None,
        TICKET_RETURN_ID: ticket_return_evidence,
        TICKET_TRANSFER_ID: ticket_transfer_evidence,
        TICKET_REWORK_ID: ticket_rework_evidence,
    }
    for module, _, _, _, _, _, scenario_id in rows:
        scenario = SCENARIOS.get(scenario_id)
        if _summary_excluded(scenario_id):
            continue
        trigger = ""
        source_badge = ""
        verified_deployment = ""
        if scenario:
            kind = _source_kind(scenario.source)
            scope = {
                'mock': '模拟接口',
                'contract': '接口契约',
                'rules': '后台规则',
                'ui': '测试站页面',
            }.get(kind, '')
            source_badge = _source_tag(scenario.source, kind)
            steps = [
                (
                    f'<span class="step-role">{esc(step.role)}</span>{esc(step.action)}',
                    step.expected,
                    _scenario_actual_result(
                        step, scenario_evidence.get((scenario_id, key), set()), scope,
                        UI_FAILURE_REASONS.get(ticket_evidence.get(key, {}).get('reason'), '')
                        if scenario_id == TICKET_SCENARIO else '',
                    ),
                )
                for key, step in scenario.steps.items()
            ]
            learner = (
                learner_course if scenario_id == LEARNING_SCENARIO
                and learner_course and learner_course['current'] else None
            )
            if learner:
                for _, step, actual, outcome in learner['steps']:
                    if outcome is None:
                        actual = _STEP_UNVERIFIED
                    else:
                        prefix = '测试站页面通过' if outcome else '测试站页面未通过'
                        actual = f'{prefix} · {actual}'
                    steps.append((
                        f'<span class="step-role">{esc(step.role)}</span>{esc(step.action)}',
                        step.expected, actual,
                    ))
            else:
                steps.extend(
                    (
                        f'<span class="step-role">{esc(step.role)}</span>{esc(step.action)}',
                        step.expected, _STEP_UNVERIFIED,
                    )
                    for step, _ in scenario.planned_steps
                )
            if scenario.trigger:
                trigger = f"<p>场景入口 · {esc(scenario.trigger)}</p>"
            trigger += f'<p class="flow-source">来源 · {esc(scenario.source)}</p>'
            if scenario_id == TICKET_SCENARIO and ticket_evidence:
                trigger += '<p class="flow-source">本次验证 · 测试站页面实跑</p>'
            if learner:
                verified_deployment = learner.get('deployment_commit', '')
                run_link = _linked_text('查看本次学员页面实跑', learner['run_url'])
                trigger += f'<p class="flow-source">本次验证 · {run_link}</p>'
        elif scenario_id in (TICKET_RETURN_ID, TICKET_TRANSFER_ID, TICKET_REWORK_ID):
            module, definitions, evidence = {
                TICKET_RETURN_ID: (TICKET_RETURN_FLOW, ticket_return_steps(ticket_return_evidence), ticket_return_evidence),
                TICKET_TRANSFER_ID: (TICKET_TRANSFER_TITLE, TICKET_TRANSFER_STEPS, ticket_transfer_evidence),
                TICKET_REWORK_ID: (TICKET_REWORK_TITLE, TICKET_REWORK_STEPS, ticket_rework_evidence),
            }[scenario_id]
            source = SOURCE_LABELS["service-account-ui"]
            source_badge = _source_tag(source, _source_kind(source))
            trigger = f'<p class="flow-source">来源 · {esc(source)}</p>'
            steps = _ticket_flow_steps(definitions, evidence, show_http=scenario_id != TICKET_RETURN_ID)
        elif scenario_id == _OVERDUE_FLOW_ID:
            steps = [
                (
                    f'{esc(name)}<br><span class="flow-note">{esc(description)}</span>',
                    expected, actual,
                )
                for (name, description, expected), actual in zip(
                    _OVERDUE_FLOW_STEPS, _overdue_actual_results(overdue_evidence), strict=True,
                )
            ]
            module = _OVERDUE_FLOW_NAME
        else:
            continue

        trigger += _ticket_flow_notes(
            ticket_flows.get(scenario_id), report_deployment=deployment_commit,
            verified_deployment=verified_deployment, ticket_flow=scenario_id in ticket_flows,
            uses_temporary_actor=scenario_id == TICKET_TRANSFER_ID,
        )
        flows.append(_summary_flow_card(
            f"flow-{scenario_id}", f"{module}测试流程", steps, source_badge=source_badge, notes=trigger,
            case_id=TICKET_RETURN_CASE_ID if scenario_id == TICKET_RETURN_ID else "",
            evidence_links=(
                _ticket_return_screenshot_links(ticket_return_evidence, local_return_screenshots)
                if scenario_id == TICKET_RETURN_ID else None
            ),
        ))

    return flows


def browser_acceptance_log_links(pages, repository, run_id, attempt):
    return actions_step_links(pages, repository, run_id, attempt, _UI_LOG_STEPS)


_S13_BUG_STATUS = {
    "created": "已新建测试 Bug",
    "linked": "已关联已有测试 Bug",
    "failed": "提单失败",
    "unconfirmed": "提单结果未确认",
    "not_confirmed": "未确认同一缺陷",
}
_S13_BUG_REASON = {
    "no_evidence": "没有本次 S13 的失败证据。",
    "invalid_evidence": "失败证据格式有误。",
    "origin_mismatch": "失败证据与本次部署或运行不一致。",
    "no_matching_recheck": "没有取得同版本再次出现相同错误的证据。",
    "wrong_test_target": "提单目标与测试服务号不一致。",
    "missing_credentials": "测试服务号提单账号未配置。",
    "login_failed": "无法登录测试服务号。",
    "lookup_failed": "无法核对测试服务号已有工单。",
    "create_rejected": "测试服务号拒绝创建 Bug。",
    "create_uncertain": "尚未在测试服务号查到创建结果。",
    "recovered": "提交响应未确认，已查回对应工单。",
}
_S13_BUG_SCENARIOS = {
    "lifecycle": "我要摇人",
    "rework": "打回重验",
    "transfer": "转派",
}


def load_s13_bug_result(
    path: pathlib.Path, *, commit: str, deployment_id: str, deployment_run_id: str,
    deployment_run_attempt: str, run_id: str, run_attempt: str,
):
    """Load a test-site filing result linked to this deployment and Gate attempt."""
    identity = {
        "deployment_id": deployment_id,
        "deployment_run_id": deployment_run_id,
        "deployment_run_attempt": deployment_run_attempt,
        "gate_run_id": run_id,
        "gate_run_attempt": run_attempt,
    }
    if not re.fullmatch(r"[a-f0-9]{40}", commit) or any(
        not re.fullmatch(r"[1-9][0-9]*", str(value)) for value in identity.values()
    ):
        return None

    data = read_object(path)
    identity["deployment_commit"] = commit
    if any(str(data.get(key, "")) != str(value) for key, value in identity.items()):
        return None
    status = data.get("status")
    if not isinstance(status, str) or status not in _S13_BUG_STATUS:
        return None
    if status in {"created", "linked"}:
        ticket_id = data.get("ticket_id")
        if type(ticket_id) is not int or ticket_id <= 0:
            return None
    return data


def _render_s13_bug_result(result) -> str:
    if not result:
        return ""
    status = result["status"]
    label = _S13_BUG_STATUS[status]
    ticket = ""
    if status in {"created", "linked"}:
        ticket_id = result["ticket_id"]
        ticket = _linked_text(f"#{ticket_id}", f"https://usp.ep-zl.com/t/app/call/ticket/db_{ticket_id}")
    scenarios = result.get("affected")
    flows = "、".join(
        label for scenario, label in _S13_BUG_SCENARIOS.items()
        if isinstance(scenarios, list) and scenario in scenarios
    )
    reason = result.get("reason")
    detail = _S13_BUG_REASON.get(reason, "") if isinstance(reason, str) else ""
    if flows:
        detail = f"S13 推进到最终解决时返回 HTTP 400。涉及流程 · {flows}。{detail}"
    notes = f'<p class="flow-note">{detail}</p>' if detail else ""
    return (
        '<section class="flow-steps" id="automatic-bug"><h2>自动提单</h2>'
        f'<p>{label}{" · " + ticket if ticket else ""}</p>{notes}</section>'
    )


def business_summary_page(
    html_text: str, *, run_label: str = "", commit: str = "", run_id: str = "",
    run_attempt: str = "", details_url: str = "", details_label: str = "", results=None,
    service_account_ui=None, ticket_return_evidence=None, learner_course=None,
    deployment_run_id: str = "", deployment_run_attempt: str = "",
    ticket_transfer_evidence=None, show_ticket_transfer=False,
    ticket_rework_evidence=None, show_ticket_rework=False, deployment_commit: str = "",
    api_evidence=None, browser_logs=None, s13_bug_result=None, module_entry_evidence=None,
) -> str:
    """Render business verdicts and their short explanations without case payloads."""
    rows = list(_summary_rows(
        html_text, results, ticket_return_evidence=ticket_return_evidence,
        ticket_transfer_evidence=ticket_transfer_evidence,
        show_ticket_transfer=show_ticket_transfer,
        ticket_rework_evidence=ticket_rework_evidence, show_ticket_rework=show_ticket_rework,
    ))
    include_module_entries = bool(deployment_run_id) or module_entry_evidence is not None
    if include_module_entries:
        rows.append(module_entry_summary(module_entry_evidence))
    counts = collections.Counter(row[2] for row in rows)
    rows = _order_summary_rows(rows)
    overall = "未验证"
    if counts["受阻"]:
        overall = "有流程受阻"
    elif rows and counts["通过"] == len(rows):
        overall = "全部通过"
    elif rows and any(status not in {"未验证", "本次未运行"} for status in counts):
        overall = "部分验证"
    api_identity = {
        "run_id": deployment_run_id, "attempt": deployment_run_attempt,
        "commit": deployment_commit or commit,
    }
    api_summary = api_acceptance_totals(api_evidence or {}, **api_identity)
    api_headline = ""
    if deployment_run_id and deployment_run_attempt:
        api_headline = " · 接口自动化 <strong>未验证</strong>"
        incomplete = True
        if api_summary is not None:
            api_counts, missing_suites = api_summary
            api_headline = f" · 接口自动化 <strong>{api_pass_text(api_counts)}</strong>"
            if missing_suites or api_counts["unverified"]:
                api_headline += " · 接口证据不完整"
            incomplete = bool(missing_suites or api_counts["unverified"] or not api_counts["passed"])
            if api_counts["failed"]:
                overall = "有流程受阻 · 有接口用例失败" if counts["受阻"] else "有接口用例失败"
            elif overall == "未验证" and api_counts["passed"]:
                overall = "部分验证"
        if incomplete and overall == "全部通过":
            overall = "部分验证"
    outcomes = " · ".join(f"{status} {count} 条" for status, count in counts.items())
    table = []
    for module, flow, status, tone, coverage, reason, flow_id in rows:
        blocker = esc(reason) or '—'
        if status == '受阻' and reason and re.fullmatch(r'[a-z0-9-]+', flow_id):
            blocker = (
                f'<a href="#flow-{flow_id}" onclick="document.getElementById(this.hash.slice(1)).open = true">'
                f'{blocker}</a>'
            )
            log = (browser_logs or {}).get(flow_id)
            if log:
                blocker += f'<br>{_linked_text("查看日志", log)}'
        table.append(
            f"<tr><td>{esc(module)}</td><td>{esc(flow)}</td>"
            f'<td><span class="badge {tone}">{esc(status)}</span></td>'
            f"<td>{esc(coverage)}</td><td>{blocker}</td></tr>"
        )
    metadata = ''.join(
        f'<meta name="{key}" content="{esc(value)}">'
        for key, value in (
            ("report-commit", commit), ("report-run-id", run_id), ("report-run-attempt", run_attempt),
            ("report-deployment-run-id", deployment_run_id),
            ("report-deployment-run-attempt", deployment_run_attempt),
        )
        if value
    )
    details = (
        f'<p><a href="{esc(details_url)}">{esc(details_label)}</a></p>'
        if details_url else ""
    )
    flows = _render_summary_flows(
        rows, results, service_account_ui, ticket_return_evidence, learner_course, ticket_transfer_evidence,
        ticket_rework_evidence,
        deployment_commit=deployment_commit or (commit if deployment_run_id and deployment_run_attempt else ""),
    )
    if include_module_entries:
        flows.append(_module_entry_card(module_entry_evidence))
    title = '自动化验收报告' if deployment_run_id and deployment_run_attempt else '自动化验收摘要'
    mock_excluded = [s for s in SCENARIOS.values() if _source_kind(s.source) == 'mock']
    contract_excluded = [s for sid, s in SCENARIOS.items() if sid in CONTRACT_ONLY_SCENARIOS]
    note_bits = []
    if mock_excluded:
        note_bits.append('Mock 车道验证：'
                         + '、'.join(esc(s.flow_title or s.title) for s in mock_excluded))
    if contract_excluded:
        note_bits.append('页面暂无入口（接口契约验证）：'
                         + '、'.join(esc(s.flow_title or s.title) for s in contract_excluded))
    excluded_note = (
        '<p class="flow-note">' + '<br>'.join(note_bits)
        + '<br>以上流程不在本页展示，结论见完整报告。</p>'
        if note_bits else ""
    )
    test_flow = (
        f'<section class="flow-steps"><h2>测试流程</h2>{"".join(flows)}{excluded_note}</section>'
        if flows or excluded_note else ""
    )
    api_section = render_api_acceptance(api_evidence or {}, **api_identity)
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'{metadata}<title>{title}</title><style>{SUMMARY_STYLE}{API_ACCEPTANCE_STYLE}</style></head>'
        f'<body><main class="wrap"><h1>{title}</h1>'
        f'<div class="sub">{esc(run_label) or "本次运行"}</div>'
        f'<p>总体结论 <strong>{overall}</strong>{api_headline}</p>'
        f'<p>{esc(outcomes) if outcomes else "无业务验收结果"}</p>'
        '<div class="table-wrap"><table><thead><tr><th scope="col">业务模块</th><th scope="col">功能流程</th>'
        '<th scope="col">结果</th><th scope="col">本次验证</th><th scope="col">卡点</th></tr></thead>'
        f"<tbody>{''.join(table) or '<tr><td colspan=5>无数据</td></tr>'}</tbody></table></div>"
        f"{test_flow}{api_section}{_render_s13_bug_result(s13_bug_result)}{details}</main></body></html>"
    )


def business_summary_markdown(
    html_text: str, *, results=None, service_account_ui=None, ticket_return_evidence=None, learner_course=None,
    ticket_transfer_evidence=None, show_ticket_transfer=False,
    ticket_rework_evidence=None, show_ticket_rework=False, deployment_commit: str = "",
    s13_bug_result=None,
) -> str:
    """Summarise the same business verdicts for the Actions run summary."""
    rows = _order_summary_rows(_summary_rows(
        html_text, results, ticket_return_evidence=ticket_return_evidence,
        ticket_transfer_evidence=ticket_transfer_evidence,
        show_ticket_transfer=show_ticket_transfer,
        ticket_rework_evidence=ticket_rework_evidence, show_ticket_rework=show_ticket_rework,
    ))
    if not rows:
        defect_section = _render_s13_bug_result(s13_bug_result)
        suffix = f"\n{defect_section}\n" if defect_section else ""
        return '### 业务验收摘要\n\n未生成业务场景卡片。\n' + suffix
    lines = [
        '### 业务验收摘要',
        '',
        '| 业务模块 | 主流程 | 结论 | 本次验证 | 卡点 |',
        '| --- | --- | --- | --- | --- |',
    ]
    for module, flow, status, _, coverage, reason, _ in rows:
        lines.append(f'| {module} | {flow} | {status} | {coverage or "—"} | {reason or "—"} |')
    for flow in _render_summary_flows(
        rows, results, service_account_ui, ticket_return_evidence, learner_course, ticket_transfer_evidence,
        ticket_rework_evidence, deployment_commit=deployment_commit,
    ):
        lines.extend(["", flow])
    if s13_bug_result:
        lines.extend(['', _render_s13_bug_result(s13_bug_result)])
    lines += ['', '完整报告：本次运行的 Artifacts → `test-report-business`。']
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description='生成业务视角测试结论报告')
    parser.add_argument('--results', default=str(DEFAULT_RESULTS),
                        help='Allure 结果目录（默认 output/allure-results）')
    parser.add_argument('--summary-out', type=pathlib.Path, default=None,
                        help='输出 markdown 摘要（供 GITHUB_STEP_SUMMARY 使用）')
    parser.add_argument('--summary-html-out', type=pathlib.Path, default=None,
                        help='输出可公开发布的摘要页（不含明细）')
    parser.add_argument('--out', default=str(DEFAULT_OUT),
                        help='输出 HTML 路径（默认 output/test-report-business.html）')
    parser.add_argument('--context', type=pathlib.Path, help='Test Gate 判定与运行信息 JSON')
    parser.add_argument('--deployment-commit', default='', help='本次测试站部署提交')
    parser.add_argument('--api-acceptance-evidence', type=pathlib.Path,
                        help='本次部署接口自动化摘要及逐条结果')
    parser.add_argument('--s13-bug-result', type=pathlib.Path, help='本次测试服务号自动提单结果')
    parser.add_argument('--expect-gate', action='store_true', help='缺失门禁判定时显示未验收')
    parser.add_argument('--service-account-ui-results', type=pathlib.Path,
                        help='独立的服务号测试站实跑证据目录')
    parser.add_argument('--service-account-learner-results', type=pathlib.Path,
                        help='独立的学员答题实跑证据目录')
    parser.add_argument('--service-account-ui-environment', default='',
                        help='当前验收所需的服务号页面测试环境标识')
    parser.add_argument('--ticket-return-evidence', type=pathlib.Path,
                        help='工单退回闭环的测试站证据 JSON')
    parser.add_argument('--ticket-transfer-evidence', type=pathlib.Path,
                        help='转派闭环的本次部署证据 JSON')
    parser.add_argument('--ticket-rework-evidence', type=pathlib.Path,
                        help='本次部署的验收打回工单页面实跑证据')
    parser.add_argument('--show-ticket-rework', action='store_true',
                        help='在部署报告展示验收打回流程')
    parser.add_argument('--module-entry-evidence', type=pathlib.Path, help='本次部署的核心模块入口验收证据')
    parser.add_argument('--show-ticket-transfer', action='store_true',
                        help='展示本次转派闭环，缺少证据时显示未验证')
    args = parser.parse_args(argv)

    root = pathlib.Path(args.results)
    out_path = pathlib.Path(args.out)

    results = load_results(root)
    scenes = collect(root, results=results)
    all_scenes = [s for m in scenes.values() for v in m.values() for s in v]
    grand = len(all_scenes)
    bad = [s for s in all_scenes if s['status'] in ('failed', 'broken')]
    context = read_object(args.context) if args.context else {}
    run = context.get('run')
    commit = run.get('commit', '') if isinstance(run, dict) else run_metadata()['commit']
    deployment_commit = args.deployment_commit if args.deployment_commit == commit else ''
    deployment_run_id = os.getenv("DEPLOYMENT_RUN_ID", "")
    deployment_run_attempt = os.getenv("DEPLOYMENT_RUN_ATTEMPT", "")
    api_evidence = read_object(args.api_acceptance_evidence) if args.api_acceptance_evidence else {}
    s13_bug_result = (
        load_s13_bug_result(
            args.s13_bug_result, commit=deployment_commit, deployment_id=os.getenv("DEPLOYMENT_ID", ""),
            deployment_run_id=deployment_run_id, deployment_run_attempt=deployment_run_attempt,
            run_id=os.getenv("GITHUB_RUN_ID", ""), run_attempt=os.getenv("GITHUB_RUN_ATTEMPT", ""),
        )
        if args.s13_bug_result else None
    )
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    feats = sorted(scenes.keys(), key=lambda k: -sum(len(v) for v in scenes[k].values()))

    p = ['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">',
         '<title>测试结论报告</title><style>',
         API_ACCEPTANCE_STYLE,
         '*{box-sizing:border-box}',
         'body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:0;padding:32px 20px 64px;color:#1f2328;background:#f6f8fa;line-height:1.65}',
         '.wrap{max-width:1040px;margin:0 auto}',
         'h1{font-size:23px;margin:0 0 6px}',
         '.sub{color:#6e7781;font-size:13px;margin-bottom:22px}',
         '.report-overview{border-radius:12px;padding:18px 22px;margin-bottom:26px;'
         'border:1px solid #d1d9e0;background:#fff;overflow-wrap:anywhere}',
         '.report-overview h2{margin:0 0 6px;font-size:17px}.report-overview p{margin:6px 0;font-size:14px}',
         '.gate-suites{margin-top:14px}.source{font-size:11px;color:#57606a}',
         '.business-list{margin:22px 0}.business-list h3{font-size:17px}',
         '.business-scenario{background:#fff;border:1px solid #d1d9e0;border-radius:9px;margin:8px 0}',
         '.business-scenario>summary{cursor:pointer;padding:12px;display:grid;',
         'grid-template-columns:6em minmax(13em,1fr) minmax(6em,auto);gap:8px 10px;align-items:center}',
         '.business-snapshot{grid-column:2/-1;color:#57606a;font-size:13px}',
         '.business-scenario>summary .module-name::before{content:"▸";margin-right:5px}',
         '.business-scenario[open]>summary .module-name::before{content:"▾"}',
         '.business-scenario>summary .source{font-size:12px}',
         '.business-body{padding:0 12px 10px}.module-name,.neutral{color:#57606a}',
          '.step-role{display:inline-block;margin-right:8px;padding:1px 7px;border-radius:9px;background:#f0f3f6;color:#57606a;font-size:12px;font-weight:400;white-space:nowrap}',
         '.business-status{font-weight:600}.success{color:#146c2e}.failure{color:#b3261e}',
         '@media(max-width:700px){.business-scenario>summary{grid-template-columns:5em minmax(0,1fr)}',
         '.business-snapshot{grid-column:1/-1}',
         '.business-body{overflow-x:auto}}',
         '.toc{background:#fff;border:1px solid #e3e8ee;border-radius:10px;padding:6px 20px;font-size:13px;margin:22px 0}',
         '.toc a{display:inline-block;margin:8px 18px 8px 0;color:#0969da;text-decoration:none}',
         'table{border-collapse:collapse;width:100%;background:#fff;border-radius:10px;overflow:hidden;font-size:14px}',
         'th{background:#f0f3f6;text-align:left;padding:10px 14px;font-weight:600;font-size:13px;color:#57606a}',
         'td{padding:11px 14px;border-top:1px solid #eaeef2;vertical-align:top}',
         '.mod{font-weight:600}.mod small{display:block;font-weight:400;color:#6e7781;font-size:12px;margin-top:2px}',
         'section.module{margin-top:34px}',
         'section.module>h3{font-size:17px;margin:0 0 4px}',
         'section.module>h3 span{font-weight:400;font-size:13px;color:#6e7781;margin-left:8px}',
         '.mdesc{font-size:13px;color:#6e7781;margin:0 0 14px}',
         '.story{margin-bottom:16px}',
         '.story>h4{font-size:14px;margin:0 0 8px;color:#24292f}',
         '.story>h4 span{font-weight:400;font-size:12px;color:#6e7781;margin-left:8px}',
         'details.scene{background:#fff;border:1px solid #e3e8ee;border-radius:8px;margin-bottom:6px;overflow:hidden}',
         'details.scene>summary{cursor:pointer;padding:9px 14px;font-size:13px;display:flex;align-items:center;gap:9px;list-style:none}',
         'details.scene>summary::-webkit-details-marker{display:none}',
         'details.scene>summary::before{content:"▸";color:#8b949e;font-size:11px}',
         'details.scene[open]>summary::before{content:"▾"}',
         'details.scene>summary:hover{background:#f6f8fa}',
         '.sname{flex:1}',
         '.tag{font-size:11px;padding:1px 7px;border-radius:10px;font-weight:600;white-space:nowrap}',
         '.tag.ok{background:#e8f5ec;color:#146c2e}.tag.bad{background:#fdeeee;color:#b3261e}',
         '.tag.skip{background:#eef1f4;color:#57606a}',
         '.body{padding:6px 16px 14px 30px;border-top:1px dashed #eaeef2}',
         '.steplist{margin:8px 0 0;padding:0;list-style:none}',
         '.step{margin-bottom:10px}',
         '.step-head{font-size:13px;color:#1f2328;display:flex;align-items:center;gap:8px}',
         '.step-no{display:inline-block;min-width:20px;height:20px;line-height:20px;text-align:center;'
         'background:#eef1f4;border-radius:10px;font-size:11px;color:#57606a}',
         '.step-raw{font-size:11px;color:#8b949e;margin-left:6px}',
         '.st{font-weight:700;font-size:11px}.st.ok{color:#1a7f37}.st.bad{color:#cf222e}.st.skip{color:#8b949e}',
         'details.att{margin:4px 0 0 28px}',
         'details.att>summary{cursor:pointer;font-size:12px;color:#0969da;list-style:none;padding:2px 0}',
         'details.att>summary::-webkit-details-marker{display:none}',
         '.att{margin:6px 0 0 28px}',
         '.att-label{display:inline-block;font-size:11px;font-weight:600;color:#57606a;'
         'background:#f0f3f6;border-radius:4px;padding:1px 7px;margin-bottom:3px}',
         '.att pre{margin:0 0 8px;background:#fbfcfd;border:1px solid #eaeef2;border-radius:6px;'
         'padding:8px 11px;font-size:11.5px;line-height:1.5;overflow:auto;max-height:280px;color:#3d4450}',
         '.err{background:#fdf3f3;border-left:3px solid #cf222e;padding:9px 13px;margin-top:10px;'
         'font-size:12.5px;color:#8b2222;border-radius:4px;white-space:pre-wrap;word-break:break-word}',
         '.coverage{font-size:11px;color:#57606a;border:1px solid #d1d9e0;border-radius:10px;'
         'padding:1px 7px;white-space:nowrap}',
         '.src-tag{display:inline-block;padding:0 6px;border-radius:9px;font-size:11px;'
         'line-height:17px;border:1px solid #d1d9e0;background:#f6f8fa;color:#57606a;white-space:nowrap}',
         '.src-tag.mock{background:#fff8e6;border-color:#e6c98a;color:#8a5b00}',
         '.src-tag.ui{background:#edf4ff;border-color:#b4cdf0;color:#1d4f86}',
         '.meta{font-size:11.5px;color:#8b949e;margin-top:8px}',
         '.note{background:#fff;border-left:3px solid #d0a215;padding:11px 15px;font-size:12.5px;'
         'color:#5c4a12;border-radius:4px;margin-top:18px}',
         '</style></head><body><div class="wrap">']

    p.append('<h1>自动化测试结论报告</h1>')
    api_summary = api_acceptance_totals(
        api_evidence, run_id=deployment_run_id, attempt=deployment_run_attempt, commit=deployment_commit,
    )
    if deployment_run_id and deployment_run_attempt:
        headline = api_pass_text(api_summary[0]) if api_summary is not None else "未验证"
        p.append(f'<p>接口自动化 <strong>{headline}</strong></p>')
    p.append(report_overview(count_statuses(all_scenes), context, expect_gate=args.expect_gate, compact=True))
    ui_run = (
        load_service_account_ui(
            args.service_account_ui_results, commit=commit, environment=args.service_account_ui_environment,
        )
        if args.service_account_ui_results else None
    )
    learner_root = args.service_account_learner_results or args.service_account_ui_results
    learner_course = (
        load_learner_course(learner_root, environment=args.service_account_ui_environment, commit=commit)
        if learner_root else None
    )
    p.append(render_business_scenarios(
        results, service_account_ui=ui_run, learner_course=learner_course,
        scenario_notes=context.get('scenario_notes'),
    ))

    p.append('<div class="toc" style="background:#eef6ff;border-color:#c9defa">'
             '<b>怎么看到「步骤、入参、出参、断言」</b>：'
             '每个模块的第一个场景已默认展开；其余场景点名称即可展开，'
             '每个步骤再点「查看入参 / 出参 / 断言」可看到该次请求的完整报文与断言结果。'
             '</div>')

    p.append('<h3 style="font-size:15px;margin:0 0 10px">技术明细 · 各模块情况</h3>')
    p.append(f'<div class="sub">生成时间 {now} · {len(feats)} 个业务模块</div>')
    p.append('<table><thead><tr><th style="width:26%">业务模块</th><th style="width:11%">场景数</th>'
             '<th style="width:32%">结果分布</th><th>测了什么</th></tr></thead><tbody>')
    for feat in feats:
        counts = count_statuses(s for items in scenes[feat].values() for s in items)
        mtotal = sum(counts.values())
        pos, desc = FEATURE_INFO.get(feat, ('', '该模块的业务流程与接口行为'))
        shown = MODULE_DISPLAY.get(feat, feat)
        p.append(f'<tr><td class="mod">{esc(shown)}<small>{esc(pos)}</small></td>'
                 f'<td>{mtotal}</td><td>{esc(describe_counts(counts))}</td><td>{esc(desc)}</td></tr>')
    p.append('</tbody></table>')

    p.append('<div class="toc">快速跳转：')
    for i, feat in enumerate(feats):
        p.append(f'<a href="#m{i}">{esc(MODULE_DISPLAY.get(feat, feat))}</a>')
    p.append('</div>')

    for i, feat in enumerate(feats):
        pos, desc = FEATURE_INFO.get(feat, ('', ''))
        mtotal = sum(len(v) for v in scenes[feat].values())
        p.append(f'<section class="module" id="m{i}">')
        p.append(f'<h3>{esc(MODULE_DISPLAY.get(feat, feat))}<span>{mtotal} 个场景</span></h3>')
        p.append(f'<p class="mdesc">{esc(desc)}</p>')
        first_of_module = True
        for story, items in sorted(scenes[feat].items(), key=lambda kv: -len(kv[1])):
            label = STORY_LABEL.get(story, story)
            sbad = sum(1 for s in items if s['status'] in ('failed', 'broken'))
            mark = f' · <span style="color:#b3261e">{sbad} 个未通过</span>' if sbad else ''
            p.append(f'<div class="story"><h4>{esc(label)}<span>{len(items)} 个场景{mark}</span></h4>')
            for sc in sorted(items, key=lambda s: (0 if s['status'] in ('failed', 'broken') else 1)):
                is_bad = sc['status'] in ('failed', 'broken')
                tag_cls = 'bad' if is_bad else ('skip' if sc['status'] in ('skipped', 'unknown') else 'ok')
                auto_open = is_bad or first_of_module
                first_of_module = False
                source = f'<span class="source">{esc(sc["source"])}</span>' if sc["source"] else ''
                anchor = f' id="{sc["anchor"]}"' if sc["anchor"] else ''
                p.append(f'<details class="scene"{anchor}{" open" if auto_open else ""}>')
                p.append(f'<summary><span class="sname">{esc(sc["title"])}</span>'
                         f'{source}'
                         f'<span class="tag {tag_cls}">{STATUS_CN.get(sc["status"], sc["status"])}</span></summary>')
                p.append('<div class="body">')
                if sc['steps']:
                    p.append('<ul class="steplist">')
                    for idx, st in enumerate(sc['steps'], 1):
                        scls = 'bad' if st['status'] in ('failed', 'broken') else ('ok' if st['status'] == 'passed' else 'skip')
                        icon = '✗' if st['status'] in ('failed', 'broken') else ('✓' if st['status'] == 'passed' else '–')
                        raw = f'<span class="step-raw">{esc(st["raw"])}</span>' if st['raw'] and st['raw'] != st['label'] else ''
                        p.append(f'<li class="step"><div class="step-head">'
                                 f'<span class="step-no">{idx}</span>'
                                 f'<span>{esc(st["label"])}</span>{raw}'
                                 f'<span class="st {scls}">{icon}</span></div>')
                        if st['att']:
                            has_data = any(k in st['att'] for k in ('Request', 'Response', '断言信息'))
                            if has_data:
                                p.append('<details class="att"%s><summary>查看入参 / 出参 / 断言</summary>'
                                         % (' open' if (scls == 'bad' or (auto_open and idx == 1)) else ''))
                                p.append(render_att(st['att']))
                                p.append('</details>')
                        p.append('</li>')
                    p.append('</ul>')
                else:
                    p.append('<div class="meta">仅记录用例执行结果</div>')
                if sc['message']:
                    if is_bad:
                        p.append(f'<div class="err">{esc(sc["message"])}</div>')
                    elif sc['status'] == 'skipped':
                        label = '预期失败（计入跳过）' if 'XFAIL' in sc['message'] else '跳过原因'
                        p.append(f'<div class="meta">{label} · {esc(sc["message"])}</div>')
                if sc["duration"] is not None:
                    elapsed = f'{sc["duration"]} 毫秒' if sc["duration"] else '不足 1 毫秒'
                    p.append(f'<div class="meta">耗时 {elapsed}</div>')
                p.append('</div></details>')
            p.append('</div>')
        p.append('</section>')

    return_evidence = (
        load_ticket_return_evidence(
            args.ticket_return_evidence, commit=commit,
            environment=args.service_account_ui_environment or 'service-account-test',
        )
        if args.ticket_return_evidence else None
    )
    transfer_evidence = (
        load_ticket_transfer_evidence(
            args.ticket_transfer_evidence, commit=commit,
            environment=args.service_account_ui_environment or 'service-account-test',
        )
        if args.ticket_transfer_evidence else None
    )
    rework_evidence = (
        load_ticket_rework_evidence(
            args.ticket_rework_evidence, commit=commit,
            environment=args.service_account_ui_environment or 'service-account-test',
        )
        if args.ticket_rework_evidence else None
    )
    flow_rows = _summary_rows(
        '\n'.join(p), results, ticket_return_evidence=return_evidence,
        ticket_transfer_evidence=transfer_evidence,
        show_ticket_transfer=args.show_ticket_transfer,
        ticket_rework_evidence=rework_evidence, show_ticket_rework=args.show_ticket_rework,
    )
    p.extend(_render_summary_flows(
        _order_summary_rows(flow_rows), results, ui_run, return_evidence, learner_course,
        transfer_evidence, rework_evidence, deployment_commit=deployment_commit,
        local_return_screenshots=_local_return_screenshot_paths(
            args.ticket_return_evidence, return_evidence, out_path,
        ),
    ))
    module_entries = load_module_entry_evidence(
        args.module_entry_evidence, commit=deployment_commit, run_id=os.getenv("GITHUB_RUN_ID", ""),
        attempt=os.getenv("GITHUB_RUN_ATTEMPT", ""),
    ) if args.module_entry_evidence else None
    if args.module_entry_evidence or deployment_run_id:
        p.append(f'<section class="flow-steps">{_module_entry_card(module_entries)}</section>')
    p.append(render_api_acceptance(
        api_evidence, run_id=deployment_run_id, attempt=deployment_run_attempt, commit=deployment_commit,
    ))

    p.append(_render_s13_bug_result(s13_bug_result))

    p.append('<div class="note"><b>怎么看这份报告：</b>每个「场景」= 一次完整的功能验证。'
             '展开场景可看到执行了哪几步（✓ 成功 / ✗ 失败），每步可再展开查看'
             '<b>入参</b>（发了什么请求）、<b>出参</b>（服务端返回什么）、<b>断言</b>（期望值与实际值）。'
             '账号口令、令牌等敏感字段已自动脱敏。</div>')
    p.append('</div></body></html>')

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text('\n'.join(p), encoding='utf-8')
    print(f'written: {out_path} ({out_path.stat().st_size} bytes)')
    print(f'modules={len(feats)} scenes={grand} failed={len(bad)}')

    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(
            business_summary_markdown(
                '\n'.join(p), results=results, service_account_ui=ui_run,
                ticket_return_evidence=return_evidence, learner_course=learner_course,
                ticket_transfer_evidence=transfer_evidence,
                show_ticket_transfer=args.show_ticket_transfer,
                ticket_rework_evidence=rework_evidence, show_ticket_rework=args.show_ticket_rework,
                deployment_commit=deployment_commit, s13_bug_result=s13_bug_result,
            ),
            encoding='utf-8',
        )
        print(f'summary: {args.summary_out}')

    if args.summary_html_out:
        args.summary_html_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_html_out.write_text(
            business_summary_page(
                '\n'.join(p), results=results, service_account_ui=ui_run,
                ticket_return_evidence=return_evidence, learner_course=learner_course,
                ticket_transfer_evidence=transfer_evidence,
                show_ticket_transfer=args.show_ticket_transfer,
                ticket_rework_evidence=rework_evidence, show_ticket_rework=args.show_ticket_rework,
                deployment_commit=deployment_commit,
                deployment_run_id=deployment_run_id, deployment_run_attempt=deployment_run_attempt,
                api_evidence=api_evidence, s13_bug_result=s13_bug_result, module_entry_evidence=module_entries,
            ),
            encoding='utf-8',
        )
        print(f'summary page: {args.summary_html_out}')


if __name__ == '__main__':
    main()
