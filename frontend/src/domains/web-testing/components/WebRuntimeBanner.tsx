/**
 * Playwright 浏览器运行态状态横幅组件：展示可用引擎、并发槽位与运行中任务取消入口。
 */
import { ReloadOutlined, StopOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Popconfirm, Space, Spin, Tag } from 'antd';
import { useState } from 'react';
import { webTestingApi } from '../api/webTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';

export function WebRuntimeBanner({
  projectId,
  isExecuting,
}: {
  projectId: number;
  isExecuting: boolean;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [cancellingRunId, setCancellingRunId] = useState<number | null>(null);
  const runtimeKey = ['project', projectId, 'web-testing', 'runtime'] as const;

  const runtimeQuery = useQuery({
    queryKey: runtimeKey,
    queryFn: () => webTestingApi.getRuntimeStatus(projectId),
    enabled: Boolean(projectId),
    refetchInterval: (query) => {
      const hasActive = (query.state.data?.active_runs?.length ?? 0) > 0;
      return isExecuting || hasActive ? 2500 : false;
    },
  });

  const cancelMutation = useMutation({
    mutationFn: (runId: number) => {
      setCancellingRunId(runId);
      return webTestingApi.cancelRun(projectId, runId);
    },
    onSuccess: (_, runId) => {
      message.success(`已发送取消信号给运行任务 #${runId}`);
      void queryClient.invalidateQueries({ queryKey: runtimeKey });
    },
    onError: (err) => message.error(getErrorMessage(err, '取消执行失败')),
    onSettled: () => setCancellingRunId(null),
  });

  if (runtimeQuery.isPending) {
    return (
      <Alert
        type="info"
        showIcon
        message={
          <Space size={8}>
            <Spin size="small" />
            <span>正在探测 Playwright 浏览器运行环境...</span>
          </Space>
        }
      />
    );
  }

  if (runtimeQuery.isError) {
    return (
      <Alert
        type="warning"
        showIcon
        message="无法获取浏览器运行态状态"
        description={getErrorMessage(runtimeQuery.error)}
        action={
          <Button size="small" icon={<ReloadOutlined />} onClick={() => void runtimeQuery.refetch()}>
            重试
          </Button>
        }
      />
    );
  }

  const data = runtimeQuery.data;
  const browsers = Object.entries(data?.browsers ?? {});
  const activeRuns = data?.active_runs ?? [];
  const anyInstalled = browsers.some(([, info]) => Boolean(info?.installed));

  return (
    <Alert
      type={anyInstalled ? 'info' : 'warning'}
      showIcon
      message={
        <Space wrap size={8}>
          <span>浏览器引擎状态：</span>
          {browsers.length > 0 ? (
            browsers.map(([name, info]) => {
              const ok = Boolean(info?.installed);
              return (
                <Tag key={name} color={ok ? 'success' : 'default'}>
                  {name}：{ok ? '已就绪' : '未安装'}
                </Tag>
              );
            })
          ) : (
            <Tag>暂无可用引擎信息</Tag>
          )}
          <Tag color={activeRuns.length > 0 ? 'processing' : 'default'}>
            并发占用：{activeRuns.length} / {data?.max_concurrency ?? 0}
          </Tag>
        </Space>
      }
      description={
        activeRuns.length > 0 ? (
          <Space wrap size={8} style={{ marginTop: 4 }}>
            <span>运行中任务：</span>
            {activeRuns.map((runId) => (
              <Popconfirm
                key={runId}
                title={`确认取消正在执行的任务 #${runId}？`}
                onConfirm={() => cancelMutation.mutate(runId)}
              >
                <Button
                  size="small"
                  danger
                  icon={<StopOutlined />}
                  loading={cancelMutation.isPending && cancellingRunId === runId}
                >
                  取消任务 #{runId}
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
          loading={runtimeQuery.isFetching}
          onClick={() => void runtimeQuery.refetch()}
        >
          刷新状态
        </Button>
      }
    />
  );
}
