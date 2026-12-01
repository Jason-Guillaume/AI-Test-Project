/**
 * 平台统一状态反馈组件：加载态、错误态、空状态与缺省项目引导态。
 */
import React from 'react';
import { Button, Empty, Result, Spin } from 'antd';
import { getErrorMessage } from '@/shared/api/httpClient';

export function LoadingState({
  tip = '数据加载中...',
  fullHeight = false,
}: {
  tip?: string;
  fullHeight?: boolean;
}) {
  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        minHeight: fullHeight ? '65vh' : 220,
        gap: 10,
      }}
    >
      <Spin size="large" />
      <span style={{ color: '#64748b', fontSize: 13 }}>{tip}</span>
    </div>
  );
}

export function ErrorState({
  error,
  onRetry,
  title = '页面数据加载失败',
}: {
  error: unknown;
  onRetry?: () => void;
  title?: string;
}) {
  return (
    <Result
      status="error"
      title={title}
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

export function EmptyState({
  description = '暂无数据',
  action,
}: {
  description?: string;
  action?: React.ReactNode;
}) {
  return (
    <div style={{ padding: '36px 16px', textAlign: 'center' }}>
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={description}>
        {action}
      </Empty>
    </div>
  );
}

export function ProjectRequiredState({ onGoProjects }: { onGoProjects?: () => void }) {
  return (
    <Result
      status="info"
      title="请先选择或创建一个项目"
      subTitle="当前工作台业务模块均按项目隔离，请先在顶部切换项目或前往项目管理创建新项目。"
      extra={
        onGoProjects ? (
          <Button type="primary" onClick={onGoProjects}>
            前往项目管理
          </Button>
        ) : null
      }
    />
  );
}
