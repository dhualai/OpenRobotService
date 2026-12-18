# USP / ORS 自动化测试报告接口对接文档

- 协议版本：`1`
- 编写日期：`2026-12-17`
- 交付更新：`2026-12-18`
- 关联工单：`ORS-1443`
- 对接双方：测试执行程序 / 测试 AI → OpenRobotService 后台管理

> **交付状态：原报告功能代码已合并；本次账号登录改动尚待发布，目标环境的启用及真实联调仍需平台确认。**
> 当前修订改为测试人员个人账号登录；账号登录版需重新发布后才生效。报告上传、查询和下载均检查本人权限，不再支持专用机器令牌。
> 报告功能默认关闭，需要按第12节建表、配置和部署，不能仅凭代码合并判断接口已可用。
> 平台确认后端、数据库、附件存储及页面已部署，并安全交付接入参数后，测试AI才能上传并在页面展示。
> “版本文档 → 测试文档”不是本接口，向它上传文件不会填充此卡片。

## 0. 测试交接：先看这一节

**这份文档可直接转发给测试人员或其本地AI，无需另外提供源码。** 文档包含接口、完整JSON示例、Python上传脚本、错误处理及联调验收标准；真实地址和凭证须由平台另行安全提供，不能从本文示例猜测。

### 0.1 接入前由平台填写并交付

| 交接项 | 测试方需要拿到的内容 |
|---|---|
| 环境已就绪 | 数据表、后端、AI服务、前端、私有附件存储及限流服务已准备好，报告功能已开启 |
| `ORS_REPORT_API_BASE` | 真实测试环境API根地址，包含部署前缀及`/api`，不带末尾斜杠；不是网页地址，也不包含`/admin` |
| 个人登录账号 | 测试人员自己的平台账号，须在职启用且有产品访问权限；密码由本人输入，不交给开发代管 |
| `ORS_REPORT_PRODUCT` | 对接“ORS服务号”填`ors`；对接“USP调度产品”填`usp` |
| `ORS_REPORT_VERSION_ID` | 对应产品版本目录返回、经负责人确认的后台版本标识；不是被测软件版本 |
| 测试环境名称 | 固定的`environment.name`，用于页面筛选不同测试环境 |
| `ORS_REPORT_USERNAME` | 可选，自己的登录名；省略时脚本交互询问，不在环境变量中存储密码 |

上传、查询和下载均使用本人的平台登录身份及现有产品访问权限，不另配机器来源或专用令牌。无需邮箱密码、服务器SSH密码或管理员账号。其他有相同产品权限的人员可以查阅报告，但下载操作记到实际下载人，而非报告上传人。

没有真实地址、可登录的本人账号或上线确认时，本地AI可以先生成报告文件和接入代码，但必须停止网络上传并列出缺少的交接项。本文的第12节供平台部署人员使用，测试程序不要执行建表或修改服务端配置。

### 0.2 最短接入步骤

1. 平台确认部署并安全交付上一节参数。运行环境为Python 3.9+，安装`requests`；已有HTTP客户端也可按相同协议实现。
2. 通过第3节版本目录接口选择对应产品的版本，在测试开始前固定`version_id`、本轮`run_id`、开始时间和计划用例数。
3. 测试完成后，按第5节结构写出UTF-8的`manifest.json`。第6节是根据已提供结果整理的18条用例示例，不得直接当成本次运行结果上传。
4. 将真实附件放在`manifest.json`同目录，填写`artifacts`及用例的`artifact_refs`。需要页面显示“下载完整报告”按钮时，至少提供一个`kind=full_report`的附件，例如Markdown完整报告。
5. 设置第10节环境变量，其中`ORS_REPORT_MANIFEST`为本机`manifest.json`完整路径、`ORS_REPORT_API_READY=1`仅在平台确认后设置；运行第10节Python上传脚本，由本人输入登录账号和密码。脚本仅允许测试环境或本机开发，不保存密码或登录凭据。
6. 保存响应的`report_id`、`run_id`、`status`、`summary`及`replayed`。HTTP 201表示首次保存，HTTP 200且`replayed=true`表示同一报告原样重传；上传成功不等于测试通过。
7. 在平台对应的“USP调度产品”或“ORS服务号”页面选择相同后台版本，在“自动化测试与通知”卡片点击“刷新报告”，按需要筛选测试环境，再查看详情、历史记录和附件。

报告保存在服务端，不依赖测试机保持在线。第一版不是实时进度推送，也不自动发送企微/邮件通知；历史补传按执行时间排序，不一定替换卡片上的最近一轮结果。

### 0.3 可直接发给本地AI的任务说明

```text
请按本文件实现测试结果到OpenRobotService的上传对接，不修改服务端接口。

先确认平台已部署并启用账号登录版接口，取得真实测试API地址、
授权产品、后台version_id和固定environment.name，并由测试人员本人登录。
缺少参数时先列出
缺项，不猜测地址，不索要管理员账号，不尝试向生产环境上传。

把上传接入现有测试结束流程：开始时固定本轮run_id、后台version_id、
started_at和计划业务用例数量；结束后从真实测试结果生成schema_version=1
的manifest.json。失败、异常、跳过、阻塞和缺失都要如实记录，不能只上传通过项。
不要把软件target_version误当成后台version_id，也不要用示例数据冒充实际结果。

按本文发送multipart/form-data：manifest是JSON字符串字段，files是可重复的
文件字段；上传真实附件字节，不上传本机路径。提供kind=full_report附件以便
页面下载完整报告。不手工设置整个请求的Content-Type或boundary。

使用现有/auth/login接口登录；密码由本人安全输入，不交到聊天中，
不放进代码、报告或Git。登录凭据仅在内存使用，不需要另配上传令牌。
不要抓取浏览器存储、借用他人账号或使用管理员凭证。上传人由服务端确定。
按第7节规则重试，网络重传保持相同run_id和内容；真正重新执行测试用新run_id。
HTTP 200/201只表示已保存，测试结论以响应status及summary为准。

交付上传接入代码、环境变量清单、脱敏的联调结果和report_id，并按照第11节
验证页面上传人、附件下载、原样重传及失败报告。遇到401重新由本人登录，
遇到403联系平台配置产品权限，不换用他人凭证绕过权限。
```

## 1. 给测试 AI 的执行要求

1. 从测试框架实际结果生成 `manifest`，不得推测结论、补齐不存在的通过记录或编造耗时。
2. 一次执行生成固定 `run_id`。重传沿用该ID和相同内容；重新运行测试必须生成新ID。
3. 执行开始时固定本轮产品、后台版本及开始时间；上传时不能重新读取当前版本覆盖归属。
4. 只使用平台提供的测试地址，由测试人员以自己的账号登录；密码和登录凭据不打印、不写入仓库、不提交聊天。
5. 上传真实文件字节，不能只传测试机路径。不执行报告中的命令，不访问其中的地址，不转发到未经批准的外部AI服务。
6. 不需要企微邮箱密码、SSH密码或管理员账号。第一版不自动发通知。
7. 本文样例为USP报告：18条业务用例，门禁16条、电梯2条。ORS使用同一协议，但选择 `ors` 并绑定ORS版本。

## 2. 接入参数与鉴权

| 参数 | 内容 | 提供方 |
|---|---|---|
| `api_ready` | 确认本文协议已实现并部署 | 平台开发 |
| `api_base` | 含环境和/api前缀的地址，无末尾斜杠 | 开发/运维 |
| 本人账号 | 平台登录账号，密码由本人安全输入 | 测试人员 |
| `product` | usp或ors，账号具备产品访问权限 | 产品/测试负责人 |
| `version_id` | 后台版本列表实际返回的标识 | 产品/测试负责人 |
| `environment.name` | 稳定的测试环境标识 | 测试负责人 |

域名由平台提供，不要猜测，不要给api_base重复拼接/api：

```text
测试：https://<平台提供域名>/t/api
生产：https://<平台提供域名>/p/api
本地：http://127.0.0.1:<端口>/api
```

### 2.1 使用本人账号登录

```http
POST {api_base}/auth/login
Content-Type: application/json
```

请求正文是`username`和`password`，与现有平台账号密码登录一致。密码只在测试人员认可的本机程序内安全输入，不在本文提供固定示例或要求发送到聊天。

登录成功返回`access_token`、`refresh_token`、`token_type`、`expires_in`及`username`；系统可能将外部账号映射为内部主账号，以服务端身份为准。后续请求由客户端自动带上：

```http
Authorization: Bearer <本次登录返回的access_token>
```

- 这是普通登录态，不是单独申请的上传令牌，不需要测试人员手动复制或配置它；浏览器页面沿用现有登录。
- 账号必须处于`active`状态，并具有现有USP/ORS产品访问权限；用户管理中的产品可见性配置同样生效，每次报告操作重新检查数据库权限。
- 上传身份由服务端绑定用户ID、登录名、姓名和接收时间，不接受客户端声明的`source_id`、`uploaded_by`等身份字段。
- 同一账号可上传、查看和下载本人有权限访问的产品报告；报告不是仅上传人可见。报告上传归属不随查看人或账号改名而改变。
- 成功上传、原样重传、版本目录查询、列表查询、查看详情和下载均写入服务端`AAS.operation`结构化操作日志，含实际操作人的用户ID、账号、姓名、UTC时间及产品/版本/报告/附件标识。不记录密码、登录凭据或报告正文；日志保留期限由平台现有日志配置决定。
- 未登录或登录过期返回401；重新登录后用原`run_id`及内容重传。403表示当前账号无产品权限或已停用，不能通过换用他人账号绕过。
- 报告接口不接受旧`orsr_`机器令牌、`refresh_token`或URL里的`?token=`。刷新凭据仅供现有`POST {api_base}/auth/refresh`使用；示例脚本不保存刷新凭据，过期后重新登录。
- 除本机开发外只用HTTPS。登录凭据不放在URL、报告、附件或日志中，不抓取或导出浏览器登录存储，默认不得上传生产。

## 3. 版本绑定

使用本人登录态读取报告专用版本目录，接口执行与上传相同的账号及产品权限校验；现有后台路由权限不变：

```http
GET {api_base}/admin/usp/test-report-versions
GET {api_base}/admin/ors/test-report-versions
```

返回包含 `items[].version_id` 及 `current_version_id`，客户端忽略其他扩展字段。

- `version_id` 是后台版本标识；`target_version` 是软件构建版本，如v2.11.2，两者不能自动等同。
- 测试任务配置负责人确认的version_id并在开始时固定。只有明确要求跟随当前版本，才在开始前读一次current_version_id。
- 不按上传日期推测归属。样例周一08:39—08:57执行，09:00后补传也不能自动改绑。
- ORS使用列表返回的显示标识，不添加数据库内部 `ors:` 前缀。URL编码路径版本号。
- 版本不存在返回404，不自动创建。平台改版本号后必须通过规范标识及历史别名保留报告关联。

## 4. 接口清单

以下路径均相对于api_base，product仅允许usp或ors。

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/auth/login` | 使用本人账号登录，取得本次登录态 |
| GET | `/admin/{product}/test-report-versions` | 登录后读取可绑定的后台版本 |
| POST | `/admin/{product}/versions/{version_id}/test-reports` | 一次提交一轮完整结果及附件 |
| GET | `/admin/{product}/versions/{version_id}/test-reports` | 分页查询历史摘要 |
| GET | `/admin/{product}/versions/{version_id}/test-reports/{report_id}` | 查询完整详情 |
| GET | `/admin/{product}/versions/{version_id}/test-reports/{report_id}/artifacts/{artifact_id}` | 鉴权下载附件 |

第一版只接收已结束的测试，不上报实时进度，不提供覆盖、修改或删除历史报告的接口。

## 5. 上传协议

### 5.1 请求编码

```http
POST {api_base}/admin/{product}/versions/{version_id}/test-reports
Authorization: Bearer <登录返回的access_token>
Content-Type: multipart/form-data; boundary=<HTTP客户端生成>
```

| 表单字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `manifest` | UTF-8 JSON字符串 | 是 | 一轮测试的结构化结果 |
| `files` | 文件，可重复 | 否 | 与manifest.artifacts一一对应的字节 |

不要手写整个请求的Content-Type或boundary，交给HTTP客户端生成。无附件时也使用同样的multipart编码。

### 5.2 manifest顶层字段

| 字段 | 类型/限制 | 必填 | 说明 |
|---|---|---|---|
| `schema_version` | 整数，固定1 | 是 | 不支持的版本返回422 |
| `run_id` | 字符串，1—128字符 | 是 | 仅字母、数字、点、下划线、连字符 |
| `title` | 字符串，1—200字符 | 是 | 报告标题 |
| `target_version` | 字符串，1—100字符 | 是 | 计划验证的软件版本，不是后台版本 |
| `environment` | 对象 | 是 | 见下方定义 |
| `started_at` / `finished_at` | 带时区的ISO 8601时间 | 是 | 真实起止时间，结束不能早于开始 |
| `expected_case_count` | 整数，1—2000 | 是 | 计划业务用例数，不是测试函数数 |
| `upgrade` | 对象或null | 是 | 升级验证；不在本轮范围填null |
| `stages` | 对象数组，1—100项 | 是 | 阶段ID本轮唯一 |
| `cases` | 对象数组，0—2000项 | 是 | 每条业务用例一项；启动失败可为空 |
| `artifacts` | 对象数组，0—20项 | 是 | 无附件填空数组 |

协议版本1拒绝未定义字段。不要提交自行计算的顶层status、summary、duration_ms、uploaded_by或source_id。

environment定义：

| 字段 | 类型/限制 | 必填 | 说明 |
|---|---|---|---|
| `name` | 字符串，1—64字符 | 是 | 稳定标识，用于区分环境 |
| `container` | 字符串，1—100字符或null | 否 | 不适用可省略 |
| `target_url` | HTTP(S) URL，最多2048字符或null | 否 | 只作内部文字展示，不用于后端抓取；禁止口令、userinfo、查询串及fragment |

时间必须含时区，例如2026-12-14T08:39:09+08:00。下面样例按北京时间解释原报告，仅用于协议示例；客户端必须使用框架记录的真实时区，不能猜测。

### 5.3 升级与阶段

upgrade非null时：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `required` | 布尔值 | 是 | 是否需要升级 |
| `from_version` | 字符串，最多100字符或null | 是 | 升级前实际版本，未知填null |
| `expected_version` | 字符串，1—100字符 | 是 | 必须等于顶层target_version |
| `actual_version` | 字符串，最多100字符或null | 是 | 升级后观测值，未知填null |
| `status` | passed/failed/error/not_required | 是 | 据真实检查给出 |
| `checks` | 检查项数组，最多100项 | 是 | 每项含唯一check_id、status、evidence |

- check_id为1—100字符；检查状态为passed/failed/error；证据最多4096字符。
- required=true不允许not_required；required=false只允许not_required。
- 升级状态为passed或not_required时，实际版本必须等于预期，检查项不能含失败或异常。
- 不自行删去软件版本的v前缀；测试端使用统一格式。不在证据中包含口令、令牌或敏感运维命令。

每个阶段包含：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `stage_id` | 字符串，1—100字符 | 是 | 本轮唯一，如gate、ws004 |
| `title` | 字符串，1—200字符 | 是 | 阶段名称 |
| `status` | passed/failed/error/skipped/blocked | 是 | 执行结果 |
| `exit_code` | 整数或null | 是 | 无子进程时填null |

退出码0不能覆盖用例失败；非零退出码不允许阶段标成passed。第一版各阶段均为必要阶段，跳过或阻塞不能判整轮通过。

### 5.4 用例结果

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `case_id` | 字符串，1—100字符 | 是 | 本轮唯一业务编号，区分大小写 |
| `stage_id` | 字符串 | 是 | 引用已有阶段 |
| `status` | passed/failed/error/skipped/blocked | 是 | 测试断言结果，不是任务状态 |
| `duration_ms` | 非负整数或null | 是 | 无精确记录填null，不编造 |
| `evidence` | 字符串，最多4096字符 | 是 | 实际、期望或失败证据；可为空 |
| `artifact_refs` | 字符串数组，最多20项 | 是 | 引用附件key，无则空数组 |

TASK-003预期取消、TASK-004预期强制完成时，即使任务不是FINISHED，符合预期仍填passed。服务端不从证据文字猜测结论。

同一业务用例即使产生多个JUnit函数、断言或机器人任务，也只计一条，其他细节放证据与附件。

### 5.5 附件

每项包含key、filename、kind：

- key：本轮唯一、1—100字符，仅字母、数字、点、下划线、连字符，供用例引用。
- filename：1—200字符，本请求内唯一；不能含目录、斜杠、反斜杠、冒号、控制字符，也不能是点或双点。
- kind：full_report、stage_report、junit、evidence、log或screenshot。
- 按multipart文件名与清单完全匹配；不允许缺文件、额外文件、重复文件名或悬空引用。
- 允许.md、.txt、.json、.xml、.png、.jpg、.jpeg、.pdf，扩展名大小写不敏感；不收HTML、脚本、可执行文件或压缩包。
- manifest最多4 MiB，最多20附件，单文件最多30 MiB，附件合计最多100 MiB。网关需覆盖104 MiB加multipart开销，服务端仍独立限额。
- 服务端生成存储名称及artifact_id，不采用客户端路径，不返回内部存储地址，不执行文件内容。
- Markdown安全渲染；XML/JSON留存原件，第一版不解析它们覆盖cases统计。
- 无原件时可上传完整结构化结果，但页面如实显示“无原始附件”。

## 6. 完整manifest.json示例

下面包含全部18条用例，不是仅列一条的结构节选。原始附件尚未提供，故示例artifacts为空；它可作为无附件请求的完整JSON。实际对接应追加测试机真实附件。

WS-004、WS-005原报告只有约3.5分钟、2.9分钟，没有精确毫秒，因此duration_ms为null，原始描述保留在证据中。

```json
{
  "schema_version": 1,
  "run_id": "usp-auto-20261214T083909-round1",
  "title": "版本轮询升级与全量用例回归",
  "target_version": "v2.11.2",
  "environment": {"name": "usp-auto-test", "container": "usp_auto_test"},
  "started_at": "2026-12-14T08:39:09+08:00",
  "finished_at": "2026-12-14T08:57:22+08:00",
  "expected_case_count": 18,
  "upgrade": {
    "required": true,
    "from_version": "v2.11.1",
    "expected_version": "v2.11.2",
    "actual_version": "v2.11.2",
    "status": "passed",
    "checks": [
      {"check_id": "version", "status": "passed", "evidence": "实际版本v2.11.2，与期望一致"},
      {"check_id": "services", "status": "passed", "evidence": "非RUNNING服务数量为0"},
      {"check_id": "readiness", "status": "passed", "evidence": "public-key接口返回HTTP 200"}
    ]
  },
  "stages": [
    {"stage_id": "gate", "title": "门禁16条", "status": "passed", "exit_code": 0},
    {"stage_id": "ws004", "title": "WS-004电梯回归", "status": "passed", "exit_code": 0},
    {"stage_id": "ws005", "title": "WS-005电梯回归", "status": "passed", "exit_code": 0}
  ],
  "cases": [
    {"case_id": "Sim-001", "stage_id": "gate", "status": "passed", "duration_ms": 3200, "evidence": "倍速1.0调整为4.0，期望4.0", "artifact_refs": []},
    {"case_id": "TASK-001", "stage_id": "gate", "status": "passed", "duration_ms": 37000, "evidence": "任务25300：FINISHED/TASK_FINISHED；agv-0009", "artifact_refs": []},
    {"case_id": "TASK-002", "stage_id": "gate", "status": "passed", "duration_ms": 27200, "evidence": "任务25301：FINISHED/TASK_FINISHED；agv-0009/XS1152", "artifact_refs": []},
    {"case_id": "TASK-003", "stage_id": "gate", "status": "passed", "duration_ms": 12900, "evidence": "任务25302：PROCESSING/TASK_EXECUTING转为CANCELED/CANCELED，符合取消预期", "artifact_refs": []},
    {"case_id": "TASK-004", "stage_id": "gate", "status": "passed", "duration_ms": 12200, "evidence": "任务25303：PROCESSING/TASK_EXECUTING转为FORCE_FINISH/TASK_EXECUTING，符合强制完成预期", "artifact_refs": []},
    {"case_id": "TASK-005", "stage_id": "gate", "status": "passed", "duration_ms": 31700, "evidence": "源任务25301重新执行生成25304，状态FINISHED/TASK_FINISHED", "artifact_refs": []},
    {"case_id": "TASK-006", "stage_id": "gate", "status": "passed", "duration_ms": 14700, "evidence": "任务A等待分配，优先级10的任务B先执行；车型XCD061", "artifact_refs": []},
    {"case_id": "TASK-007", "stage_id": "gate", "status": "passed", "duration_ms": 2200, "evidence": "模板AA，2节点、2动作", "artifact_refs": []},
    {"case_id": "TASK-008", "stage_id": "gate", "status": "passed", "duration_ms": 33400, "evidence": "任务25308完成；agv-0009；模板AA；2节点", "artifact_refs": []},
    {"case_id": "ROBOT-001", "stage_id": "gate", "status": "passed", "duration_ms": 38400, "evidence": "agv-0007电量38.98%升至92.51%；充电任务25310", "artifact_refs": []},
    {"case_id": "ROBOT-002", "stage_id": "gate", "status": "passed", "duration_ms": 68100, "evidence": "agv-0008电量23.99%升至37.12%；充电任务25312", "artifact_refs": []},
    {"case_id": "TaskFlow-001", "stage_id": "gate", "status": "passed", "duration_ms": 52700, "evidence": "流程1120完成；任务25318完成；CC002/XS1152", "artifact_refs": []},
    {"case_id": "TaskFlow-002", "stage_id": "gate", "status": "passed", "duration_ms": 32500, "evidence": "流程1121完成；任务25320完成；QF-001", "artifact_refs": []},
    {"case_id": "WS-001", "stage_id": "gate", "status": "passed", "duration_ms": 27700, "evidence": "任务25324完成；door-0001外设任务2条，均完成", "artifact_refs": []},
    {"case_id": "WS-002", "stage_id": "gate", "status": "passed", "duration_ms": 78600, "evidence": "任务25326完成；conveyorLine-0001外设任务4条，均完成", "artifact_refs": []},
    {"case_id": "WS-003", "stage_id": "gate", "status": "passed", "duration_ms": 22600, "evidence": "任务25329完成；TrafficLight-0001外设任务2条，均完成", "artifact_refs": []},
    {"case_id": "WS-004", "stage_id": "ws004", "status": "passed", "duration_ms": null, "evidence": "耗时约3.5分钟；CC001流程1122、任务25332完成并到达300159；CC002流程1123、任务25333完成并到达300270；未命中R1/R2/R3失败规则", "artifact_refs": []},
    {"case_id": "WS-005", "stage_id": "ws005", "status": "passed", "duration_ms": null, "evidence": "耗时约2.9分钟；agv-0009流程1124、任务25336完成并到达300159；CC001流程1125、任务25335完成并到达500304；未命中R1/R2/R3失败规则", "artifact_refs": []}
  ],
  "artifacts": []
}
```

Init-001已从本轮模板删除，不放入cases，也不增加跳过数。其他轮次仍要求执行却未执行时，才按真实情况记录skipped或blocked。

上传电梯证据时，例如将artifacts改为以下数组，将WS-004的artifact_refs改为 `["ws004"]`，并上传对应字节。下面是替换用字段片段，不是完整请求：

```json
[
  {"key": "ws004", "filename": "ws004_evidence_W00412140851.json", "kind": "evidence"}
]
```

完整报告、门禁报告、JUnit XML及其他证据同样追加。JUnit必须使用真实本地文件名，不能用截图含省略号的名称。

## 7. 汇总、返回与重试

### 7.1 服务端统计规则

- total等于cases长度；passed、failed、errors、skipped、blocked按业务用例状态计数，五项之和等于total。
- missing等于expected_case_count减total。实际数量大于计划、重复用例、无效阶段或悬空附件引用返回422。
- pass_rate等于passed除以expected_case_count乘100，保留两位小数。分母为计划数，避免只跑16条却显示18条全量通过。
- duration_ms为结束减开始，取整到毫秒，不累加并行用例耗时。样例1093000毫秒，即18分13秒。
- 升级检查不计入业务用例数量。完整性只根据声明的计划数量校验，不代替测试计划审计。

整轮status按顺序确定：

1. 任一升级结果、升级检查、阶段或用例为error：error。
2. 否则任一为failed：failed。
3. 否则有缺失、跳过或阻塞：incomplete。
4. 否则所有计划用例和阶段通过，升级通过、不需要升级或不在范围：passed。

上传成功、退出码0或标题含“通过”都不能代替上述测试结论。

### 7.2 成功返回

首次完整保存返回201 Created；附件未完整保存不能返回成功。

```json
{
  "report_id": "report-example-20261214-083909",
  "product": "usp",
  "version_id": "平台实际绑定的版本标识",
  "run_id": "usp-auto-20261214T083909-round1",
  "title": "版本轮询升级与全量用例回归",
  "target_version": "v2.11.2",
  "environment": {"name": "usp-auto-test", "container": "usp_auto_test"},
  "started_at": "2026-12-14T08:39:09+08:00",
  "finished_at": "2026-12-14T08:57:22+08:00",
  "status": "passed",
  "summary": {
    "expected": 18,
    "total": 18,
    "missing": 0,
    "passed": 18,
    "failed": 0,
    "errors": 0,
    "skipped": 0,
    "blocked": 0,
    "pass_rate": 100.0
  },
  "duration_ms": 1093000,
  "uploaded_by_id": "platform-user-id",
  "uploaded_by_username": "tester-account",
  "uploaded_by_name": "测试人员",
  "replayed": false
}
```

report_id由服务端生成，样例值只示意字段。时间可统一返回UTC，客户端按时间点而非字符串格式比较。响应允许扩展字段。

### 7.3 幂等与重试

- 唯一键语义为稳定的本人用户ID、product、run_id；重新登录、登录凭据刷新、姓名修改不改变报告归属。内部复用`source_id`列保存带账号命名空间的用户ID摘要（固定64字符），与历史程序来源隔离，无需更改表结构。
- 不同账号使用相同`run_id`会分别生成报告，不能重传或覆盖对方的记录。同一轮执行的补传应由原上传账号完成。
- 相同键、规范解析后的版本、manifest及所有附件一致：返回原报告，HTTP 200、replayed=true。
- 相同键但版本归属或内容不同：409，不覆盖历史。
- JSON对象键顺序、multipart边界及文件表单顺序不影响幂等；数组顺序及字段值属于内容。以规范化JSON和逐附件内容哈希比较。
- 并发重传只生成一份报告；确认未提交成功时删除本次已上传的临时对象。数据库提交结果无法确认时保留对象、返回503并记录待核对日志，避免误删已提交报告的附件；运维核对后清理孤立对象。
- 网络中断、读超时或502/503/504可最多重试3次，间隔2、4、8秒；沿用原ID及内容，每次重新打开文件。
- 429遵循Retry-After。400/401/403/404/409/413/415/422不自动重试，先排查原因。
- 已确认内容有误时，用新run_id提交更正后的新记录，不修改旧记录。
- HTTP 200/201只表示已保存；测试是否通过看响应status。

## 8. 查询与页面展示

### 8.1 历史列表

```http
GET {api_base}/admin/{product}/versions/{version_id}/test-reports?limit=20
```

可选参数：environment精确匹配environment.name，target_version精确匹配软件版本，status为整轮状态，limit为1—100（默认20），cursor为服务端不透明游标。

```json
{"items": [], "next_cursor": null, "environments": []}
```

非空items每项包含第7.2节除replayed外的字段，另含upgrade、source_name、uploaded_by_id、uploaded_by_username、uploaded_by_name、received_at、artifact_count、full_report；不含完整用例证据或附件字节。上传账号信息为保存时的服务端快照；`source_name`保留兼容。旧程序报告的用户ID和登录名为null，保留原来源姓名，页面标明未绑定个人账号，不伪造历史归属。`full_report` 为完整报告附件的安全元数据（含artifact_id、filename、kind、size_bytes、sha256、key），未提供时为null。`environments` 是该产品版本的全部环境名称，不随分页及当前筛选缩小，用于环境下拉选项。

- 按started_at、received_at、report_id依次倒序，保持游标稳定。
- 空列表返回200及空items；异常不能伪装成无数据。
- 最近一次按执行时间，不按上传时间，历史补传不能覆盖新报告摘要。
- 多环境提供环境选择并标明软件版本；不能把不同环境、构建结果拼成通过率。

### 8.2 详情

```http
GET {api_base}/admin/{product}/versions/{version_id}/test-reports/{report_id}
```

返回第7.2节除replayed外的字段，增加schema_version、upgrade、stages、cases、artifacts、source_name、uploaded_by_id、uploaded_by_username、uploaded_by_name、received_at。

- 用例沿用上传字段；附件增加artifact_id、size_bytes及sha256，不返回存储路径。
- expected_case_count由summary.expected表达，不重复返回两份计数。
- 详情展示升级校验、阶段、全部业务用例、关键证据和附件；支持失败/异常/跳过/阻塞筛选，上传时间与执行时间分别显示。

### 8.3 附件下载

```http
GET {api_base}/admin/{product}/versions/{version_id}/test-reports/{report_id}/artifacts/{artifact_id}
```

返回二进制文件，Content-Disposition为attachment，设置nosniff与私有缓存。校验产品、版本、报告和附件归属，不接受任意对象路径或外部URL。

### 8.4 页面效果

```text
自动化测试与通知                       环境：usp-auto-test
✅ 最近一轮通过                        被测版本：v2.11.2
计划18 / 通过18 / 失败0 / 异常0 / 跳过0 / 阻塞0 / 缺失0
执行：2026-12-14 08:39—08:57            耗时：18分13秒
升级：v2.11.1 → v2.11.2，成功

[查看详情]  [下载完整报告]  [历史测试记录]
```

无报告显示“暂无测试报告”；失败提供重试；无full_report附件不显示下载完整报告。报告不因Release公开而自动公开；通知第一版不发送并标注未接入。

## 9. 错误返回

新报告接口业务错误通常如下；账号鉴权和产品权限可返回现有字符串detail，客户端必须同时兼容字符串及对象，版本列表保留已有错误结构：

```json
{
  "detail": {
    "code": "RUN_ID_CONFLICT",
    "message": "该run_id已绑定其他内容，请使用新run_id提交新的执行记录",
    "fields": []
  }
}
```

| HTTP | detail.code | 处理 |
|---|---|---|
| 400 | INVALID_MULTIPART | 检查字段、JSON、文件名匹配 |
| 401 | UNAUTHENTICATED或现有登录错误 | 由本人重新登录，保持原run_id和内容，不换用他人账号 |
| 403 | 现有产品权限错误 | 账号未启用或产品访问未授权，联系平台 |
| 404 | VERSION_NOT_FOUND / REPORT_NOT_FOUND / ARTIFACT_NOT_FOUND | 确认环境与归属，不自动创建版本 |
| 409 | RUN_ID_CONFLICT | 核对重传内容，不覆盖 |
| 413 | PAYLOAD_TOO_LARGE | 缩小附件或正文，不静默截断证据 |
| 415 | UNSUPPORTED_FILE_TYPE | 改用允许类型 |
| 422 | VALIDATION_ERROR | 按fields中的path、message修正，不自动重试 |
| 429 | RATE_LIMITED | 按Retry-After等待，保持run_id |
| 503 | FEATURE_DISABLED | 平台尚未开启报告功能，先联系平台，不当作普通网络抖动反复重试 |
| 503 | SCHEMA_NOT_READY | 报告表或唯一约束未就绪，由平台检查部署DDL，测试方不要自行建表 |
| 502/503/504 | STORAGE_UNAVAILABLE / SERVICE_UNAVAILABLE / UPSTREAM_TIMEOUT | 短暂失败，保持原内容重试 |

网关可能返回其他格式，保留HTTP状态并给出脱敏提示，解析失败不能当成功。平台未确认上线时遇到404应停止，不改用文档上传接口。

## 10. Python上传示例

本代码用于账号登录版接口部署后对接，不会创建服务端接口。依赖Python 3.9+与requests；将第6节JSON保存为本机manifest.json，附件放同目录并更新清单。先确认报告无密钥，再将下面代码保存为本机upload_test_report.py并执行。脚本以本人账号交互登录；不要让AI在聊天中索要密码，也不要从浏览器提取登录凭据。

通过测试机安全配置设置环境变量，不在代码、终端日志或Git中暴露真实值：

| 变量 | 值 |
|---|---|
| ORS_REPORT_API_READY | 平台确认上线后才设1 |
| ORS_REPORT_API_BASE | 平台提供的测试api_base |
| ORS_REPORT_USERNAME | 可选，本人平台登录名；不配置时交互输入 |
| ORS_REPORT_PRODUCT | usp或ors |
| ORS_REPORT_VERSION_ID | 负责人确认的后台版本标识 |
| ORS_REPORT_MANIFEST | 本机manifest.json完整路径 |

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

脚本不自动重试，调用方按第7.3节判断，每次重试重新打开同样文件。账号登录只在当前进程使用，不会生成持久化凭证文件；同一进程接入测试流程时可复用本人已获取的登录态，不能硬编码或共享账号密码。脚本不会因测试失败删除报告或擅自重跑；流水线可根据响应status决定自身退出码。

## 11. 联调验收

1. 平台提供真实测试地址、本人账号的产品权限和已有版本；本人登录后可读取版本列表，无需另配专用上传令牌。
2. 提交第6节样例返回201；页面对应产品和版本显示18条通过及18分13秒，不是门禁16条。
3. 上传真实Markdown、JUnit XML及两份电梯证据；可鉴权下载，文件哈希与原件一致。
4. 原样重传返回200、replayed=true，不增记录；同run_id改内容返回409。
5. 一条用例改failed并用新run_id，显示失败；只提交16条则incomplete，不能全量通过。
6. 升级失败且未执行用例时，仍允许保存失败报告，不能因cases为空丢掉升级失败记录。
7. USP/ORS、版本、环境相互隔离；未登录、已停用及无产品权限账号不能上传、查询或下载，权限撤销后原登录态也不能继续操作。
8. 版本改名、周一09:00跨点、历史补传、并发重传，归属与最近一轮结果均正确。
9. 超限、非法类型、附件缺失、非法文件名、网络或存储故障，不产生虚假成功记录。
10. 报告展示本人用户ID、账号、姓名及接收时间；服务端操作日志可追溯实际上传/重传、查询、查看和下载人员。上传身份不能由清单伪造，同一run_id在不同账号下相互隔离；旧报告仍可查看且不伪造人员归属。错误、日志及页面不暴露密码、登录凭据、存储凭据或对象路径。

## 12. 平台部署与账号权限配置

### 12.1 数据库先行

仅新增一张 `product_test_reports` 报告表，不合并或变更USP、ORS已有版本表结构。报告归属通过产品、规范版本及版本历史别名查询，兼容仅保存在旧人员表中的历史版本，查询不补建版本配置行。上传时在已有版本锁内设置现有 `version_meta.configuration_locked` 标记，与报告一同提交，避免已有报告的日历版本被当作空占位清理或被其他版本覆盖；人工修改该版本号仍保留历史关联。

1. 在目标测试库备份后，由运维通过已有安全连接执行 `backend/scripts/create_product_test_reports.sql`；测试程序不持有DDL权限。
2. SQL包含全部列、唯一约束 `uq_product_test_report_run(source_id, product, run_id)` 及版本时间索引；无DROP、回填或旧表修改。`IF NOT EXISTS` 不会修复已有同名异构表，已有表须单独核对结构。
3. 不依赖Alembic或启动自动建表。功能开启后会只读检查字段及唯一约束，缺失返回503、`SCHEMA_NOT_READY`，不在线执行DDL。
4. 使用支持JSON的MySQL；`payload` 最大4 MiB，数据库 `max_allowed_packet` 应留有序列化余量（建议至少16 MiB），并核对连接代理限制。

### 12.2 测试人员个人账号

1. 由测试人员使用自己的平台账号，在用户管理中确认状态为`active`，按现有规则配置产品访问权限；不要共享管理员账号或代管测试人员密码。
2. 本版本沿用现有产品可见性：USP和ORS共用现有产品访问校验，不新增每产品的独立角色或机器scope。拥有产品访问权即可使用报告上传、查询和下载；没有该权限则统一拒绝。
3. 报告用户ID及登录名快照保存在既有`payload` JSON，姓名复用`source_name`列；新账号来源键是固定64字符摘要，唯一约束及既有DDL保持不变。本次无需加列、建新表、回填旧数据或执行Alembic。
4. 旧程序上传的报告保留，人员ID和账号返回null，页面说明历史未绑定个人账号。不从历史来源名称猜测上传人，也不把旧报告归属到后来查看它的人。
5. 删除旧`PRODUCT_TEST_REPORT_SOURCES`部署配置及测试机的`ORS_REPORT_TOKEN`配置；旧机器令牌不再授权访问报告接口，原离线凭证配置脚本已移除。无需生成或分发新专用令牌。
6. 操作记录写入现有`AAS.operation`日志通道，平台应按现有方案收集、保护和保留日志；当前没有新增操作历史表或页面查询日志接口。

### 12.3 服务配置与发布顺序

| 服务端配置 | 默认值 | 要求 |
|---|---|---|
| `PRODUCT_TEST_REPORTS_ENABLED` | `false` | 完成DDL及存储配置后设为true |
| `PRODUCT_TEST_REPORT_RATE_LIMIT` | `10` | 每用户每分钟上传次数（两个产品合计）；0仅供隔离测试/开发关闭限流 |

1. 先执行DDL，再发布后端、AI服务及前端；初次发布保持功能关闭，确认新代码正常启动。AI服务同样增加了保留前缀的读取、落盘和预签名隔离，不能只更新前端。
2. 核对现有Redis限流连接，生产限流不可关闭。Redis无法计数时拒绝上传并返回503；超过次数返回429及Retry-After。
3. 原始附件写入现有MinIO `COMMENT_BUCKET` 的 `product-test-reports/` 前缀，存储随机键独立于对外附件ID；通用附件代理、预签名及图片内联入口拒绝该保留前缀，防止绕过产品鉴权。确认桶为私有、服务账号有该前缀的读写删除权限，备份同时覆盖数据库及对象。禁止给报告前缀设置匿名读或自动到期删除策略。
4. 网关需保留Authorization，允许multipart请求并配置超时、请求体上限。清单4 MiB、附件单个30 MiB、合计100 MiB、最多20个；网关上限建议至少106 MiB，不能仅修改前端配置。
5. 配好测试人员账号权限，开启开关并重启/滚动更新服务。在测试环境先按第11节做本人登录、真实上传、下载和幂等验收，再交付实际api_base、产品及version_id；密码由本人掌握。
6. 页面及接口均使用已有账号登录和产品可见性；本次必须同时发布后端及前端并更新测试脚本，不能继续调用旧机器令牌流程。报告不因Release公开而公开，附件只能鉴权下载。

### 12.4 回退与运维

- 快速停用：设置 `PRODUCT_TEST_REPORTS_ENABLED=false` 并重启；接口返回明确503，已有报告与附件保留。应用回退不DROP新表、不删除对象，无不可逆数据迁移。
- 关注上传限流、存储错误、未确认提交及孤立对象清理日志。对象存储与数据库不是同一事务，异常中断留下的孤立对象需核对数据库引用后人工清理，不得按文件年龄直接删报告附件。
- 第一版不含自动通知、AI判定、邮件读取、公开报告链接、Allure/HTML托管、失败自动创建Bug单；通知明确显示“暂未接入”。
- 代码合并和本文交付不代表目标环境已经完成DDL、发布或真实报告上传。平台确认上线并交付参数前，只做本地manifest生成及校验，不向猜测的生产地址发送结果。
