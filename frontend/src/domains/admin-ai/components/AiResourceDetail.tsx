import { ArrowLeftOutlined } from '@ant-design/icons';
import { Button, Card } from 'antd';
import { useSearchParams } from 'react-router-dom';
import type { ReactNode } from 'react';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, LoadingState } from '@/shared/components/StateViews';

export function useAiResourceSelection<T extends { id: string | number }>(items: T[]) {
  const [params, setParams] = useSearchParams();
  const selectedId = params.get('resource');
  const resource = items.find((item) => String(item.id) === selectedId);
  const select = (item: T | null) => {
    const next = new URLSearchParams(params);
    if (item) next.set('resource', String(item.id));
    else next.delete('resource');
    setParams(next, { replace: !item });
  };
  return { open: selectedId !== null, resource, select };
}

export function AiResourceDetail({ title, loading, children, onBack }: {
  title: string;
  loading: boolean;
  children: ReactNode;
  onBack: () => void;
}) {
  return (
    <div className="atp-page-shell">
      <PageHeader title={title} extra={<Button icon={<ArrowLeftOutlined />} onClick={onBack}>返回资源列表</Button>} />
      {loading ? <LoadingState /> : children ? <Card size="small">{children}</Card> : (
        <EmptyState description="当前范围未找到该资源，请返回列表重新选择。" />
      )}
    </div>
  );
}
