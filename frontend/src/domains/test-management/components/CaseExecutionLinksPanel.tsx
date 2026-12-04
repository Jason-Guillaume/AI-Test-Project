/**
 * 用例执行绑定：把业务用例关联到接口、业务场景、Web UI 用例、脚本流水线、安全扫描或代码自动化测试（多对多、显式声明覆盖范围）。
 * 绑定只说明“由哪个真实执行器验证”；只有接口与业务场景可在用例运行中直接执行，其余类型在对应专业页面执行或以结果证据计入。
 */
import { DeleteOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { useState } from 'react';
import { ASSET_TYPE_OPTIONS, executionApi, type ExecutionLinkOut } from '@/domains/test-management/api/executionApi';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import { RemoteResourceSelect } from '@/shared/components/RemoteResourceSelect';

type AssetType = (typeof ASSET_TYPE_OPTIONS)[number]['value'];
interface Row { id: number; name?: string; title?: string; method?: string; path?: string; canonical_key?: string; display_name?: string }

const SOURCES: Record<AssetType, { url: (p: number) => string; paged: boolean; extra?: Record<string, unknown> }> = {
  api_definition: { url: (p) => `/projects/${p}/apis`, paged: true },
  scenario: { url: (p) => `/projects/${p}/scenarios`, paged: false },
  web_case: { url: (p) => `/projects/${p}/test-cases`, paged: true, extra: { case_type: 'web' } },
  pipeline: { url: (p) => `/projects/${p}/pipelines/inventory`, paged: true },
  security_scan: { url: (p) => `/projects/${p}/security-scans`, paged: false },
  automation_test: { url: (p) => `/projects/${p}/automation-tests`, paged: true },
};

const label = (r: Row) => (r.method ? `${r.method} ${r.path ?? r.name}` : r.display_name || r.canonical_key || r.title || r.name || `#${r.id}`);

function fetcher(projectId: number, type: AssetType) {
  const src = SOURCES[type];
  return async (params: { page: number; page_size: number; keyword?: string }) => {
    if (src.paged) {
      const data = (await httpClient.get<{ items: Row[]; total: number }>(src.url(projectId), { params: { ...params, ...src.extra } })).data;
      return { items: data.items.map((r) => ({ value: r.id, label: `#${r.id} ${label(r)}` })), total: data.total };
    }
    const all = (await httpClient.get<Row[]>(src.url(projectId))).data ?? [];
    const kw = params.keyword?.toLowerCase();
    const rows = kw ? all.filter((r) => label(r).toLowerCase().includes(kw)) : all;
    const start = (params.page - 1) * params.page_size;
    return { items: rows.slice(start, start + params.page_size).map((r) => ({ value: r.id, label: `#${r.id} ${label(r)}` })), total: rows.length };
  };
}

const EXECUTOR_LABEL: Record<string, string> = { api: '可直接运行', scenario: '可直接运行', dedicated: '专业页面执行', evidence: '代码结果证据' };

export function CaseExecutionLinksPanel({ projectId, caseId }: { projectId: number; caseId: number }) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [assetType, setAssetType] = useState<AssetType>('api_definition');
  const [coverage, setCoverage] = useState<'full' | 'partial'>('full');
  const key = ['project', projectId, 'execution-links', caseId];
  const links = useQuery({ queryKey: key, queryFn: () => executionApi.listLinks(projectId, caseId) });
  const invalidate = () => void queryClient.invalidateQueries({ queryKey: key });
  const create = useMutation({
    mutationFn: (assetId: number) => executionApi.createLink(projectId, caseId, { asset_type: assetType, asset_id: assetId, coverage_role: coverage, note: '' }),
    onSuccess: () => { message.success('已添加执行绑定'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const update = useMutation({
    mutationFn: (v: { id: number; coverage_role: 'full' | 'partial' }) => executionApi.updateLink(projectId, caseId, v.id, { coverage_role: v.coverage_role }),
    onSuccess: invalidate,
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (id: number) => executionApi.deleteLink(projectId, caseId, id),
    onSuccess: () => { message.success('已解除绑定'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Alert type="info" showIcon message="未绑定任何可执行资产的用例按手工执行登记结果；接口定义本身不等于完整的自动化测试。" />
      <Space wrap>
        <Select<AssetType> style={{ width: 160 }} value={assetType} onChange={setAssetType} options={[...ASSET_TYPE_OPTIONS]} aria-label="资产类型" />
        <Select style={{ width: 120 }} value={coverage} onChange={setCoverage} aria-label="覆盖范围"
          options={[{ value: 'full', label: '完整覆盖' }, { value: 'partial', label: '部分覆盖' }]} />
        <RemoteResourceSelect key={assetType} style={{ width: 340 }} placeholder="搜索并选择要绑定的资产" aria-label="选择资产"
          queryKeyPrefix={['project', projectId, 'link-picker', assetType]} fetchPage={fetcher(projectId, assetType)}
          value={undefined} onChange={(v) => create.mutate(Number(v))} />
      </Space>
      <Table<ExecutionLinkOut> rowKey="id" size="small" loading={links.isFetching} dataSource={links.data} pagination={false}
        locale={{ emptyText: '尚未绑定执行资产' }}
        columns={[
          { title: '类型', width: 120, render: (_, r) => <Tag>{r.asset_type_label}</Tag> },
          { title: '资产', render: (_, r) => (
            <Space size={4}>
              <span>{r.asset_title}</span>
              {r.asset_revision ? <Tag>v{r.asset_revision}</Tag> : null}
              {!r.asset_available ? <Tag color="error">不可用</Tag> : null}
            </Space>
          ) },
          { title: '执行方式', width: 110, render: (_, r) => EXECUTOR_LABEL[r.executor] ?? '不支持' },
          { title: '覆盖', width: 120, render: (_, r) => (
            <Select size="small" value={r.coverage_role} style={{ width: 100 }} onChange={(v) => update.mutate({ id: r.id, coverage_role: v as 'full' | 'partial' })}
              options={[{ value: 'full', label: '完整' }, { value: 'partial', label: '部分' }]} />
          ) },
          { title: '来源', width: 90, render: (_, r) => ({ manual: '手动', migrated: '迁移', label: '结果标签' }[r.provenance] ?? r.provenance) },
          { title: '', width: 50, render: (_, r) => (
            <Popconfirm title="解除该执行绑定？历史结果不受影响。" onConfirm={() => remove.mutate(r.id)}>
              <Button type="text" size="small" danger icon={<DeleteOutlined />} aria-label="解除绑定" />
            </Popconfirm>
          ) },
        ]} />
    </Space>
  );
}
