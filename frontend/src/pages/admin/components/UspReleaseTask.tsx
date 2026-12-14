import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { fetchUspReleaseTask, triggerUspReleaseTask } from '@/api/usp';
import { UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';

export default function UspReleaseTask({ versionId }: { versionId: string }) {
  const loader = useCallback(() => fetchUspReleaseTask(versionId), [versionId]);
  const resource = useUspResource(loader);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState('');
  const { reload } = resource;

  useEffect(() => {
    const interval = window.setInterval(reload, 60000);
    return () => window.clearInterval(interval);
  }, [reload]);

  const generate = async () => {
    if (generating) return;
    setGenerating(true);
    setError('');
    try {
      resource.setState({ data: await triggerUspReleaseTask(versionId), loading: false, error: '' });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '生成版本单失败，请重试');
    } finally {
      setGenerating(false);
    }
  };

  return <section aria-label="版本单">
    <UspResourceState {...resource} label="版本单" />
    {resource.data && <>
      <p className="usp-hint">{resource.data.message}</p>
      {resource.data.task && <>
        <Link className="usp-link" to={`/tasks/${resource.data.task.id}`}>{resource.data.task.title}</Link>
        <p className="usp-hint">当前阶段：{resource.data.task.step_name || '未设置'} · 处理人：{resource.data.task.assignee_name || '待指派'}</p>
      </>}
      {resource.data.can_generate && <button className="usp-button" type="button" disabled={generating || resource.loading} onClick={generate}>{generating ? '正在生成…' : '生成版本单'}</button>}
    </>}
    {error && <p className="usp-error" role="alert">{error}</p>}
  </section>;
}
