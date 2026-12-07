import { useCallback, useEffect, useState } from 'react';

export function useUspResource<Resource>(loader: () => Promise<Resource>) {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{ data: Resource | null; loading: boolean; error: string }>({
    data: null, loading: true, error: '',
  });
  const reload = useCallback(() => setAttempt((previous) => previous + 1), []);

  useEffect(() => {
    let active = true;
    setState({ data: null, loading: true, error: '' });
    loader().then(
      (data) => { if (active) setState({ data, loading: false, error: '' }); },
      (error: unknown) => {
        if (active) setState({ data: null, loading: false, error: error instanceof Error ? error.message : '加载失败，请重试' });
      },
    );
    return () => { active = false; };
  }, [loader, attempt]);

  return { ...state, reload, setState };
}
