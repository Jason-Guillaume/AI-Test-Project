/**
 * 统一加载、空数据与错误状态展示组件。
 */
import { Button, Empty, Result, Spin } from 'antd';
import { getErrorMessage } from '@/api/client';

export function LoadingView({ tip = '加载中...' }: { tip?: string }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: 240 }}>
      <Spin tip={tip} size="large" />
    </div>
  );
}

export function EmptyView({ description = '暂无数据' }: { description?: string }) {
  return (
    <div style={{ padding: '48px 0' }}>
      <Empty description={description} />
    </div>
  );
}

export function ErrorView({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  return (
    <Result
      status="error"
      title="数据加载失败"
      subTitle={getErrorMessage(error)}
      extra={
        onRetry ? (
          <Button type="primary" onClick={onRetry}>
            重新加载
          </Button>
        ) : null
      }
    />
  );
}
