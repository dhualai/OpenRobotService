export interface PluginTicketComment {
  content?: string;
  created_by_name?: string;
  created_at?: string;
}

export interface PluginTicketDetail {
  id: number | string;
  title?: string;
  description?: string;
  comments?: PluginTicketComment[];
}

const MAX_REQUIREMENT_LENGTH = 3800;
const MAX_COMMENTS = 3;

/** 把工单标题、描述和最近讨论拼成插件开发需求，控制在 /spec、/develop 的 4000 字上限内。 */
export function buildTicketRequirement(detail: PluginTicketDetail, fallbackTitle = ''): string {
  const title = (detail.title || fallbackTitle || '').trim();
  const header = `引用工单 #${detail.id}${title ? `《${title}》` : ''}，请结合工单信息开发插件。`;
  const sections = [header];
  const description = (detail.description || '').trim();
  if (description) {
    sections.push(`工单描述：\n${description}`);
  }
  const comments = (detail.comments || [])
    .map((comment) => ({
      author: (comment.created_by_name || '').trim(),
      content: (comment.content || '').trim(),
    }))
    .filter((comment) => comment.content)
    .slice(-MAX_COMMENTS);
  if (comments.length > 0) {
    const lines = comments.map((comment) => `- ${comment.author ? `${comment.author}：` : ''}${comment.content}`);
    sections.push(`最近讨论：\n${lines.join('\n')}`);
  }
  return sections.join('\n\n').slice(0, MAX_REQUIREMENT_LENGTH);
}
