-- ==============================================================================
-- OpenRobotService 种子数据（Alembic 管表结构，此文件只跑 INSERT）
-- ------------------------------------------------------------------------------
-- 执行顺序已按依赖排好，整文件可一次性执行；每段均为 INSERT IGNORE，幂等可重跑。
--
-- ⚠️ 表结构迁移（task_participant_roles 建表、tasks 加 expected_delivery_date /
--    planned_release_at 两列、metadata_info 回填）由 Alembic migration 负责，
--    不在此文件内。请确保对应 migration 已执行完再跑此 seed。
--
-- ⚠️ admin 权限（permissions + role_permissions）已改为后端启动时自动补齐
--    （见 backend/app/modules/admin/services/admin_permission_seed.py 的
--    ensure_admin_permissions()，在 startup_event 里调用），此 SQL 文件不再
--    包含 admin 权限段，也无需手工执行权限相关 SQL。
-- ==============================================================================


-- ══════════════════════════════════════════════════════════════════════════════
-- 1. 通用类型特殊 step 种子
--    sequence = -2 → 等待外部条件
--    sequence = -1 → 等待前置工单
--    注意：fix / release / requirement 的特殊步已包含在各自段落内，不在此处重复
--    幂等：INSERT IGNORE，需 (task_type, sequence) 有唯一索引
-- ══════════════════════════════════════════════════════════════════════════════

INSERT IGNORE INTO task_steps (task_type, step_name, sequence)
VALUES
  ('problem', '等待外部条件', -2),
  ('problem', '等待前置工单', -1),
  ('bug',     '等待外部条件', -2),
  ('bug',     '等待前置工单', -1),
  ('feature', '等待外部条件', -2),
  ('feature', '等待前置工单', -1),
  ('support', '等待外部条件', -2),
  ('support', '等待前置工单', -1),
  ('other',   '等待外部条件', -2),
  ('other',   '等待前置工单', -1);


-- ══════════════════════════════════════════════════════════════════════════════
-- 2. 基线缺陷（TaskType.FIX）完整步骤种子
--    特殊 2 步 + 正常 6 步 = 8 条；幂等：INSERT IGNORE
-- ══════════════════════════════════════════════════════════════════════════════

INSERT IGNORE INTO task_steps (task_type, step_name, sequence)
VALUES
  ('fix', '等待外部条件', -2),
  ('fix', '等待前置工单', -1),
  ('fix', '问题确认', 1),
  ('fix', '根因分析', 2),
  ('fix', '修复方案', 3),
  ('fix', '开发修复', 4),
  ('fix', '测试验证', 5),
  ('fix', '合入基线', 6);


-- ══════════════════════════════════════════════════════════════════════════════
-- 3. 版本单（TaskType.RELEASE）完整步骤种子
--    特殊 2 步 + 正常 4 步 = 6 条；版本单标准流水线：规划 → 构建 → 测试 → 发布
--    幂等：INSERT IGNORE
-- ══════════════════════════════════════════════════════════════════════════════

INSERT IGNORE INTO task_steps (task_type, step_name, sequence)
VALUES
  ('release', '等待外部条件', -2),
  ('release', '等待前置工单', -1),
  ('release', '规划', 1),
  ('release', '构建', 2),
  ('release', '测试', 3),
  ('release', '发布', 4);


-- ══════════════════════════════════════════════════════════════════════════════
-- 4. 需求单（TaskType.REQUIREMENT）完整步骤种子
--    特殊 2 步 + 正常 8 步 = 10 条；幂等：INSERT IGNORE
-- ══════════════════════════════════════════════════════════════════════════════

INSERT IGNORE INTO task_steps (task_type, step_name, sequence)
VALUES
  ('requirement', '等待外部条件', -2),
  ('requirement', '等待前置工单', -1),
  ('requirement', '需求澄清', 1),
  ('requirement', '评审', 2),
  ('requirement', '排期', 3),
  ('requirement', '设计', 4),
  ('requirement', '开发', 5),
  ('requirement', '自测', 6),
  ('requirement', '系统测试', 7),
  ('requirement', '发布', 8);


-- ══════════════════════════════════════════════════════════════════════════════
-- 验证查询（执行完跑这些确认种子到位）
-- ══════════════════════════════════════════════════════════════════════════════

SELECT task_type, COUNT(*) AS step_count
FROM task_steps
GROUP BY task_type
ORDER BY task_type;
