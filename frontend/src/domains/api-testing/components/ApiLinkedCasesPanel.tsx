/**
 * 接口关联用例面板：在「接口测试」与「接口管理」下统一展示某接口绑定的全部测试用例，
 * 支持自然编号排序、在此接口下直接补充用例、按路径自动扫描归并本接口用例、以及一键载入到请求调试台。
 */
import { ApiOutlined, PlusOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { DERIVED_STATUS_LABELS } from '@/domains/test-management/api/executionApi';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { TestCaseDetailDrawer, type CaseCreateDefaults } from '@/domains/test-management/components/TestCaseDetailDrawer';
import { useCaseExecutionSummary } from '@/domains/test-management/hooks/useCaseExecutionSummary';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiDefinitionOut, TestCaseOut } from '@/shared/api/types';
import { MethodTag, StatusTag } from '@/shared/components/StatusTag';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';

interface ApiLinkedCasesPanelProps {
  projectId: number;
  apiDef: ApiDefinitionOut;
  onLoadToWorkbench?: (testCase: TestCaseOut) => void;
}

export function ApiLinkedCasesPanel({ projectId, apiDef, onLoadToWorkbench }: ApiLinkedCasesPanelProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState('');
  const [priority, setPriority] = useState<string | undefined>(undefined);
  const [editingCase, setEditingCase] = useState<TestCaseOut | null>(null);
  const [createDefaults, setCreateDefaults] = useState<CaseCreateDefaults | null>(null);

  const suitesQuery = useQuery({
    queryKey: queryKeys.testManagement.suites(projectId),
    queryFn: () => testManagementApi.listSuites(projectId),
    enabled: Boolean(projectId),
  });

  const casesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId, {
      api_definition_id: apiDef.id,
      page,
      pageSize,
      keyword,
      priority,
      sortBy: 'external_id',
      sortOrder: 'asc',
    }),
    queryFn: () =>
      testManagementApi.listCases(projectId, {
        api_definition_id: apiDef.id,
        page,
        page_size: pageSize,
        keyword: keyword || undefined,
        priority,
        sort_by: 'external_id',
        sort_order: 'asc',
      }),
    enabled: Boolean(projectId && apiDef.id),
    placeholderData: keepPreviousData,
  });

  const autoBindMutation = useMutation({
    mutationFn: () =>
      testManagementApi.autoBindApis(projectId, {
        api_definition_id: apiDef.id,
        include_descendants: true,
        set_case_type_api: true,
        overwrite_existing: false,
      }),
    onSuccess: (res) => {
      message.success(
        `共扫描 ${res.scanned} 条用例，命中 ${res.matched} 条，更新 ${res.updated} 条（已绑定 ${res.already_bound} / 歧义 ${res.ambiguous}）`,
      );
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    },
    onError: (e) => message.error(getErrorMessage(e, '自动扫描关联失败')),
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
          <Input.Search
            allowClear
            placeholder="搜索关联用例标题或编号"
            style={{ width: 210 }}
            onSearch={(v) => { setKeyword(v); setPage(1); }}
          />
          <Select
            allowClear
            placeholder="优先级"
            style={{ width: 95 }}
            value={priority}
            onChange={(v) => { setPriority(v); setPage(1); }}
            options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ value: p, label: p }))}
          />
        </Space>
        <Space wrap>
          <Popconfirm
            title={`自动扫描项目中路径匹配 ${apiDef.method} ${apiDef.path} 的未绑定用例并归并到本接口？`}
            onConfirm={() => autoBindMutation.mutate()}
          >
            <Button size="small" icon={<ApiOutlined />} loading={autoBindMutation.isPending}>
              自动匹配本接口用例
            </Button>
          </Popconfirm>
          <Button
            size="small"
            type="primary"
            icon={<PlusOutlined />}
            onClick={() =>
              setCreateDefaults({
                case_type: 'api',
                api_definition_id: apiDef.id,
                title: `${apiDef.name} - `,
              })
            }
          >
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
        scroll={{ x: 760 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (t) => `共 ${t} 条关联用例`,
          onChange: (nextPage, nextSize) => { setPage(nextSize !== pageSize ? 1 : nextPage); setPageSize(nextSize); },
        }}
        columns={[
          { title: '编号', dataIndex: 'external_id', width: 135, ellipsis: true, render: (_, r) => r.external_id || `TC-${r.id}` },
          { title: '用例标题', dataIndex: 'title', ellipsis: true },
          { title: '优先级', dataIndex: 'priority', width: 75, render: (v: string) => <StatusTag value={v} /> },
          { title: '审核', dataIndex: 'review_status', width: 85, render: (v: string) => <StatusTag value={v} /> },
          {
            title: '最新结论',
            width: 110,
            render: (_, r) => {
              const d = DERIVED_STATUS_LABELS[summary[r.id]?.derived_status ?? ''];
              return d ? <Tag color={d.color}>{d.label}</Tag> : '—';
            },
          },
          {
            title: '操作',
            width: onLoadToWorkbench ? 155 : 90,
            fixed: 'right',
            render: (_, r) => (
              <Space size={2}>
                <Button size="small" type="link" onClick={() => setEditingCase(r)}>编辑</Button>
                {onLoadToWorkbench && (
                  <Button size="small" type="link" icon={<ThunderboltOutlined />} onClick={() => onLoadToWorkbench(r)}>
                    载入调试
                  </Button>
                )}
              </Space>
            ),
          },
        ]}
      />

      <TestCaseDetailDrawer
        projectId={projectId}
        testCase={editingCase}
        createDefaults={createDefaults}
        suites={suitesQuery.data ?? []}
        onClose={() => { setEditingCase(null); setCreateDefaults(null); }}
      />
    </Card>
  );
}
