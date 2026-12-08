/**
 * 安全扫描引擎可用性横幅组件：展示本地引擎探测状态与运行中扫描任务取消入口。
 */
import { ReloadOutlined, StopOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Popconfirm, Space, Spin, Tag } from 'antd';
import { useState } from 'react';
import { securityTestingApi } from '../api/securityTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';

const ENGINE_LABELS: Record<string, string> = {
  builtin_web_checks: '内置 Web 检查',
  owasp_zap: 'OWASP ZAP',
  bandit: 'Bandit (Python)',
  semgrep: 'Semgrep',
  pip_audit: 'pip-audit',
  gitleaks: 'Gitleaks',
};

export function SecurityEnginesBanner({
  projectId,
  isExecuting,
}: {
  projectId: number;
  isExecuting: boolean;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [cancellingRunId, setCancellingRunId] = useState<number | null>(null);
  const enginesKey = ['project', projectId, 'security-testing', 'engines'] as const;

  const enginesQuery = useQuery({
    queryKey: enginesKey,
    queryFn: () => securityTestingApi.getEnginesStatus(projectId),
    enabled: Boolean(projectId),
    refetchInterval: (query) => {
      const hasActive = (query.state.data?.active_runs?.length ?? 0) > 0;
      return isExecuting || hasActive ? 2500 : false;
    },
  });

  const cancelMutation = useMutation({
    mutationFn: (runId: number) => {
      setCancellingRunId(runId);
      return securityTestingApi.cancelRun(projectId, runId);
    },
    onSuccess: (_, runId) => {
      message.success(`已发送取消指令至安全扫描任务 #${runId}`);
      void queryClient.invalidateQueries({ queryKey: enginesKey });
    },
    onError: (err) => message.error(getErrorMessage(err, '取消扫描失败')),
    onSettled: () => setCancellingRunId(null),
  });

  if (enginesQuery.isPending) {
    return (
      <Alert
        type="info"
        showIcon
        message={
          <Space size={8}>
            <Spin size="small" />
            <span>正在探测本机安全测试引擎状态...</span>
          </Space>
        }
      />
    );
  }

  if (enginesQuery.isError) {
    return (
      <Alert
        type="warning"
        showIcon
        message="安全引擎可用性状态获取失败"
        description={getErrorMessage(enginesQuery.error)}
        action={
          <Button size="small" icon={<ReloadOutlined />} onClick={() => void enginesQuery.refetch()}>
            重试
          </Button>
        }
      />
    );
  }

  const engines = Object.entries(enginesQuery.data?.engines ?? {});
  const activeRuns = enginesQuery.data?.active_runs ?? [];

  return (
    <Alert
      type="info"
      showIcon
      message={
        <Space wrap size={8}>
          <span>安全检查引擎状态：</span>
          {engines.length > 0 ? (
            engines.map(([key, info]) => {
              const available = Boolean(info?.installed);
              return (
                <Tag key={key} color={available ? 'success' : 'default'}>
                  {ENGINE_LABELS[key] ?? key}：{available ? '可用' : '未就绪'}
                </Tag>
              );
            })
          ) : (
            <Tag>暂无引擎探测信息</Tag>
          )}
        </Space>
      }
      description={
        activeRuns.length > 0 ? (
          <Space wrap size={8} style={{ marginTop: 4 }}>
            <span>运行中扫描任务：</span>
            {activeRuns.map((runId) => (
              <Popconfirm
                key={runId}
                title={`确认取消安全扫描任务 #${runId}？`}
                onConfirm={() => cancelMutation.mutate(runId)}
              >
                <Button
                  size="small"
                  danger
                  icon={<StopOutlined />}
                  loading={cancelMutation.isPending && cancellingRunId === runId}
                >
                  取消扫描 #{runId}
                </Button>
              </Popconfirm>
            ))}
          </Space>
        ) : undefined
      }
      action={
        <Button
          size="small"
          icon={<ReloadOutlined />}
          loading={enginesQuery.isFetching}
          onClick={() => void enginesQuery.refetch()}
        >
          刷新引擎状态
        </Button>
      }
    />
  );
}
