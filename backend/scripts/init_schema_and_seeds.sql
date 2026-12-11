-- ==============================================================================
-- OpenRobotService 种子数据（Alembic 管表结构，此文件只跑 INSERT）
-- ------------------------------------------------------------------------------
-- 执行顺序已按依赖排好，整文件可一次性执行；每段均为 INSERT IGNORE，幂等可重跑。
--
-- ⚠️ 表结构迁移（task_participant_roles 建表、tasks 加 expected_delivery_date /
--    planned_release_at 两列、metadata_info 回填）由 Alembic migration 负责，
--    不在此文件内。请确保对应 migration 已执行完再跑此 seed。
-- ==============================================================================


-- ══════════════════════════════════════════════════════════════════════════════
-- 1. admin 权限补齐：5 个新权限编码 + 绑定到 admin / 超级管理员 / 管理员 角色
--    依赖：permissions、roles、role_permissions 表存在
-- ══════════════════════════════════════════════════════════════════════════════

-- 1.1 新增 5 个权限编码
INSERT IGNORE INTO permissions (id, code, name, resource_type, action, description, enabled)
VALUES
  ('perm_backend_tasks_delete',
   'backend:tasks:delete',
   '工单硬删除',
   'backend',
   'delete',
   '有权限的用户可直接从数据库硬删除工单（含评论等关联数据）；无此权限的处理人/提单人仅能软删除（关单）',
   'true'),

  ('perm_backend_archive_report_write',
   'backend:archive-report:write',
   '知识沉淀报告管理',
   'backend',
   'write',
   '有权限的用户可编辑/提交/审核知识沉淀报告草稿',
   'true'),

  ('perm_backend_knowledge_challenge_manage',
   'backend:knowledge-challenge:manage',
   '高价值问题专区管理',
   'backend',
   'operate',
   '有权限的用户可管理高价值问题专区（设置截止时间、发布、审核答案等）',
   'true'),

  ('perm_backend_knowledge_review_operate',
   'backend:knowledge-review:operate',
   '知识榜审核',
   'backend',
   'operate',
   '有权限的用户可作为知识综合榜的备选审核人（无需显式配置 reviewer 字段）',
   'true'),

  ('perm_backend_options_approve',
   'backend:options:approve',
   '审核工单默认处理人',
   'backend',
   'operate',
   '公司/部门/项目等主数据录入审核工单的默认指派权限，拥有此权限的第一个活跃用户将被指派为处理人',
   'true');

-- 1.2 绑定到「超级管理员」/「admin」角色
INSERT IGNORE INTO role_permissions (id, role_id, permission_id)
SELECT
  CONCAT('rp_admin_new_perm_', p.id)    AS id,
  r.id                                  AS role_id,
  p.id                                  AS permission_id
FROM roles r
CROSS JOIN (
  SELECT 'perm_backend_tasks_delete'            AS id
  UNION ALL SELECT 'perm_backend_archive_report_write'
  UNION ALL SELECT 'perm_backend_knowledge_challenge_manage'
  UNION ALL SELECT 'perm_backend_knowledge_review_operate'
  UNION ALL SELECT 'perm_backend_options_approve'
) p
WHERE r.name IN ('超级管理员', 'admin')
  AND NOT EXISTS (
    SELECT 1 FROM role_permissions rp
    WHERE rp.role_id = r.id AND rp.permission_id = p.id
  );

-- 1.3 绑定到「管理员」/「Administrator」角色（如果存在单独的管理员角色）
INSERT IGNORE INTO role_permissions (id, role_id, permission_id)
SELECT
  CONCAT('rp_admin_new_perm_', p.id)    AS id,
  r.id                                  AS role_id,
  p.id                                  AS permission_id
FROM roles r
CROSS JOIN (
  SELECT 'perm_backend_tasks_delete'            AS id
  UNION ALL SELECT 'perm_backend_archive_report_write'
  UNION ALL SELECT 'perm_backend_knowledge_challenge_manage'
  UNION ALL SELECT 'perm_backend_knowledge_review_operate'
  UNION ALL SELECT 'perm_backend_options_approve'
) p
WHERE r.name IN ('管理员', 'Administrator')
  AND NOT EXISTS (
    SELECT 1 FROM role_permissions rp
    WHERE rp.role_id = r.id AND rp.permission_id = p.id
  );


-- ══════════════════════════════════════════════════════════════════════════════
-- 2. 通用类型特殊 step 种子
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
-- 3. 基线缺陷（TaskType.FIX）完整步骤种子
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
-- 4. 版本单（TaskType.RELEASE）完整步骤种子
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
-- 5. 需求单（TaskType.REQUIREMENT）完整步骤种子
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

-- 5.1 各类型 step 完整性
SELECT task_type, COUNT(*) AS step_count
FROM task_steps
GROUP BY task_type
ORDER BY task_type;

-- 5.2 权限编码
SELECT id, code, name FROM permissions
WHERE code IN (
  'backend:tasks:delete',
  'backend:archive-report:write',
  'backend:knowledge-challenge:manage',
  'backend:knowledge-review:operate',
  'backend:options:approve'
);
