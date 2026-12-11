/**
 * 测试用例服务端分页列表与筛选面板：支持多条件筛选、稳定排序、跨页选择、批量移动/改类型/审批/归档与复制。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Popconfirm, Select, Space, Table, Tag, Tooltip, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { DERIVED_STATUS_LABELS } from '@/domains/test-management/api/executionApi';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { useCaseExecutionSummary } from '@/domains/test-management/hooks/useCaseExecutionSummary';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { Schemas, TestCaseOut, TestSuiteOut } from '@/shared/api/types';
import { MethodTag, StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

const CASE_TYPES: Array<NonNullable<Schemas['TestCaseBatchUpdate']['case_type']>> = ['manual', 'api', 'web', 'script', 'scenario'];

interface TestCaseTablePanelProps {
  projectId: number;
  items: TestCaseOut[];
  total: number;
  page: number;
  pageSize: number;
  sortBy: string;
  sortOrder: 'asc' | 'desc';
  loading: boolean;
  suites: TestSuiteOut[];
  reviewFilter?: string;
  priorityFilter?: string;
  caseTypeFilter?: string;
  selectedIds: number[];
  onPageChange: (page: number, pageSize: number) => void;
  onSortChange: (sortBy: string, sortOrder: 'asc' | 'desc') => void;
  onKeywordChange: (value: string) => void;
  onReviewFilterChange: (value: string | undefined) => void;
  onPriorityFilterChange: (value: string | undefined) => void;
  onCaseTypeFilterChange: (value: string | undefined) => void;
  onSelectedIdsChange: (ids: number[]) => void;
  onEditCase: (testCase: TestCaseOut) => void;
  onRunSelected: () => void;
}

export function TestCaseTablePanel({
  projectId, items, total, page, pageSize, sortBy, sortOrder, loading, suites,
  reviewFilter, priorityFilter, caseTypeFilter, selectedIds, onPageChange, onSortChange,
  onKeywordChange, onReviewFilterChange, onPriorityFilterChange, onCaseTypeFilterChange,
  onSelectedIdsChange, onEditCase, onRunSelected,
}: TestCaseTablePanelProps) {
  const { message, modal } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [moveSuiteId, setMoveSuiteId] = useState<number | undefined>(undefined);
  const [batchType, setBatchType] = useState<string | undefined>(undefined);
  const summary = useCaseExecutionSummary(projectId, items.map((c) => c.id)).data ?? {};

  const invalidateCases = () => {
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-suites-tree'] });
  };

  const batchPatchMutation = useMutation({
    mutationFn: (patch: { label: string; body: Omit<Schemas['TestCaseBatchUpdate'], 'case_ids'> }) =>
      testManagementApi.batchUpdateCases(projectId, { case_ids: selectedIds, ...patch.body }),
    onSuccess: (res: { updated?: number }, vars) => {
      message.success(`${vars.label}完成：实际更新 ${res?.updated ?? selectedIds.length} 条`);
      setMoveSuiteId(undefined);
      setBatchType(undefined);
      onSelectedIdsChange([]);
      invalidateCases();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchDeleteMutation = useMutation({
    mutationFn: () => testManagementApi.batchDeleteCases(projectId, selectedIds),
    onSuccess: (res: { deleted?: number }) => {
      message.success(`批量归档完成：实际移入回收站 ${res?.deleted ?? selectedIds.length} 条`);
      onSelectedIdsChange([]);
      invalidateCases();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const archiveMutation = useMutation({
    mutationFn: (caseId: number) => testManagementApi.archiveCase(projectId, caseId),
    onSuccess: () => { message.success('已归档用例'); invalidateCases(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const cloneMutation = useMutation({
    mutationFn: (caseId: number) => testManagementApi.cloneCase(projectId, caseId),
    onSuccess: () => { message.success('已复制用例副本'); invalidateCases(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const dirOf = (col: string) => (sortBy === col ? (sortOrder === 'asc' ? 'ascend' : 'descend') : null);
  const confirmBatch = (title: string, actionDesc: string, onOk: () => Promise<unknown>, danger = false) => {
    modal.confirm({
      title,
      content: `即将对跨页已选中的 ${selectedIds.length} 条测试用例${actionDesc}，确认继续？`,
      okText: danger ? '确认删除' : '确认执行',
      okButtonProps: danger ? { danger: true } : undefined,
      cancelText: '取消',
      onOk,
    });
  };

  return (
    <Card size="small">
      <div className="atp-toolbar">
        <Space wrap>
          <Input.Search allowClear placeholder="搜索标题或外部编号" style={{ width: 210 }} onSearch={onKeywordChange} />
          <Select
            allowClear placeholder="类型" style={{ width: 105 }} value={caseTypeFilter} onChange={onCaseTypeFilterChange}
            options={CASE_TYPES.map((t) => ({ value: t, label: t }))}
          />
          <Select
            allowClear placeholder="优先级" style={{ width: 95 }} value={priorityFilter} onChange={onPriorityFilterChange}
            options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ value: p, label: p }))}
          />
          <Select
            allowClear placeholder="审核状态" style={{ width: 115 }} value={reviewFilter} onChange={onReviewFilterChange}
            options={[{ value: 'draft', label: '草稿' }, { value: 'approved', label: '已通过' }, { value: 'rejected', label: '已驳回' }]}
          />
        </Space>
        {selectedIds.length > 0 && (
          <Space wrap>
            <Tag color="blue">跨页已选 {selectedIds.length} 条</Tag>
            <Button size="small" type="link" onClick={() => onSelectedIdsChange([])}>清空选择</Button>
            <Select
              size="small" allowClear placeholder="移动到套件..." style={{ width: 145 }} value={moveSuiteId}
              disabled={batchPatchMutation.isPending}
              onChange={(sid) => {
                if (!sid) { setMoveSuiteId(undefined); return; }
                const targetName = suites.find((s) => s.id === sid)?.name ?? `#${sid}`;
                confirmBatch('确认批量移动用例', `移动到套件「${targetName}」`, () =>
                  batchPatchMutation.mutateAsync({ label: '批量移动', body: { suite_id: sid } }));
              }}
              options={suites.map((s) => ({ value: s.id, label: s.name }))}
            />
            <Select
              size="small" allowClear placeholder="修改类型..." style={{ width: 110 }} value={batchType}
              disabled={batchPatchMutation.isPending}
              onChange={(t) => {
                if (!t) { setBatchType(undefined); return; }
                confirmBatch('确认批量修改类型', `类型统一修改为「${t}」`, () =>
                  batchPatchMutation.mutateAsync({ label: '批量修改类型', body: { case_type: t as NonNullable<Schemas['TestCaseBatchUpdate']['case_type']> } }));
              }}
              options={CASE_TYPES.map((t) => ({ value: t, label: t }))}
            />
            <Button size="small" type="primary" onClick={onRunSelected}>运行所选</Button>
            <Button
              size="small" loading={batchPatchMutation.isPending}
              onClick={() => confirmBatch('确认批量审核通过', '标记为「已通过」', () =>
                batchPatchMutation.mutateAsync({ label: '批量审核通过', body: { review_status: 'approved' } }))}
            >
              批量通过
            </Button>
            <Button
              size="small" danger loading={batchDeleteMutation.isPending}
              onClick={() => confirmBatch('确认批量删除用例', '移入回收站', () => batchDeleteMutation.mutateAsync(), true)}
            >
              批量删除
            </Button>
          </Space>
        )}
      </div>

      <Table
        size="small"
        rowKey="id"
        loading={loading}
        dataSource={items}
        scroll={{ x: 1260 }}
        pagination={{
          current: page, pageSize, total, showSizeChanger: true,
          pageSizeOptions: [10, 20, 50, 100],
          showTotal: (t) => `共 ${t} 条用例`,
          onChange: onPageChange,
        }}
        onChange={(_, __, sorter, extra) => {
          if (extra.action !== 'sort' || Array.isArray(sorter)) return;
          if (sorter.field && sorter.order) onSortChange(String(sorter.field), sorter.order === 'ascend' ? 'asc' : 'desc');
          else onSortChange('external_id', 'asc');
        }}
        rowSelection={{
          selectedRowKeys: selectedIds,
          preserveSelectedRowKeys: true,
          onChange: (keys) => onSelectedIdsChange(keys as number[]),
        }}
        columns={[
          { title: '编号', dataIndex: 'external_id', width: 145, ellipsis: true, sorter: true, sortOrder: dirOf('external_id'), render: (_, r) => r.external_id || `TC-${r.id}` },
          { title: '用例标题', dataIndex: 'title', ellipsis: true, sorter: true, sortOrder: dirOf('title') },
          { title: '类别', dataIndex: 'case_type', width: 80, render: (v: string) => <Tag>{v}</Tag> },
          {
            title: '关联接口', width: 220, ellipsis: true,
            render: (_, r) => {
              const s = summary[r.id];
              const api = s?.linked_api;
              if (api) {
                const extra = (s?.link_count ?? 1) > 1 ? ` +${(s?.link_count ?? 1) - 1}` : '';
                return (
                  <Tooltip title={`${api.method} ${api.path}${api.name ? ` — ${api.name}` : ''}`}>
                    <Space size={4} style={{ maxWidth: 205 }}>
                      <MethodTag method={api.method} />
                      <Typography.Link ellipsis style={{ maxWidth: 135 }} onClick={() => navigate(`/workspace/api-testing?apiId=${api.id}`)}>
                        {api.path}
                      </Typography.Link>
                      {extra ? <Tag style={{ margin: 0 }}>{extra}</Tag> : null}
                    </Space>
                  </Tooltip>
                );
              }
              return (s?.link_count ?? 0) > 0 ? <Tag color="blue">已绑 {s?.link_count} 项</Tag> : <Typography.Text type="secondary">未关联</Typography.Text>;
            },
          },
          {
            title: '最新结论', width: 120,
            render: (_, r) => {
              const d = DERIVED_STATUS_LABELS[summary[r.id]?.derived_status ?? ''];
              return d ? <Tag color={d.color}>{d.label}</Tag> : '—';
            },
          },
          { title: '优先级', dataIndex: 'priority', width: 80, sorter: true, sortOrder: dirOf('priority'), render: (v: string) => <StatusTag value={v} /> },
          { title: '审核状态', dataIndex: 'review_status', width: 90, render: (v: string) => <StatusTag value={v} /> },
          { title: '版本', dataIndex: 'version', width: 65, render: (v: number) => `v${v}` },
          { title: '更新时间', dataIndex: 'updated_at', width: 155, sorter: true, sortOrder: dirOf('updated_at'), render: (v: string) => formatDateTime(v) },
          {
            title: '操作', width: 175, fixed: 'right',
            render: (_, r) => (
              <Space size={2}>
                <Button size="small" type="link" onClick={() => onEditCase(r)}>编辑/审核</Button>
                <Button size="small" type="link" loading={cloneMutation.isPending} onClick={() => cloneMutation.mutate(r.id)}>复制</Button>
                <Popconfirm title="确认归档该用例？归档后可在回收站恢复。" onConfirm={() => archiveMutation.mutate(r.id)}>
                  <Button size="small" type="link" danger>归档</Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />
    </Card>
  );
}
