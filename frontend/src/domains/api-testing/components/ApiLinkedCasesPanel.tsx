/**
 * 接口关联用例面板：在「接口测试」与「接口管理」下统一展示某接口绑定的全部测试用例，
 * 支持自然编号排序与分页、安全预览自动匹配、单条/批量解绑与改绑、点击直达用例详情、以及一键用 AI 分析。
 */
import { ApiOutlined, PlusOutlined, RobotOutlined, SwapOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Popconfirm, Select, Space, Table, Tag, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ApiAutoBindPreviewModal } from '@/domains/api-testing/components/ApiAutoBindPreviewModal';
import { ApiRebindModal } from '@/domains/api-testing/components/ApiRebindModal';
import { apiMatchingApi } from '@/domains/test-management/api/apiMatchingApi';
import { DERIVED_STATUS_LABELS } from '@/domains/test-management/api/executionApi';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { TestCaseDetailDrawer, type CaseCreateDefaults } from '@/domains/test-management/components/TestCaseDetailDrawer';
import { useCaseExecutionSummary } from '@/domains/test-management/hooks/useCaseExecutionSummary';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiDefinitionOut, TestCaseOut } from '@/shared/api/types';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';
import { MethodTag, StatusTag } from '@/shared/components/StatusTag';

interface ApiLinkedCasesPanelProps {
  projectId: number;
  apiDef: ApiDefinitionOut;
  onLoadToWorkbench?: (testCase: TestCaseOut) => void;
}

export function ApiLinkedCasesPanel({ projectId, apiDef, onLoadToWorkbench }: ApiLinkedCasesPanelProps) {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState('');
  const [priority, setPriority] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [editingCase, setEditingCase] = useState<TestCaseOut | null>(null);
  const [createDefaults, setCreateDefaults] = useState<CaseCreateDefaults | null>(null);
  const [autoBindOpen, setAutoBindOpen] = useState(false);
  const [rebindIds, setRebindIds] = useState<number[] | null>(null);

  useEffect(() => { setSelectedIds([]); setPage(1); }, [apiDef.id, projectId]);

  const suitesQuery = useQuery({
    queryKey: queryKeys.testManagement.suites(projectId),
    queryFn: () => testManagementApi.listSuites(projectId),
    enabled: Boolean(projectId),
  });

  const casesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId, {
      api_definition_id: apiDef.id, page, pageSize, keyword, priority, sortBy: 'external_id', sortOrder: 'asc',
    }),
    queryFn: () =>
      testManagementApi.listCases(projectId, {
        api_definition_id: apiDef.id, page, page_size: pageSize,
        keyword: keyword || undefined, priority, sort_by: 'external_id', sort_order: 'asc',
      }),
    enabled: Boolean(projectId && apiDef.id),
    placeholderData: keepPreviousData,
  });

  const linkMetaQuery = useQuery({
    queryKey: ['project', projectId, 'api-linked-cases', apiDef.id],
    queryFn: () => apiMatchingApi.getApiLinkedCases(projectId, apiDef.id),
    enabled: Boolean(projectId && apiDef.id),
  });

  const linkMetaByCase = useMemo(
    () => Object.fromEntries((linkMetaQuery.data ?? []).map((item) => [item.case_id, item])),
    [linkMetaQuery.data],
  );

  const invalidateLinks = () => {
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'api-linked-cases', apiDef.id] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'case-api-links'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'execution-links'] });
  };

  const unbindMutation = useMutation({
    mutationFn: (caseIds: number[]) => apiMatchingApi.unbindApiLinkedCases(projectId, apiDef.id, { case_ids: caseIds }),
    onSuccess: (res) => {
      message.success(`已解除关联 ${res.updated} 条（跳过 ${res.skipped} / 失效 ${res.stale}）`);
      setSelectedIds((prev) => prev.filter((id) => !(res.affected_case_ids ?? []).includes(id)));
      invalidateLinks();
    },
    onError: (e) => message.error(getErrorMessage(e, '解除关联失败')),
  });

  const rebindMutation = useMutation({
    mutationFn: (p: { caseIds: number[]; target_api_definition_id: number; set_as_primary: boolean; remove_source_link: boolean; note: string }) =>
      apiMatchingApi.rebindApiLinkedCases(projectId, apiDef.id, {
        case_ids: p.caseIds, target_api_definition_id: p.target_api_definition_id,
        set_as_primary: p.set_as_primary, remove_source_link: p.remove_source_link, note: p.note,
      }),
    onSuccess: (res) => {
      message.success(`改绑完成：更新 ${res.updated} 条（跳过 ${res.skipped} / 失效 ${res.stale}）`);
      setRebindIds(null);
      setSelectedIds([]);
      invalidateLinks();
    },
    onError: (e) => message.error(getErrorMessage(e, '改绑接口失败')),
  });

  useEffect(() => {
    if (casesQuery.data === undefined || casesQuery.isPlaceholderData) return;
    const maxPage = Math.max(1, Math.ceil(casesQuery.data.total / pageSize));
    if (page > maxPage) setPage(maxPage);
  }, [casesQuery.data, casesQuery.isPlaceholderData, page, pageSize]);

  const items = casesQuery.data?.items ?? [];
  const total = casesQuery.data?.total ?? 0;
  const summary = useCaseExecutionSummary(projectId, items.map((c) => c.id)).data ?? {};

  if (casesQuery.isError && !casesQuery.data) {
    return <Card size="small"><ErrorState error={casesQuery.error} onRetry={casesQuery.refetch} /></Card>;
  }

  return (
    <Card size="small">
      <div className="atp-toolbar">
        <Space wrap>
          <MethodTag method={apiDef.method} />
          <Tag>{apiDef.path}</Tag>
          <Input.Search allowClear placeholder="搜索关联用例标题或编号" style={{ width: 205 }} onSearch={(v) => { setKeyword(v); setPage(1); }} />
          <Select
            allowClear placeholder="优先级" style={{ width: 92 }} value={priority}
            onChange={(v) => { setPriority(v); setPage(1); }}
            options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ value: p, label: p }))}
          />
        </Space>
        <Space wrap>
          {selectedIds.length > 0 && (
            <>
              <Button size="small" icon={<SwapOutlined />} onClick={() => setRebindIds(selectedIds)}>批量改绑 ({selectedIds.length})</Button>
              <Popconfirm title={`确认解除选中的 ${selectedIds.length} 条用例与本接口的关联？`} onConfirm={() => unbindMutation.mutate(selectedIds)}>
                <Button size="small" danger loading={unbindMutation.isPending}>批量解绑</Button>
              </Popconfirm>
            </>
          )}
          <Button size="small" icon={<RobotOutlined />} onClick={() => navigate(`/workspace/ai/workbench?context_type=api_definition&context_ids=${apiDef.id}&recursive=0`)}>
            用 AI 分析
          </Button>
          <Button size="small" icon={<ApiOutlined />} onClick={() => setAutoBindOpen(true)}>自动匹配本接口用例</Button>
          <Button size="small" type="primary" icon={<PlusOutlined />} onClick={() => setCreateDefaults({ case_type: 'api', api_definition_id: apiDef.id, title: `${apiDef.name} - ` })}>
            补充接口用例
          </Button>
        </Space>
      </div>

      <Table
        size="small"
        rowKey="id"
        loading={casesQuery.isFetching}
        dataSource={items}
        locale={{ emptyText: <EmptyState description="当前接口暂无关联用例，可点击「补充接口用例」或「自动匹配本接口用例」" /> }}
        scroll={{ x: 900 }}
        rowSelection={{
          selectedRowKeys: selectedIds,
          preserveSelectedRowKeys: true,
          onChange: (keys) => setSelectedIds(keys.map(Number)),
        }}
        pagination={{
          current: page, pageSize, total, showSizeChanger: true,
          showTotal: (t) => `共 ${t} 条关联用例`,
          onChange: (nextPage, nextSize) => { setPage(nextSize !== pageSize ? 1 : nextPage); setPageSize(nextSize); },
        }}
        columns={[
          {
            title: '编号', dataIndex: 'external_id', width: 130, ellipsis: true,
            render: (_, r) => (
              <Typography.Link onClick={() => navigate(`/workspace/test-cases?case_id=${r.id}`)}>
                {r.external_id || `TC-${r.id}`}
              </Typography.Link>
            ),
          },
          {
            title: '用例标题', dataIndex: 'title', ellipsis: true,
            render: (v: string, r) => <Typography.Link onClick={() => setEditingCase(r)}>{v}</Typography.Link>,
          },
          {
            title: '绑定角色', width: 110,
            render: (_, r) => {
              const meta = linkMetaByCase[r.id];
              const isPrimary = meta ? meta.is_primary : r.api_definition_id === apiDef.id;
              return <Tag color={isPrimary ? 'blue' : 'default'}>{isPrimary ? '主绑定' : '辅助关联'}</Tag>;
            },
          },
          { title: '优先级', dataIndex: 'priority', width: 70, render: (v: string) => <StatusTag value={v} /> },
          { title: '审核', dataIndex: 'review_status', width: 80, render: (v: string) => <StatusTag value={v} /> },
          {
            title: '最新结论', width: 100,
            render: (_, r) => {
              const d = DERIVED_STATUS_LABELS[summary[r.id]?.derived_status ?? ''];
              return d ? <Tag color={d.color}>{d.label}</Tag> : '—';
            },
          },
          {
            title: '操作', width: onLoadToWorkbench ? 235 : 175, fixed: 'right',
            render: (_, r) => (
              <Space size={2}>
                <Button size="small" type="link" onClick={() => setEditingCase(r)}>编辑</Button>
                {onLoadToWorkbench && (
                  <Button size="small" type="link" icon={<ThunderboltOutlined />} onClick={() => onLoadToWorkbench(r)}>
                    调试
                  </Button>
                )}
                <Button size="small" type="link" onClick={() => setRebindIds([r.id])}>改绑</Button>
                <Popconfirm title="确认解除与本接口的关联？" onConfirm={() => unbindMutation.mutate([r.id])}>
                  <Button size="small" type="link" danger loading={unbindMutation.isPending}>解绑</Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />

      <ApiAutoBindPreviewModal
        projectId={projectId} open={autoBindOpen}
        scope={{ api_definition_id: apiDef.id, titleLabel: `${apiDef.method} ${apiDef.path}` }}
        onClose={() => setAutoBindOpen(false)} onApplied={invalidateLinks}
      />
      <ApiRebindModal
        projectId={projectId} open={Boolean(rebindIds)} currentApiId={apiDef.id}
        caseCount={rebindIds?.length ?? 0} loading={rebindMutation.isPending}
        onCancel={() => setRebindIds(null)}
        onSubmit={(payload) => { if (rebindIds) rebindMutation.mutate({ caseIds: rebindIds, ...payload }); }}
      />
      <TestCaseDetailDrawer
        projectId={projectId} testCase={editingCase} createDefaults={createDefaults}
        suites={suitesQuery.data ?? []} onClose={() => { setEditingCase(null); setCreateDefaults(null); }}
      />
    </Card>
  );
}
