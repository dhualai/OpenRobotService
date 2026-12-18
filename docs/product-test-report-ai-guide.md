# 给测试 AI：通过个人账号上传 USP / ORS 测试报告

- 更新日期：2026-12-18
- 关联工单：ORS-1443
- 协议版本：1
- 目标页面：后台管理 → USP调度产品 / ORS服务号 → 对应版本 → 自动化测试与通知

> 本文件可单独发给测试人员的本地 AI，不依赖访问项目源码。
> 合并代码不等于部署完成。必须由平台确认**账号登录版接口已部署且报告功能已启用**，再进行真实上传。
> 使用测试人员本人的平台账号登录，不申请专用上传令牌，不使用共享管理员账号。

## 1. 给 AI 的执行要求

请实现“测试完成 → 整理真实结果 → 本人账号登录 → 上传报告 → 校验响应 → 页面核对”。

1. 缺少第2节参数时先列出缺项，只生成本地文件，不猜测地址或版本，不尝试生产环境。
2. 密码由测试人员在本机交互终端隐藏输入；不要让用户发送到聊天，不写入文件、环境变量、代码或日志。
3. 登录返回的普通登录态仅在当前进程内存使用；自动设置请求头，不要求用户手工复制凭据，不提取浏览器会话。
4. 测试开始前固定后台 `version_id`、本轮 `run_id`、计划用例数和开始时间；不要因为跨周或补传修改版本归属。
5. 一条业务用例只统计一次，保留失败、异常、跳过、阻塞、缺失和升级失败；不得为了显示通过修改真实结果。
6. 提交完整一轮结果，不发送逐条进度。超时或网络失败时保持同一账号、版本、`run_id`、JSON 内容和附件字节；不得盲目换号重试。
7. 不修改服务端接口、数据库、权限或部署配置；报告、证据和附件先检查并移除密码、登录凭据及其他敏感内容。
8. 首次联调输出脱敏后的 HTTP 状态、`report_id`、测试状态、统计和上传人，再由测试人员核对页面。

## 2. 先向平台确认这些参数

| 参数 | 说明 |
|---|---|
| 接口就绪 | 平台确认数据库、账号登录版后端、前端、私有附件存储及限流服务已准备好，报告功能已开启 |
| `ORS_REPORT_API_BASE` | 平台提供的真实测试 API 根地址，形如 `https://<实际域名>/t/api`，不是网页地址；不要重复拼接 `/api` |
| 本人账号 | 测试人员自己的平台账号，状态为 active，并有相应产品访问权限；密码由本人输入 |
| `ORS_REPORT_PRODUCT` | ORS服务号为 `ors`；USP调度产品为 `usp` |
| `ORS_REPORT_VERSION_ID` | 第3节目录返回且经负责人确认的后台版本标识；ORS 不手工加 `ors:` 前缀 |
| 测试环境名 | 稳定的 `environment.name`，区分测试环境，用于页面筛选 |

除本机开发外必须使用 HTTPS。下方脚本仅允许 `/t/api` 测试环境或本机 `/api`，默认禁止生产上传。真实地址需要平台提供，本文没有任何可直接使用的账号密码。

## 3. 登录、版本目录及接口

接口路径均相对于 `ORS_REPORT_API_BASE`：

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/auth/login` | JSON 正文包含 `username`、`password`，本人账号登录 |
| GET | `/admin/{product}/test-report-versions` | 获取 `items[].version_id` 和 `current_version_id` |
| POST | `/admin/{product}/versions/{version_id}/test-reports` | 上传完整报告及附件 |
| GET | `/admin/{product}/versions/{version_id}/test-reports` | 查询历史，可用 `environment`、`target_version`、`status`、`limit`、`cursor` 过滤/翻页 |
| GET | `/admin/{product}/versions/{version_id}/test-reports/{report_id}` | 查询详情 |
| GET | `/admin/{product}/versions/{version_id}/test-reports/{report_id}/artifacts/{artifact_id}` | 下载真实附件 |

登录成功返回 `access_token`、`token_type` 等字段。所有报告和版本目录请求使用 `Authorization: Bearer <本次登录返回的access_token>`；这只是普通账号登录态，不是另配机器令牌。不要使用 `refresh_token`、旧 `orsr_` 凭据或 URL 查询参数鉴权。

`version_id` 是后台版本，`target_version` 是被测软件构建版本，两者不可直接等同。先读取目录，再由负责人确定本轮归属；仅明确要求跟随当前版本时才在测试开始前取一次 `current_version_id`。版本标识作为 URL 路径段时须编码；不存在的版本不能通过报告接口创建。

每次报告操作都会重新检查账号状态和产品访问权限。相同产品权限的人员可以查看报告，不仅限上传人。服务端绑定实际上传人的用户ID、账号、姓名和接收时间，并记录实际上传、重传、查询、查看和下载人员；客户端不得提交身份字段。公开 Release 不代表测试报告公开。

## 4. 整理 manifest.json

以下是**一条用例的协议演示，不是实际运行结果**，不得原样当成真实测试上传。实际计划18条就填18，并上传真实执行的业务用例；不能把门禁16条或多个测试函数当作全部业务用例。

```json
{
  "schema_version": 1,
  "run_id": "ors-example-20261218T090000-round1",
  "title": "示例：单条业务用例回归",
  "target_version": "v1.1.2",
  "environment": {"name": "ors-test"},
  "started_at": "2026-12-18T09:00:00+08:00",
  "finished_at": "2026-12-18T09:01:00+08:00",
  "expected_case_count": 1,
  "upgrade": null,
  "stages": [
    {"stage_id": "regression", "title": "业务回归", "status": "passed", "exit_code": 0}
  ],
  "cases": [
    {
      "case_id": "CASE-001",
      "stage_id": "regression",
      "status": "passed",
      "duration_ms": 3200,
      "evidence": "仅演示结构；实际上传时填真实期望与观测结果",
      "artifact_refs": []
    }
  ],
  "artifacts": []
}
```

### 字段与判断规则

| 字段 | 要求 |
|---|---|
| `schema_version` | 固定整数1；不能自增 |
| `run_id` | 本轮唯一，1—128字符，只含字母、数字、点、下划线、连字符；原样重传时保持不变 |
| `title` / `target_version` | 必填，分别最多200 / 100字符；软件版本保留真实的 `v` 前缀等格式 |
| `environment` | `name` 必填，1—64字符；可选 `container` 最多100字符、`target_url` 最多2048字符 |
| `started_at` / `finished_at` | 真实带时区 ISO 8601 时间，结束不早于开始；不可猜测时间或时区 |
| `expected_case_count` | 计划业务用例数，1—2000；测试失败不能调小计划数 |
| `upgrade` | 必填；本轮不涉及升级为 `null`，涉及升级按下一段填写 |
| `stages` | 1—100个；每项必须有 `stage_id`、`title`、`status`、`exit_code` |
| `cases` | 0—2000个且不能超过计划数；启动/升级失败时允许空数组，仍上传失败阶段 |
| 用例字段 | 必须有 `case_id`、`stage_id`、`status`、`duration_ms`、`evidence`、`artifact_refs` |
| `duration_ms` | 非负整数或 `null`；只有约数而无精确计时时填 `null`，证据保留原始描述 |
| `evidence` | 最多4096字符；用例/阶段ID最多100字符，阶段标题最多200字符 |
| `artifacts` | 必填数组，最多20个；无原件填 `[]`，不能伪造附件 |

用例/阶段状态只能是 `passed`、`failed`、`error`、`skipped`、`blocked`。阶段 `exit_code` 无进程时为 `null`，非零退出码不能标成通过。每个阶段均为必要阶段。用例编号、阶段编号、附件key和文件名在本轮各自唯一，引用必须存在。业务预期是取消或强制完成时，以断言是否符合预期判断，不以任务是否为 FINISHED 判断。

`upgrade` 非空时包含 `required`、`from_version`、`expected_version`、`actual_version`、`status`、`checks`。`expected_version` 必须等于顶层 `target_version`；前后未知版本为 `null`。`status` 只能是 `passed`、`failed`、`error`、`not_required`：`required=true` 不允许 `not_required`，`required=false` 只允许 `not_required`。通过或无需升级时，实际版本必须等于预期且检查项全部通过。`checks` 最多100个，每项含唯一 `check_id`（最多100字符）、`status`（passed/failed/error）、`evidence`（最多4096字符）；升级失败应保留真实证据。

`environment.target_url` 仅用于文字展示，必须为不含账号密码、查询串和fragment的 HTTP(S) 地址。协议拒绝未知字段；不要提交顶层 `status`、`summary`、`duration_ms`、`uploaded_by` 或 `source_id`，总体状态、统计和身份由服务端生成。

### 完整报告与附件

要让页面出现“下载完整报告”，在 `artifacts` 加入下面的清单项，同时提交同名真实文件：

```json
{"key": "full", "filename": "full-report.md", "kind": "full_report"}
```

- 清单项只有 `key`、`filename`、`kind`。key只能含字母、数字、点、下划线、连字符，最多100字符。用例可在 `artifact_refs` 中引用key，每例最多20个。
- `kind` 可为 `full_report`、`stage_report`、`junit`、`evidence`、`log`、`screenshot`。
- 允许 `.md`、`.txt`、`.json`、`.xml`、`.png`、`.jpg`、`.jpeg`、`.pdf`；不允许 HTML、脚本、可执行程序、压缩包。
- 文件名最多200字符，只能是文件名，不能含路径、控制字符或 Windows 非法字符。清单和文件必须一一对应，不能缺少、重复或多传。
- manifest 最大4 MiB；单文件最大30 MiB，附件合计最大100 MiB。
- JUnit/XML 和 Markdown 只是附件，不能代替结构化 `cases`。缺少原件时上传真实结构化结果，页面会显示无原始附件。

## 5. 本人账号登录并上传的可运行脚本

依赖 Python 3.9+ 和 `requests`。将下列代码保存为测试机本地 `upload_test_report.py`，把真实 `manifest.json` 与附件放在同一目录。网络请求为 `multipart/form-data`：`manifest` 是 JSON 字符串，每个真实附件使用重复的 `files` 字段；不要手写 boundary 或整个 Content-Type。

在本机配置以下**非密码**环境变量：

| 变量 | 值 |
|---|---|
| `ORS_REPORT_API_READY` | 仅在平台确认账号登录版已部署后设为 `1` |
| `ORS_REPORT_API_BASE` | 平台提供的测试API地址，不带末尾斜杠 |
| `ORS_REPORT_PRODUCT` | `usp` 或 `ors` |
| `ORS_REPORT_VERSION_ID` | 已确认的后台版本标识 |
| `ORS_REPORT_MANIFEST` | 本机真实 `manifest.json` 的完整路径 |
| `ORS_REPORT_USERNAME` | 可选，本人账号；不填则运行时询问 |

运行 `python upload_test_report.py`，由测试人员本人输入密码。AI不得在无交互环境用可回显输入替代。

```python
import getpass
import json
import os
import warnings
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

if os.environ.get("ORS_REPORT_API_READY") != "1":
    raise SystemExit("平台尚未确认测试报告接口上线，停止上传")

api_base = os.environ["ORS_REPORT_API_BASE"].rstrip("/")
address = urlsplit(api_base)
local_hosts = {"127.0.0.1", "localhost", "::1"}
local_development = address.hostname in local_hosts and address.path == "/api"
test_environment = address.scheme == "https" and address.path == "/t/api"
if address.username or address.password or address.query or address.fragment:
    raise SystemExit("API地址不能包含凭据、查询串或fragment")
if not ((local_development and address.scheme in {"http", "https"}) or test_environment):
    raise SystemExit("示例仅允许测试环境或本机开发，不允许生产上传")

product = os.environ["ORS_REPORT_PRODUCT"]
if product not in {"usp", "ors"}:
    raise SystemExit("product只能是usp或ors")
version_id = os.environ["ORS_REPORT_VERSION_ID"]
manifest_path = Path(os.environ["ORS_REPORT_MANIFEST"]).resolve(strict=True)
artifact_root = manifest_path.parent
manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
manifest_json = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))
endpoint = f"{api_base}/admin/{product}/versions/{quote(version_id, safe='')}/test-reports"

username = os.environ.get("ORS_REPORT_USERNAME") or input("本人平台登录账号: ").strip()
if not username:
    raise SystemExit("登录账号不能为空")
try:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("本人平台登录密码（隐藏输入）: ")
except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
    raise SystemExit("无法安全输入密码或登录已取消，请在本机交互终端运行") from None
try:
    login_response = requests.post(
        f"{api_base}/auth/login",
        json={"username": username, "password": password},
        timeout=(10, 30),
        allow_redirects=False,
    )
except requests.RequestException:
    raise SystemExit("登录网络异常，未上传报告；请检查平台地址后重试") from None
finally:
    password = None
if login_response.status_code != 200:
    raise SystemExit(f"登录未成功，HTTP {login_response.status_code}；由本人核对账号，不输出完整响应")
try:
    login = login_response.json()
    access_token = login["access_token"]
    if not isinstance(access_token, str) or not access_token or login.get("token_type", "").lower() != "bearer":
        raise ValueError
except (ValueError, KeyError, TypeError, AttributeError):
    raise SystemExit("登录响应不符合协议，停止上传") from None
authorization = {"Authorization": f"Bearer {access_token}"}
login = None
login_response = None
access_token = None

with ExitStack() as stack:
    parts = [("manifest", (None, manifest_json, "application/json"))]
    for artifact in manifest["artifacts"]:
        filename = artifact["filename"]
        if filename in {".", ".."} or any(character in filename for character in "/\\:"):
            raise SystemExit("附件清单只允许文件名，不能包含路径")
        artifact_path = (artifact_root / filename).resolve(strict=True)
        if artifact_path.parent != artifact_root or not artifact_path.is_file():
            raise SystemExit("附件必须是manifest同目录内的普通文件")
        opened_file = stack.enter_context(artifact_path.open("rb"))
        parts.append(("files", (filename, opened_file, "application/octet-stream")))
    try:
        response = requests.post(
            endpoint,
            headers=authorization,
            files=parts,
            timeout=(10, 180),
            allow_redirects=False,
        )
    except requests.RequestException:
        raise SystemExit("网络异常，保存未确认；不要修改run_id，按规则重试") from None

if response.status_code not in {200, 201}:
    if response.status_code == 401:
        raise SystemExit("登录已失效；由本人重新登录，用原run_id和内容重传")
    if response.status_code == 403:
        raise SystemExit("当前账号无产品权限或已停用；联系平台配置，不换用他人账号")
    raise SystemExit(f"上传未成功，HTTP {response.status_code}；按接口文档处理，不输出令牌或完整响应")
try:
    saved = response.json()
except ValueError:
    raise SystemExit("响应不是合法JSON，不能认定上传成功") from None
if not saved.get("report_id") or saved.get("run_id") != manifest["run_id"]:
    raise SystemExit("响应缺少报告标识或run_id不匹配，停止并联系平台")
if saved.get("product") != product or saved.get("status") not in {"passed", "failed", "error", "incomplete"}:
    raise SystemExit("响应产品或测试状态不符合协议，停止并联系平台")
print(json.dumps({name: saved[name] for name in ("report_id", "run_id", "status", "summary", "uploaded_by_id", "uploaded_by_username", "uploaded_by_name", "replayed")}, ensure_ascii=False))
```

脚本不自动重试或修改测试结果；登录过期时由本人重新登录。接入现有测试流程时，可在同一进程复用本人的有效登录态。需要读版本目录、详情或下载附件时，同样使用本人请求头，不得从报告中拼接任意外部下载地址。

## 6. 响应、幂等与错误处理

- HTTP `201`：首次保存。HTTP `200` 且 `replayed=true`：同一账号同轮原样重传，未新增重复记录。
- 保存响应包含 `report_id`、`run_id`、`product`、`version_id`、`status`、`summary`、`uploaded_by_id`、`uploaded_by_username`、`uploaded_by_name`、`received_at`、`replayed` 等字段。
- `summary` 包含 `expected`、`total`、`missing`、`passed`、`failed`、`errors`、`skipped`、`blocked`、`pass_rate`；总体 `status` 为 `passed`、`failed`、`error` 或 `incomplete`。
- HTTP 上传成功只表示报告已保存，不代表测试通过。AI必须使用服务端总体状态，不能把201当作全量通过。
- 同一账号、产品、`run_id` 原样重传是幂等操作；改JSON、附件或绑定其他版本返回409。真实重新执行才生成新 `run_id`。不要换账号重试，否则会成为另一人的独立报告。

| HTTP | 处理 |
|---|---|
| 401 | 本人重新登录，用原内容重传；不退回机器令牌 |
| 403 | 账号已停用或无权限，联系平台；不绕过权限 |
| 404 | 检查部署、产品和后台版本目录，不改成版本文档上传接口 |
| 409 | 核对原轮次、内容与版本；不要为绕过冲突随意换 `run_id` |
| 413 | 报告/附件过大；核对接口限制，不删减业务用例来伪造完整结果 |
| 422 | 按错误中的字段路径修正协议；若原报告可能已保存，先查询确认 |
| 429 | 遵守 `Retry-After`，按同一账号/轮次/内容重试 |
| 502/503/504、超时 | 先检查环境是否启用、存储及限流服务；保存结果不确定时原样重试，不当作成功 |

错误正文可能是 `detail.code`、`detail.message`、`detail.fields`，也可能来自网关。只输出脱敏摘要和HTTP状态，不打印完整登录响应、请求头或敏感正文。

## 7. 首次联调验收与交付

1. 平台确认部署、参数和本人权限；本人登录后能读取版本目录。
2. 用真实小规模测试上传：首次201，响应上传人是本人；页面选择相同产品、后台版本和测试环境，点击“刷新报告”看到本轮。
3. 核对用例数、失败/异常/跳过/阻塞/缺失、执行时间、被测版本、上传账号和接收时间；有失败或漏跑不能显示全量通过。
4. 上传真实 `full_report` 附件后，页面可下载，内容与测试机原件一致。
5. 同账号同报告原样重传：200、`replayed=true`、记录数不增加；改内容同轮次：409。
6. 验证无登录、账号停用或撤销产品权限时不能继续操作，不能通过旧凭据或URL绕过。
7. 交付本地上传脚本、真实manifest、脱敏HTTP结果和页面核对结论，不交付密码或登录凭据。

报告服务端持久保存，测试机离线不影响查阅。第一版不推实时进度、不自动发送企微/邮件通知、不支持覆盖或删除历史报告；“版本文档 → 测试文档”不是此接口。页面按测试执行时间选择最近一轮，历史补传不保证替换当前卡片。

## 8. 平台协作边界

本次个人账号登录改动不新增数据表或字段，复用已有 `product_test_reports` 表；已有报告功能正常部署的环境无需为此增加DDL。首次部署报告功能仍需平台按完整文档准备原建表SQL和私有存储配置。

平台应移除旧机器来源配置 `PRODUCT_TEST_REPORT_SOURCES`，测试端不再配置 `ORS_REPORT_TOKEN`，重新发布后端与前端，启用报告功能，并在用户管理中配置测试人员的产品可见性。以上操作由平台负责，AI不得自行执行。原报告没有个人账号归属时保留历史来源，不伪造上传人。

仓库内完整接口及部署说明另见 `docs/product-test-report-api.md`；测试方仅收到本文件也可按以上协议对接。
