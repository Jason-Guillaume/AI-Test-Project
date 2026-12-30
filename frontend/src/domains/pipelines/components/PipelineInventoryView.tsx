/**
 * 流水线清单视图：服务端筛选分页、真实项目汇总指标与生命周期变更编排。
 */
import { ReloadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Select, Space, Statistic, Switch, Typography } from 'antd';
import { useSearchParams } from 'react-router-dom';
import { pipelinesApi, type PipelineInventoryItem } from '@/domains/pipelines/api/pipelinesApi';
import { PipelineInventoryTable } from '@/domains/pipelines/components/PipelineInventoryTable';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { GitRepoOut, Schemas } from '@/shared/api/types';
import { ErrorState } from '@/shared/components/StateViews';

interface PipelineInventoryViewProps {
  projectId: number;
  workspaces: GitRepoOut[];
  environments: Schemas['EnvironmentOut'][];
  onOpenDetail: (pipelineId: number, tab?: string) => void;
  onOpenRun: (runId: number) => void;
}

export function PipelineInventoryView({
  projectId, workspaces, environments, onOpenDetail, onOpenRun,
}: PipelineInventoryViewProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const keyword = params.get('q') ?? '';
  const statusFilter = params.get('status') || undefined;
  const scheduledFilter = params.has('scheduled') ? params.get('scheduled') === 'true' : undefined;
  const includeArchived = params.get('archived') === 'true';
  const page = Math.max(1, parseInt(params.get('page') ?? '', 10) || 1);
  const pageSize = Math.min(100, Math.max(1, parseInt(params.get('size') ?? '', 10) || 20));
  function update(key: string, value: string | boolean | number | undefined, nextPage = 1) {
    const next = new URLSearchParams(params);
    if (value === undefined || value === '') next.delete(key);
    else next.set(key, String(value));
    next.set('page', String(nextPage));
    setParams(next, { replace: true });
  }

  const invKey = ['project', projectId, 'pipelines-inventory'];
  const inventoryQuery = useQuery({
    queryKey: [...invKey, { keyword, statusFilter, scheduledFilter, includeArchived, page, pageSize }],
    queryFn: () =>
      pipelinesApi.listInventory(projectId, {
        keyword: keyword.trim() || undefined,
        status: statusFilter,
        scheduled: scheduledFilter,
        include_archived: includeArchived,
        page,
        page_size: pageSize,
      }),
    enabled: Boolean(projectId),
    staleTime: 0,
    refetchInterval: query => query.state.data?.items?.some(row =>
      ['queued', 'running'].includes(row.latest_run?.status ?? '')) ? 3000 : false,
  });

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: invKey });
    void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) });
  };

  const triggerMutation = useMutation({
    mutationFn: (item: PipelineInventoryItem) =>
      pipelinesApi.triggerPipeline(projectId, item.id, {
        branch: item.schedule_branch || '',
        environment_id: item.schedule_environment_id ?? null,
        trigger_source: 'manual',
        priority: 50,
        use_draft: false,
      }),
    onSuccess: (run) => {
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'pipeline-runs', run.pipeline_id] });
      message.success(`已触发流水线运行 #${run.id}`);
      refreshAll();
      onOpenRun(run.id);
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const duplicateMutation = useMutation({
    mutationFn: (id: number) => pipelinesApi.duplicatePipeline(projectId, id),
    onSuccess: (copy) => { message.success(`已复制为禁用草稿「${copy.name}」`); refreshAll(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const toggleScheduleMutation = useMutation({
    mutationFn: ({ id, enabled }: { id: number; enabled: boolean }) =>
      pipelinesApi.savePipeline(projectId, id, { schedule_enabled: enabled }),
    onSuccess: () => { message.success('定时开关已更新'); refreshAll(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const archiveMutation = useMutation({
    mutationFn: ({ id, cancelActive }: { id: number; cancelActive: boolean }) =>
      pipelinesApi.archivePipeline(projectId, id, cancelActive),
    onSuccess: (res) => {
      message.success(
        res.cancelled_run_ids.length
          ? `流水线已归档，并取消了 ${res.cancelled_run_ids.length} 个活跃运行`
          : '流水线已归档（定时已关闭，历史运行与报告链接全部保留）',
      );
      refreshAll();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const restoreMutation = useMutation({
    mutationFn: (id: number) => pipelinesApi.restorePipeline(projectId, id),
    onSuccess: () => { message.success('流水线已恢复（定时保持关闭，请确认配置后再启用）'); refreshAll(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (inventoryQuery.isError) return <ErrorState error={inventoryQuery.error} onRetry={inventoryQuery.refetch} />;
  const summary = inventoryQuery.data?.summary;

  return (
    <Space direction="vertical" size={14} style={{ width: '100%' }}>
      <div className="atp-metrics atp-surface">
        <Statistic title="活跃流水线" value={summary?.total ?? 0} />
        <Statistic title="定时已启用" value={summary?.scheduled_enabled ?? 0} />
        <Statistic title="运行中" value={summary?.running ?? 0} />
        <Statistic title="近 7 天失败" value={summary?.recent_failures ?? 0} />
        <Statistic title="已归档" value={summary?.archived ?? 0} />
      </div>
      <Card size="small">
        <Space wrap style={{ marginBottom: 12 }}>
          <Input.Search
            allowClear
            style={{ width: 260 }}
            placeholder="搜索名称、仓库地址或分支"
            defaultValue={keyword}
            onSearch={val => update('q', val)}
          />
          <Select
            allowClear
            style={{ width: 130 }}
            placeholder="状态"
            value={statusFilter}
            onChange={(val) => { update('status', val); }}
            options={[{ value: 'draft', label: '草稿' }, { value: 'published', label: '已发布' }, { value: 'archived', label: '已归档' }]}
          />
          <Select
            allowClear
            style={{ width: 130 }}
            placeholder="定时调度"
            value={scheduledFilter}
            onChange={(val) => { update('scheduled', val); }}
            options={[{ value: true, label: '已启用定时' }, { value: false, label: '未启用定时' }]}
          />
          <Space size={6}>
            <Typography.Text type="secondary">显示已归档</Typography.Text>
            <Switch size="small" checked={includeArchived} onChange={(c) => { update('archived', c); }} />
          </Space>
          <Button icon={<ReloadOutlined />} onClick={refreshAll} loading={inventoryQuery.isFetching}>刷新</Button>
        </Space>
        <PipelineInventoryTable
          items={inventoryQuery.data?.items ?? []}
          total={inventoryQuery.data?.total ?? 0}
          page={page}
          pageSize={pageSize}
          loading={inventoryQuery.isFetching}
          workspaces={workspaces}
          environments={environments}
          togglingSchedule={toggleScheduleMutation.isPending}
          archiving={archiveMutation.isPending}
          onPageChange={(p, ps) => { update('size', ps, ps !== pageSize ? 1 : p); }}
          onOpenDetail={onOpenDetail}
          onOpenRun={onOpenRun}
          onTrigger={(item) => triggerMutation.mutate(item)}
          onDuplicate={(id) => duplicateMutation.mutate(id)}
          onToggleSchedule={(id, enabled) => toggleScheduleMutation.mutate({ id, enabled })}
          onArchive={(id, cancelActive) => archiveMutation.mutate({ id, cancelActive })}
          onRestore={(id) => restoreMutation.mutate(id)}
        />
      </Card>
    </Space>
  );
}
