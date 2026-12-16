export interface ProjectContactLike {
  contact_person_id?: string | null;
  contact_person?: string | null;
  project_contact?: string | null;
}

export interface ProjectIdentity {
  id?: string | null;
  name?: string | null;
}

/**
 * 项目对接人是否为当前用户。
 *
 * `contact_person_id` 命中优先；老项目没有 ID 时，用 `contact_person` 或
 * `project_contact` 的姓名兜底。项目进度页和指标页共用同一口径。
 */
export function isMyProject(project: ProjectContactLike, me: ProjectIdentity): boolean {
  return Boolean(me.id && project.contact_person_id === me.id)
    || Boolean(me.name && (project.contact_person === me.name || project.project_contact === me.name));
}
