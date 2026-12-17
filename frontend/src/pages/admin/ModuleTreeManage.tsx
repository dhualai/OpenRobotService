// 责任双树 / 部门职责管理页。
// 路径保留 /admin/module-tree 兼容旧入口；?tab=dual|dept 定位标签。
import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import DepartmentProfileManager from '@/pages/admin/DepartmentProfileManager';
import DualTreeTrial from '@/pages/admin/DualTreeTrial';

type TopTab = 'dual' | 'dept';

const parseTopTab = (raw: string | null): TopTab => (raw === 'dept' ? 'dept' : 'dual');

export default function ModuleTreeManage() {
  const request = useMemo(() => createRequest(API_CONFIG.ADMIN.BASE_URL, 'Admin'), []);
  const [searchParams] = useSearchParams();
  const tabParam = searchParams.get('tab');
  const [tab, setTab] = useState<TopTab>(() => parseTopTab(tabParam));
  useEffect(() => { setTab(parseTopTab(tabParam)); }, [tabParam]);

  return (
    <div className="mac-page" style={{ padding: 12, paddingBottom: 60 }}>
      <div style={{
        position: 'sticky', top: 0, zIndex: 50,
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        margin: '-3px -12px 12px', padding: '10px 12px',
        background: 'rgba(255,255,255,0.95)', backdropFilter: 'blur(8px)',
        borderBottom: '1px solid var(--mac-border)',
      }}>
        <h2 style={{ margin: 0, fontSize: 18 }}>
          {tab === 'dept' ? '部门职责' : '责任双树'}
        </h2>
        <div style={{ display: 'flex', gap: 8 }}>
          <button
            type="button"
            className={`mac-chip ${tab === 'dual' ? 'mac-chip--tag-blue' : 'mac-chip--soft'}`}
            onClick={() => setTab('dual')}
          >责任双树</button>
          <button
            type="button"
            className={`mac-chip ${tab === 'dept' ? 'mac-chip--tag-blue' : 'mac-chip--soft'}`}
            onClick={() => setTab('dept')}
          >部门职责</button>
        </div>
      </div>

      {tab === 'dept' && (
        <DepartmentProfileManager request={request} />
      )}
      {tab === 'dual' && (
        <DualTreeTrial embedded />
      )}
    </div>
  );
}
