/**
 * 工单详情「帮我分析」旁的 USP 调度版本入口。
 *
 * 数据来自项目信息档案（/api/admin/info-nodes/projects/{id}，读接口对所有登录用户开放）。
 * 只有档案里维护了「调度软件 / 版本 / 版本号」才显示；没有版本说明该项目还没维护，
 * 不占位、不显示「未维护」之类的提示。
 *
 * 默认显示 `USP vX.Y.Z`，点击展开几条现场关键信息（对接人、实施、车型、车端版本）。
 */
import { useEffect, useState } from 'react';
import { Popup } from 'tdesign-mobile-react';
import { ChevronDown } from 'lucide-react';
import { loadInfoNodes, type ProjectInfoNode } from '@/shared/utils/projectInfoTree';
import '@/shared/styles/projectDispatchBadge.css';

interface ProjectDispatchBadgeProps {
  projectId?: string | null;
  /** 工单详情已带出的项目对接人（project.contact_person），优先于档案里的同名信息 */
  contactName?: string | null;
}

/** 节点值 → 一行文本（text / select / attachment / 数组 / 对象）。 */
function display(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value.trim();
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (Array.isArray(value)) return value.map(display).filter(Boolean).join('、');
  if (typeof value === 'object') {
    const obj = value as Record<string, unknown>;
    const picked = obj.selected ?? obj.name ?? obj.label ?? obj.title;
    return typeof picked === 'string' ? picked.trim() : '';
  }
  return '';
}

export default function ProjectDispatchBadge({ projectId, contactName }: ProjectDispatchBadgeProps) {
  const [nodes, setNodes] = useState<ProjectInfoNode[] | null>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setNodes(null);
    const id = String(projectId || '').trim();
    if (!id) return;
    loadInfoNodes(id)
      .then((list) => {
        if (!cancelled) setNodes(list);
      })
      .catch(() => {
        // 读不到项目档案时静默隐藏，不影响详情页其他功能
        if (!cancelled) setNodes([]);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  if (!nodes) return null;

  const valueOf = (key: string) => {
    const node = nodes.find((item) => item.node_key === key);
    return display(node?.value);
  };

  const version = valueOf('dispatch_software.version.number') || valueOf('dispatch_software.version');
  if (!version) return null;

  const versionLabel = /^v/i.test(version) ? version : `v${version}`;

  const models: string[] = [];
  for (const idx of ['1', '2']) {
    const model = valueOf(`hardware.vehicle.model_${idx}`);
    const quantity = valueOf(`hardware.vehicle.model_${idx}.quantity`);
    if (model) models.push(quantity ? `${model} × ${quantity}` : model);
  }
  const totalCount = valueOf('hardware.vehicle.total_count');

  const allRows: Array<[string, string]> = [
    ['调度版本', versionLabel],
    ['项目对接人', String(contactName || '').trim()],
    ['实施', valueOf('personnel.implementation')],
    ['调度负责人', valueOf('personnel.dispatch')],
    ['客户对象', valueOf('personnel.customer_contact')],
    // 车型和总车数分开：项目没选车型时只显示总车数，不把总数冒充车型
    ['车型', models.join('、')],
    ['总车数', totalCount],
    ['车端软件', valueOf('vehicle_software.version')],
  ];
  const rows = allRows.filter(([, value]) => Boolean(value));

  return (
    <>
      <button
        type="button"
        className="project-dispatch-badge"
        onClick={() => setOpen(true)}
        aria-label={`USP 调度版本 ${versionLabel}，点击查看项目信息`}
      >
        <span className="project-dispatch-badge__dot" aria-hidden="true" />
        <span>USP {versionLabel}</span>
        <ChevronDown size={12} strokeWidth={2.4} aria-hidden="true" />
      </button>

      <Popup visible={open} onClose={() => setOpen(false)} placement="bottom" showOverlay destroyOnClose>
        <div className="project-dispatch-sheet">
          <div className="project-dispatch-sheet__head">
            <div>
              <div className="project-dispatch-sheet__title">项目信息</div>
              <div className="project-dispatch-sheet__hint">调度版本来自项目信息档案</div>
            </div>
          </div>
          <dl className="project-dispatch-sheet__list">
            {rows.map(([label, value]) => (
              <div className="project-dispatch-sheet__row" key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </div>
      </Popup>
    </>
  );
}
