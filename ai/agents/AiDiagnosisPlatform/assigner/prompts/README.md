# 派单 Prompt 清单

派单 Step0 的 prompt 在本目录维护；双树派单的领域判定 / 叶子权重 / 多人裁决 prompt 在 `dual_tree/algorithm.py`、`dual_tree/adapter.py` 内拼装。

| 编号 | 名称 | 何时发出 | 拼装 | 调用方 | 温度 / tokens |
|---|---|---|---|---|---|
| Step0-A | 弱信号指定人 | 无 `[指定处理人]`，预判像指定了人才发 | `step0.build_weak` | `dispatch_flow.py` | 0.1 / 250 |
| Step0-B | 同名抉择 | 指定人同名且画像完整度打平 | `step0.build_collision` | `dispatch_flow.py` | 0.1 / 200 |

- 【工单】只由 `shared.ticket_fields_block` 拼，Step0 使用。
- 同名抉择看人由 `shared.engineer_brief_lines` 拼：姓名+ID、职级、部门、公司、责任模块、职责。
- 双树产品知识见 `shared.USP_DISPATCH_BRIEF` / `shared.USP_PRODUCT_KNOWLEDGE`。

没有 prompt 的步骤：Step 7 规则兜底。
