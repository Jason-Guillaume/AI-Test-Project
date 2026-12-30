import { useEffect } from 'react';
import { useBlocker, useSearchParams } from 'react-router-dom';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

function confirmDiscard() {
  return window.confirm('编排定义存在未保存修改，离开后将丢弃这些修改。确认离开？');
}

export function usePipelineNavigation(dirty: boolean) {
  const [params, setParams] = useSearchParams();
  const { projectGuard } = useWorkspace();
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    dirty && currentLocation.pathname !== nextLocation.pathname);
  useEffect(() => {
    if (blocker.state !== 'blocked') return;
    if (confirmDiscard()) blocker.proceed();
    else blocker.reset();
  }, [blocker]);
  useEffect(() => {
    if (!dirty) return;
    projectGuard.current = confirmDiscard;
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = '';
    }
    window.addEventListener('beforeunload', warn);
    return () => {
      projectGuard.current = null;
      window.removeEventListener('beforeunload', warn);
    };
  }, [dirty, projectGuard]);

  function change(values: Record<string, string | boolean | number | undefined>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(values)) {
      if (value === undefined || value === '') next.delete(key);
      else next.set(key, String(value));
    }
    setParams(next, { replace: true });
  }
  return { params, change };
}
