/**
 * 平台统一状态反馈组件：加载态、错误态、空状态与缺省项目引导态。
 */
import React from 'react';
import { Button, Empty, Result, Spin } from 'antd';
import { useNavigate } from 'react-router-dom';
import { getErrorMessage } from '@/shared/api/httpClient';
import { useAuth } from '@/shared/auth/AuthContext';

export function LoadingState({
  tip = '数据加载中...',
  fullHeight = false,
}: {
  tip?: string;
  fullHeight?: boolean;
}) {
  return (
    <div className="atp-loading" data-full-height={fullHeight} role="status">
      <Spin size="large" />
      <span>{tip}</span>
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
    <div className="atp-empty">
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={description}>
        {action}
      </Empty>
    </div>
  );
}

export function ProjectRequiredState({ onGoProjects }: { onGoProjects?: () => void }) {
  const { user } = useAuth();
  const navigate = useNavigate();
  const canManageProjects = Boolean(user?.is_admin);
  const handleGoManage = onGoProjects ?? (canManageProjects ? () => navigate('/admin/projects') : undefined);

  return (
    <Result
      status="info"
      title={canManageProjects ? '暂无可用项目' : '暂无有权限访问的项目'}
      subTitle={
        canManageProjects
          ? '工作台所有测试业务均按当前选中项目隔离运行，请前往系统管理后台创建项目并配置成员。'
          : '当前账号尚未被分配任何活跃项目权限，请联系平台管理员在系统管理后台为您授权项目。'
      }
      extra={
        handleGoManage ? (
          <Button type="primary" onClick={handleGoManage}>
            前往系统管理后台 · 项目管理
          </Button>
        ) : null
      }
    />
  );
}
