// 项目指标仪表盘 - 从 BackgroundService tmp-project 迁移
import { useState, useEffect } from 'react';
import { Loading } from 'tdesign-mobile-react';
import { useNavigate } from 'react-router-dom';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { useAuthStore, PERMISSION_VIEW_ALL } from '@/stores/auth';
import { isMyProject, type ProjectContactLike } from '@/shared/utils/projectContact';
import ReactECharts from '@/shared/components/ReactECharts';

interface MetricsData {
  total_projects: number;
  active_projects: number;
  total_tickets: number;
  open_tickets: number;
  avg_resolution_time: number;
  project_stats: Array<{ name: string; tickets: number; resolved: number }>;
}

export default function ProjectMetrics() {
  const navigate = useNavigate();
  const { hasPermission, userId, name } = useAuthStore();
  const canViewAll = hasPermission(PERMISSION_VIEW_ALL);
  const [data, setData] = useState<MetricsData | null>(null);
  const [myProjectCount, setMyProjectCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const request = createRequest(API_CONFIG.ADMIN.BASE_URL, 'Admin');
  // TODO: 新后端暂无 /metrics/dashboard 接口，需后端补充或改用 /projects/ 聚合

  useEffect(() => {
    const fetchData = async () => {
      try {
        const result = await request<MetricsData>('/metrics/dashboard');
        setData(result);
      } catch (err) {
        console.error('Failed to load metrics:', err);
      } finally {
        setLoading(false);
      }
    };
    fetchData();
  }, []);

  useEffect(() => {
    const fetchMyProjects = async () => {
      try {
        const rows = await request<ProjectContactLike[]>(
          canViewAll ? '/projects/?include_analysis=false' : '/projects/me?include_analysis=false',
        );
        setMyProjectCount((rows || []).filter((p) => isMyProject(p, { id: userId, name })).length);
      } catch {
        // 指标页的主体是工单指标；对接项目计数失败时保持 0，不影响页面其他部分
      }
    };
    fetchMyProjects();
  }, [canViewAll, userId, name]);

  if (loading) return <Loading text="加载仪表盘..." />;

  const chartOption = {
    tooltip: { trigger: 'axis' as const },
    xAxis: { type: 'category' as const, data: data?.project_stats?.map((p) => p.name) || [] },
    yAxis: { type: 'value' as const },
    series: [
      { name: '工单总数', type: 'bar', data: data?.project_stats?.map((p) => p.tickets) || [], color: '#0052d9' },
      { name: '已解决', type: 'bar', data: data?.project_stats?.map((p) => p.resolved) || [], color: '#2ba471' },
    ],
  };

  return (
    <div style={{ padding: 16 }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12, marginBottom: 16 }}>
        <StatCard
          label="项目总数"
          value={data?.total_projects || 0}
          color="#0052d9"
          onClick={() => navigate('/admin/project-progress?view=all')}
        />
        <StatCard
          label="活跃项目"
          value={data?.active_projects || 0}
          color="#2ba471"
          onClick={() => navigate('/admin/project-progress?view=active')}
        />
        <StatCard
          label="对接项目"
          value={myProjectCount}
          color="#7c3aed"
          onClick={() => navigate('/admin/project-progress?view=mine')}
        />
        <StatCard label="工单总数" value={data?.total_tickets || 0} color="#e37318" />
        <StatCard label="未关闭工单" value={data?.open_tickets || 0} color="#d54941" />
      </div>
      <div style={{ background: '#fff', borderRadius: 8, padding: 16, boxShadow: '0 1px 3px rgba(0,0,0,0.08)' }}>
        <h4 style={{ marginBottom: 12 }}>项目统计</h4>
        <ReactECharts option={chartOption} style={{ height: 300 }} />
      </div>
    </div>
  );
}

function StatCard({ label, value, color, onClick }: { label: string; value: number; color: string; onClick?: () => void }) {
  return (
    <div
      role={onClick ? 'button' : undefined}
      tabIndex={onClick ? 0 : undefined}
      onClick={onClick}
      onKeyDown={onClick ? (e) => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        e.preventDefault();
        onClick();
      } : undefined}
      style={{ background: '#fff', borderRadius: 8, padding: 16, boxShadow: '0 1px 3px rgba(0,0,0,0.08)', textAlign: 'center', cursor: onClick ? 'pointer' : undefined }}
    >
      <div style={{ fontSize: 28, fontWeight: 700, color }}>{value}</div>
      <div style={{ fontSize: 13, color: '#999', marginTop: 4 }}>{label}</div>
    </div>
  );
}
