-- ==============================================================================
-- 学习中心课程种子数据（用于「课程发布概述」功能测试）
-- ------------------------------------------------------------------------------
-- 表：learning_articles / learning_article_versions / learning_questions
-- 说明：
--   - 共 6 门课程，分 3 个分类（流程规范 / 工具操作 / 安全合规）
--   - 每门课程都 enabled=1、active_version=1，覆盖不同 updated_at 时间点
--   - 每门课程 2~3 道 approved + enabled 的题目
--   - 幂等：INSERT IGNORE，按 id 主键去重，可重复执行
--
-- 执行方式（在 mysql 客户端中）：
--   USE helpdesk_724;
--   SOURCE backend/scripts/seed_learning_courses.sql;
--
-- ⚠️ 注意：
--   - updated_at 故意分散在 2026-12-01 ~ 2026-12-25，方便按时间范围测试统计接口
--   - 若要测试「时间范围外」场景，只需在前端选择不覆盖这些日期的区间即可
-- ==============================================================================


-- ══════════════════════════════════════════════════════════════════════════════
-- 1. learning_articles（课程主表）
--    id 采用固定 32 位 hex，便于后续题目表通过 article_id 关联
-- ══════════════════════════════════════════════════════════════════════════════

INSERT IGNORE INTO learning_articles
  (id, title, category, draft, sources, active_version, enabled, deleted_at, revision, created_by, created_at, updated_at)
VALUES
  -- 流程规范类
  ('seed_course_00000000000000000001', 'USP 工单提交流程规范',     '流程规范', '{}', '[]', 1, 1, NULL, 1, 'admin', '2026-12-01 09:00:00', '2026-12-01 09:30:00'),
  ('seed_course_00000000000000000002', '需求单 8 阶段管理详解',  '流程规范', '{}', '[]', 1, 1, NULL, 1, 'admin', '2026-12-05 10:00:00', '2026-12-05 14:20:00'),
  -- 工具操作类
  ('seed_course_00000000000000000003', '微信文章发布操作指南',    '工具操作', '{}', '[]', 1, 1, NULL, 1, 'admin', '2026-12-10 11:00:00', '2026-12-10 16:45:00'),
  ('seed_course_00000000000000000004', '后台管理权限配置教程',    '工具操作', '{}', '[]', 1, 1, NULL, 1, 'admin', '2026-12-15 09:30:00', '2026-12-15 11:00:00'),
  -- 安全合规类
  ('seed_course_00000000000000000005', '数据安全与隐私保护',      '安全合规', '{}', '[]', 1, 1, NULL, 1, 'admin', '2026-12-20 14:00:00', '2026-12-20 15:30:00'),
  ('seed_course_00000000000000000006', '微信公众号 IP 白名单配置', '安全合规', '{}', '[]', 1, 1, NULL, 1, 'admin', '2026-12-24 10:00:00', '2026-12-24 18:00:00');


-- ══════════════════════════════════════════════════════════════════════════════
-- 2. learning_article_versions（文章版本快照）
--    每门课程一个 version=1 的快照，snapshot 用 ArticleContent 结构
-- ══════════════════════════════════════════════════════════════════════════════

INSERT IGNORE INTO learning_article_versions
  (id, article_id, version, snapshot, confirmed_by, created_at)
VALUES
  ('seed_ver_000000000000000000000001', 'seed_course_00000000000000000001', 1,
   '{"title":"USP 工单提交流程规范","category":"流程规范","tags":["工单","流程"],"summary":"介绍 USP 系统中工单的标准提交流程、字段填写规范与常见错误。","applicability":"适用于所有需要提交工单的研发、产品、测试人员。","key_points":[{"id":"KP1","text":"工单类型选择"}],"method":"按照字段说明逐步填写。","cautions":"不要遗漏必填字段。","example":"示例：bug 提单需填写复现步骤。","warnings":[],"media":[]}',
   'admin', '2026-12-01 09:30:00'),

  ('seed_ver_000000000000000000000002', 'seed_course_00000000000000000002', 1,
   '{"title":"需求单 8 阶段管理详解","category":"流程规范","tags":["需求","管理"],"summary":"详细讲解需求单从规划到上线的 8 个阶段及每阶段的处理人职责。","applicability":"适用于产品经理、项目经理。","key_points":[{"id":"KP1","text":"8 阶段路径"}],"method":"按阶段推进，每阶段指定新处理人。","cautions":"版本单阶段转换需强校验处理人。","example":"规划 → 构建 → 测试 → 发布。","warnings":[],"media":[]}',
   'admin', '2026-12-05 14:20:00'),

  ('seed_ver_000000000000000000000003', 'seed_course_00000000000000000003', 1,
   '{"title":"微信文章发布操作指南","category":"工具操作","tags":["微信","发布"],"summary":"介绍如何在后台管理页面直接发布微信图文消息，无需登录公众平台。","applicability":"适用于运营、市场人员。","key_points":[{"id":"KP1","text":"草稿创建流程"}],"method":"上传封面 → 创建草稿 → 提交发布 → 轮询状态。","cautions":"正文图片必须先通过 upload-content-image 上传。","example":"一次最多 8 篇多图文。","warnings":[],"media":[]}',
   'admin', '2026-12-10 16:45:00'),

  ('seed_ver_000000000000000000000004', 'seed_course_00000000000000000004', 1,
   '{"title":"后台管理权限配置教程","category":"工具操作","tags":["权限","管理"],"summary":"讲解后台权限码、角色配置及对接人权限规则。","applicability":"适用于系统管理员。","key_points":[{"id":"KP1","text":"权限码结构"}],"method":"先配角色，再绑定用户。","cautions":"项目 licence 申请接口有独立鉴权规则。","example":"backend:tasks:operate 是通用操作权限。","warnings":[],"media":[]}',
   'admin', '2026-12-15 11:00:00'),

  ('seed_ver_000000000000000000000005', 'seed_course_00000000000000000005', 1,
   '{"title":"数据安全与隐私保护","category":"安全合规","tags":["安全","隐私"],"summary":"讲解用户数据存储、密码哈希、微信 openid 安全等规范。","applicability":"适用于全体研发人员。","key_points":[{"id":"KP1","text":"密码哈希"}],"method":"bcrypt 哈希，不存明文。","cautions":"微信登录链路绕过账密校验。","example":"微信自动生成 43 字符随机密码。","warnings":[],"media":[]}',
   'admin', '2026-12-20 15:30:00'),

  ('seed_ver_000000000000000000000006', 'seed_course_00000000000000000006', 1,
   '{"title":"微信公众号 IP 白名单配置","category":"安全合规","tags":["微信","安全"],"summary":"讲解服务器出口 IP 如何在微信公众平台配置白名单，避免 access_token 获取失败。","applicability":"适用于运维、后端开发。","key_points":[{"id":"KP1","text":"白名单配置位置"}],"method":"公众平台 → 设置 → IP 白名单。","cautions":"出口 IP 变更后需及时更新。","example":"40164 错误表示 IP 不在白名单。","warnings":[],"media":[]}',
   'admin', '2026-12-24 18:00:00');


-- ══════════════════════════════════════════════════════════════════════════════
-- 3. learning_questions（题目表）
--    review_status='approved'、enabled=1，每门课程 2~3 道题
-- ══════════════════════════════════════════════════════════════════════════════

-- ---- 课程 1：USP 工单提交流程规范（3 道题）----
INSERT IGNORE INTO learning_questions
  (id, article_id, article_version, payload, review_status, enabled, revision, created_at, updated_at)
VALUES
  ('seed_q_00000000000000000000000001', 'seed_course_00000000000000000001', 1,
   '{"question_type":"single_choice","stem":"BUG 提单时，以下哪个字段不是必填的？","options":[{"key":"A","text":"复现步骤"},{"key":"B","text":"预期结果"},{"key":"C","text":"处理人"},{"key":"D","text":"严重程度"}],"correct_answer":["C"],"explanation":"BUG 提单的处理人字段为选填，留空时自动触发后端派单 Worker。","point_ids":["KP1"],"source_excerpt":"BUG 提单必填校验字段为：复现步骤、预期结果、实际结果、严重程度、出现频率。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-01 09:35:00', '2026-12-01 09:35:00'),

  ('seed_q_00000000000000000000000002', 'seed_course_00000000000000000001', 1,
   '{"question_type":"true_false","stem":"工单状态从 DRAFT 切换为 NEW 时，后端会自动初始化第一个业务步骤。","options":[{"key":"A","text":"正确"},{"key":"B","text":"错误"}],"correct_answer":["A"],"explanation":"DRAFT 状态不自动初始化步骤，仅当切换为 NEW 时才初始化 sequence>=0 的第一个正常业务步骤。","point_ids":["KP1"],"source_excerpt":"DRAFT 状态工单不自动初始化初始步骤。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-01 09:36:00', '2026-12-01 09:36:00'),

  ('seed_q_00000000000000000000000003', 'seed_course_00000000000000000001', 1,
   '{"question_type":"multiple_choice","stem":"以下哪些工单类型不填写 resolution_summary 也能直接结束？","options":[{"key":"A","text":"需求单"},{"key":"B","text":"版本单"},{"key":"C","text":"普通 FEATURE 工单"},{"key":"D","text":"FIX 工单"}],"correct_answer":["A","B","D"],"explanation":"requirement、release、fix 三种类型工单完成时无需填写 resolution_summary。","point_ids":["KP1"],"source_excerpt":"解决方式必填校验仅对非 requirement、非 release、非 fix 类型工单生效。","difficulty":"medium"}',
   'approved', 1, 1, '2026-12-01 09:37:00', '2026-12-01 09:37:00');


-- ---- 课程 2：需求单 8 阶段管理详解（2 道题）----
INSERT IGNORE INTO learning_questions
  (id, article_id, article_version, payload, review_status, enabled, revision, created_at, updated_at)
VALUES
  ('seed_q_00000000000000000000000004', 'seed_course_00000000000000000002', 1,
   '{"question_type":"single_choice","stem":"版本单每完成一个正常业务步骤进入新阶段时，必须指定什么参数？","options":[{"key":"A","text":"新的标题"},{"key":"B","text":"新的处理人"},{"key":"C","text":"新的截止时间"},{"key":"D","text":"新的版本号"}],"correct_answer":["B"],"explanation":"后端对该参数做强校验，缺失时返回 400 错误。","point_ids":["KP1"],"source_excerpt":"版本单每完成一个正常业务步骤进入新阶段时，必须指定新的处理人。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-05 14:25:00', '2026-12-05 14:25:00'),

  ('seed_q_00000000000000000000000005', 'seed_course_00000000000000000002', 1,
   '{"question_type":"true_false","stem":"需求单的类型标签放在 TasksView 卡片底部 meta 行的项目编号与所属项目中间。","options":[{"key":"A","text":"正确"},{"key":"B","text":"错误"}],"correct_answer":["A"],"explanation":"需求单类型标签使用小型紫色无边框胶囊样式。","point_ids":["KP1"],"source_excerpt":"需求单的类型标签放在卡片底部 meta 行的项目编号与所属项目中间。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-05 14:26:00', '2026-12-05 14:26:00');


-- ---- 课程 3：微信文章发布操作指南（3 道题）----
INSERT IGNORE INTO learning_questions
  (id, article_id, article_version, payload, review_status, enabled, revision, created_at, updated_at)
VALUES
  ('seed_q_00000000000000000000000006', 'seed_course_00000000000000000003', 1,
   '{"question_type":"single_choice","stem":"微信多图文消息一次最多支持多少篇文章？","options":[{"key":"A","text":"3 篇"},{"key":"B","text":"5 篇"},{"key":"C","text":"8 篇"},{"key":"D","text":"10 篇"}],"correct_answer":["C"],"explanation":"第 1 篇为大封面头条，第 2~8 篇为下方小条目。","point_ids":["KP1"],"source_excerpt":"微信文章发布支持一次提交最多 8 篇文章。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-10 16:50:00', '2026-12-10 16:50:00'),

  ('seed_q_00000000000000000000000007', 'seed_course_00000000000000000003', 1,
   '{"question_type":"single_choice","stem":"微信正文内嵌图片上传的大小限制是？","options":[{"key":"A","text":"≤100KB"},{"key":"B","text":"≤1MB"},{"key":"C","text":"≤5MB"},{"key":"D","text":"≤10MB"}],"correct_answer":["B"],"explanation":"封面图 ≤10MB，正文图片 ≤1MB。","point_ids":["KP1"],"source_excerpt":"封面图≤10MB，正文内嵌图片≤1MB。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-10 16:51:00', '2026-12-10 16:51:00'),

  ('seed_q_00000000000000000000000008', 'seed_course_00000000000000000003', 1,
   '{"question_type":"true_false","stem":"用户可以直接在微信文章正文中粘贴外部图片 URL。","options":[{"key":"A","text":"正确"},{"key":"B","text":"错误"}],"correct_answer":["B"],"explanation":"草稿 content 中的图片 URL 必须来自 upload-content-image 接口，外部图片 URL 会被微信过滤。","point_ids":["KP1"],"source_excerpt":"正文图片 URL 必须先通过 upload_content_image 接口上传获取。","difficulty":"medium"}',
   'approved', 1, 1, '2026-12-10 16:52:00', '2026-12-10 16:52:00');


-- ---- 课程 4：后台管理权限配置教程（2 道题）----
INSERT IGNORE INTO learning_questions
  (id, article_id, article_version, payload, review_status, enabled, revision, created_at, updated_at)
VALUES
  ('seed_q_00000000000000000000000009', 'seed_course_00000000000000000004', 1,
   '{"question_type":"single_choice","stem":"工单关联操作使用的独立权限码是？","options":[{"key":"A","text":"backend:tasks:operate"},{"key":"B","text":"backend:tasks:relation"},{"key":"C","text":"backend:tasks:admin"},{"key":"D","text":"backend:tasks:link"}],"correct_answer":["B"],"explanation":"不再复用 backend:tasks:operate，前后端需保持一致校验。","point_ids":["KP1"],"source_excerpt":"工单关联操作使用独立权限码 backend:tasks:relation。","difficulty":"medium"}',
   'approved', 1, 1, '2026-12-15 11:05:00', '2026-12-15 11:05:00'),

  ('seed_q_00000000000000000000000010', 'seed_course_00000000000000000004', 1,
   '{"question_type":"multiple_choice","stem":"项目 licence 申请接口放行的条件包括？","options":[{"key":"A","text":"拥有 backend:project:license:apply 权限码"},{"key":"B","text":"用户为该项目的 contact_person_id"},{"key":"C","text":"用户拥有 admin 角色"},{"key":"D","text":"用户已登录"}],"correct_answer":["A","B"],"explanation":"两个条件满足其一即可放行，无权限且非对接人时返回 403。","point_ids":["KP1"],"source_excerpt":"用户拥有权限码，或用户为该项目的对接人，二者满足其一即可放行。","difficulty":"medium"}',
   'approved', 1, 1, '2026-12-15 11:06:00', '2026-12-15 11:06:00');


-- ---- 课程 5：数据安全与隐私保护（2 道题）----
INSERT IGNORE INTO learning_questions
  (id, article_id, article_version, payload, review_status, enabled, revision, created_at, updated_at)
VALUES
  ('seed_q_00000000000000000000000011', 'seed_course_00000000000000000005', 1,
   '{"question_type":"single_choice","stem":"微信自动登录用户的密码长度是多少？","options":[{"key":"A","text":"16 字符"},{"key":"B","text":"32 字符"},{"key":"C","text":"43 字符"},{"key":"D","text":"64 字符"}],"correct_answer":["C"],"explanation":"后端随机生成的 43 字符 base64url 字符串，仅存储 bcrypt 哈希。","point_ids":["KP1"],"source_excerpt":"微信自动登录用户的密码为后端随机生成的 43 字符 base64url 字符串。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-20 15:35:00', '2026-12-20 15:35:00'),

  ('seed_q_00000000000000000000000012', 'seed_course_00000000000000000005', 1,
   '{"question_type":"true_false","stem":"微信登录链路会校验账密后再签发 JWT。","options":[{"key":"A","text":"正确"},{"key":"B","text":"错误"}],"correct_answer":["B"],"explanation":"微信登录链路完全绕过账密校验，直接通过可信 openid 签发 JWT。","point_ids":["KP1"],"source_excerpt":"微信登录链路完全绕过账密校验，直接通过可信 openid 签发 JWT。","difficulty":"medium"}',
   'approved', 1, 1, '2026-12-20 15:36:00', '2026-12-20 15:36:00');


-- ---- 课程 6：微信公众号 IP 白名单配置（2 道题）----
INSERT IGNORE INTO learning_questions
  (id, article_id, article_version, payload, review_status, enabled, revision, created_at, updated_at)
VALUES
  ('seed_q_00000000000000000000000013', 'seed_course_00000000000000000006', 1,
   '{"question_type":"single_choice","stem":"微信服务号发布能力要求服务器出口 IP 必须在哪里登记？","options":[{"key":"A","text":"项目后台"},{"key":"B","text":"微信公众平台 IP 白名单"},{"key":"C","text":"阿里云控制台"},{"key":"D","text":"无需登记"}],"correct_answer":["B"],"explanation":"服务器出口 IP 必须在公众号后台「IP 白名单」登记，否则 access_token 获取失败。","point_ids":["KP1"],"source_excerpt":"服务器出口 IP 必须在公众号后台 IP 白名单登记。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-24 18:05:00', '2026-12-24 18:05:00'),

  ('seed_q_00000000000000000000000014', 'seed_course_00000000000000000006', 1,
   '{"question_type":"true_false","stem":"发布后草稿会自动从草稿箱移除，无法撤销。","options":[{"key":"A","text":"正确"},{"key":"B","text":"错误"}],"correct_answer":["A"],"explanation":"发布不可逆，submit 成功仅代表受理。","point_ids":["KP1"],"source_excerpt":"发布后草稿自动从草稿箱移除，无法撤销。","difficulty":"easy"}',
   'approved', 1, 1, '2026-12-24 18:06:00', '2026-12-24 18:06:00');


-- ══════════════════════════════════════════════════════════════════════════════
-- 验证查询（执行后可手动跑这几条确认数据已入库）
-- ══════════════════════════════════════════════════════════════════════════════

-- 1. 已发布课程总数（应为 6）
-- SELECT COUNT(*) FROM learning_articles WHERE deleted_at IS NULL AND enabled = 1 AND active_version > 0;

-- 2. 按时间范围统计（例如 2026-12-01 ~ 2026-12-25，应返回全部 6 门）
-- SELECT id, title, category, updated_at
-- FROM learning_articles
-- WHERE deleted_at IS NULL AND enabled = 1 AND active_version > 0
--   AND updated_at >= '2026-12-01 00:00:00'
--   AND updated_at <= '2026-12-25 23:59:59'
-- ORDER BY updated_at DESC;

-- 3. 每门课程题目数（应为：3 + 2 + 3 + 2 + 2 + 2 = 14）
-- SELECT a.title, COUNT(q.id) AS question_count
-- FROM learning_articles a
-- LEFT JOIN learning_questions q
--   ON q.article_id = a.id
--  AND q.article_version = a.active_version
--  AND q.review_status = 'approved'
--  AND q.enabled = 1
-- WHERE a.deleted_at IS NULL AND a.enabled = 1 AND a.active_version > 0
-- GROUP BY a.id, a.title
-- ORDER BY a.updated_at DESC;
