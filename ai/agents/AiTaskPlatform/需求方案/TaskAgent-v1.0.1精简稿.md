# AI任务Agent平台

## 总体架构

<svg viewBox="0 0 720 350" width="100%" style="max-width:720px;height:auto;display:block" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="工单参与、排查运行与领域能力">
  <g font-family="system-ui,sans-serif" font-size="14" text-anchor="middle" fill="#1f2328">
    <rect x="128" y="10" width="464" height="43" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
    <text x="360" y="37">工单入口　@U老师 · 帮我分析 · AI Summary</text>
    <rect x="128" y="76" width="464" height="50" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
    <text x="360" y="98">工单参与</text>
    <text x="360" y="116" font-size="12">介入决策 · 工单状态 · 回复归档</text>
    <rect x="128" y="150" width="464" height="50" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
    <text x="360" y="172">共享排查运行</text>
    <text x="360" y="190" font-size="12">大领域路由 · 增量输入 · 独立预算与取消</text>
    <rect x="35" y="230" width="308" height="50" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
    <text x="189" y="251">调度排查</text>
    <text x="189" y="269" font-size="12">域内问题 · 日志 · 版本手册 · 可选 SSH</text>
    <rect x="377" y="230" width="308" height="50" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
    <text x="531" y="251">摇人吧等其他领域</text>
    <text x="531" y="269" font-size="12">领域专用信息、证据与工具</text>
    <rect x="128" y="304" width="464" height="34" rx="8" fill="#f6f8fa" stroke="#afb8c1"></rect>
    <text x="360" y="326">共享证据约定 · 真实工单回放与抽检</text>
  </g>
  <g fill="none" stroke="#656d76" stroke-width="1.5">
    <path d="M360 53v23m-5-5 5 5 5-5M360 126v24m-5-5 5 5 5-5"></path>
    <path d="M360 200v14H189v16m-5-5 5 5 5-5M360 214h171v16m-5-5 5 5 5-5"></path>
    <path d="M189 280v24M531 280v24" stroke-dasharray="4 3"></path>
  </g>
</svg>

Task Agent 统一管理工单参与、运行和回复。各领域提供自己的排查知识与取证能力，运行根据新增证据决定接下来查什么。

## 工单介入

<svg viewBox="0 0 720 178" width="100%" style="max-width:720px;height:auto;display:block" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="明确调用优先回应，主动介入看新增信息">
  <text x="360" y="24" text-anchor="middle" font-family="system-ui,sans-serif" font-size="15" font-weight="600" fill="#1f2328">明确调用优先回应，主动介入看新增信息</text>
  <rect x="12" y="38" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">@U老师 · 帮我分析</text>
  <path d="M226 61h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="38" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">读取当前问题与进度</text>
  <path d="M470 61h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="38" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">直接回答或发起排查</text>
  <rect x="12" y="102" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">新增讨论或附件</text>
  <path d="M226 125h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="102" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">AI Summary 提取变化</text>
  <path d="M470 125h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="102" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">有帮助才主动介入</text>
</svg>

人工模式仅接受显式调用。已有相同建议时跳过主动回复。

## 领域与取证

<svg viewBox="0 0 720 242" width="100%" style="max-width:720px;height:auto;display:block" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="先确认大领域，归入调度再定位域内问题">
  <text x="360" y="24" text-anchor="middle" font-family="system-ui,sans-serif" font-size="15" font-weight="600" fill="#1f2328">先确认大领域，归入调度再定位域内问题</text>
  <rect x="12" y="38" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">沿用派单 · 有新证据时复核</text>
  <path d="M226 61h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="38" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">归入调度产品</text>
  <path d="M470 61h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="38" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">按问题选调度能力</text>
  <rect x="12" y="102" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">沿用派单 · 有新证据时复核</text>
  <path d="M226 125h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="102" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">归入摇人吧等其他领域</text>
  <path d="M470 125h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="102" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">使用对应领域能力</text>
  <rect x="12" y="166" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="194" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">工单日志定位失败环节</text>
  <path d="M226 189h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="166" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="194" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">对应版本手册解释行为</text>
  <path d="M470 189h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="166" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="194" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">结论 · 依据 · 下一步</text>
</svg>

图中最后一行展示调度取证示例。查询随证据调整，SSH 可补实时状态，源码查证待审批。

## 排查期间的追问

<svg viewBox="0 0 720 178" width="100%" style="max-width:720px;height:auto;display:block" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="相关追问复用当前运行，独立问题单独处理">
  <text x="360" y="24" text-anchor="middle" font-family="system-ui,sans-serif" font-size="15" font-weight="600" fill="#1f2328">相关追问复用当前运行，独立问题单独处理</text>
  <rect x="12" y="38" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">@U老师追问同一问题</text>
  <path d="M226 61h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="38" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">插入当前运行 · 关联评论</text>
  <path d="M470 61h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="38" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">继续取证或合并回答</text>
  <rect x="12" y="102" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">@U老师提出独立问题</text>
  <path d="M226 125h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="102" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">单独登记运行</text>
  <path d="M470 125h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="102" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">按资源配额执行</text>
</svg>

发布主动回复前检查相关提及。收尾时到达的消息由下一轮接手。每次运行可独立取消，同主机 SSH 查询排队。

## 首版验收

<svg viewBox="0 0 720 242" width="100%" style="max-width:720px;height:auto;display:block" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="用真实工单检验排查和主动介入">
  <text x="360" y="24" text-anchor="middle" font-family="system-ui,sans-serif" font-size="15" font-weight="600" fill="#1f2328">用真实工单检验排查和主动介入</text>
  <rect x="12" y="38" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">仅附件回放</text>
  <path d="M226 61h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="38" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">定位故障 · 引用证据</text>
  <path d="M470 61h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="38" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="66" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">给出具体补件建议</text>
  <rect x="12" y="102" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">对照有功能差异的版本</text>
  <path d="M226 125h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="102" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">选择适用手册</text>
  <path d="M470 125h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="102" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="130" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">核对功能判断</text>
  <rect x="12" y="166" width="208" height="46" rx="8" fill="#ddf4ff" stroke="#54aeff"></rect>
  <text x="116" y="194" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">回放真实工单讨论</text>
  <path d="M226 189h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="256" y="166" width="208" height="46" rx="8" fill="#eef6ee" stroke="#1a7f37"></rect>
  <text x="360" y="194" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">检查介入价值和重复回复</text>
  <path d="M470 189h22m-5 -5l5 5-5 5" fill="none" stroke="#656d76"></path>
  <rect x="500" y="166" width="208" height="46" rx="8" fill="#fff8e6" stroke="#9a6700"></rect>
  <text x="604" y="194" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" fill="#1f2328">记录每单模型开销</text>
</svg>
