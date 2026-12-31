import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { fetchReleaseGenerationStatus, type UspKnowledgeRelease } from '@/api/usp';
import AppButton from '@/shared/components/AppButton';

export default function ReleaseEntry({ version, taskId }: { version: string; taskId: string }) {
  const navigate = useNavigate();
  const [status, setStatus] = useState<UspKnowledgeRelease['generation_status']>();

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const result = await fetchReleaseGenerationStatus(version, taskId);
        if (stopped) return;
        setStatus(result.status);
        if (result.status === 'pending' || result.status === 'running') {
          timer = setTimeout(refresh, 5000);
        }
      } catch {
        // 状态查询失败时仍允许打开编辑页，避免误报生成失败。
        if (!stopped) setStatus(null);
      }
    }
    void refresh();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [version, taskId]);

  const generating = status === 'pending' || status === 'running';
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'flex-end', gap: 8 }}>
      {generating && <small role="status">Release 生成中…</small>}
      {status === 'failed' && <small role="status">生成失败，可手动编辑</small>}
      <AppButton size="small" theme="primary"
        onClick={() => navigate(`/admin/usp?version=${encodeURIComponent(version)}&editRelease=1`)}>
        完成并发布 Release
      </AppButton>
    </div>
  );
}
