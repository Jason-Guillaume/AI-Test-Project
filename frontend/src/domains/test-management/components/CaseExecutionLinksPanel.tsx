/**
 * 用例执行绑定：把业务用例关联到接口、业务场景、Web UI 用例、脚本流水线、安全扫描或代码自动化测试（多对多、显式声明覆盖范围与必选策略）。
 * 绑定提供直达专业编辑器/运行器的导航与返回上下文，不支持直接运行的类型明确标注能力标签，绝不提供无效运行按钮。
 */
import { DeleteOutlined, ExportOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Popconfirm, Select, Space, Switch, Table, Tag, Tooltip } from 'antd';
import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ASSET_TYPE_OPTIONS, executionApi, type ExecutionLinkOut } from '@/domains/test-management/api/executionApi';
import { CaseApiLinksBar } from '@/domains/test-management/components/CaseApiLinksBar';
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

const CAPABILITY_TAG: Record<string, { label: string; color: string }> = {
  direct: { label: '直接执行', color: 'cyan' },
  dedicated: { label: '专业执行器', color: 'geekblue' },
  evidence_only: { label: '仅代码证据', color: 'purple' },
  unavailable: { label: '不可用', color: 'error' },
};

function resolveAssetRoute(link: ExecutionLinkOut, returnTo: string): string | null {
  if (!link.asset_available) return null;
  const q = `assetId=${link.asset_id}&returnTo=${encodeURIComponent(returnTo)}`;
  if (link.asset_type === 'api_definition') return `/workspace/api-testing?${q}`;
  if (link.asset_type === 'scenario') return `/workspace/scenarios?${q}`;
  if (link.asset_type === 'web_case') return `/workspace/web-testing?${q}`;
  if (link.asset_type === 'pipeline') return `/workspace/pipelines/${link.asset_id}?returnTo=${encodeURIComponent(returnTo)}`;
  if (link.asset_type === 'security_scan') return `/workspace/security-testing?${q}`;
  if (link.asset_type === 'automation_test') return `/workspace/execution-records?tab=automation-assets&${q}`;
  return null;
}

export function CaseExecutionLinksPanel({ projectId, caseId }: { projectId: number; caseId: number }) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const [assetType, setAssetType] = useState<AssetType>('api_definition');
  const [coverage, setCoverage] = useState<'full' | 'partial'>('full');
  const [isRequired, setIsRequired] = useState(false);
  const key = ['project', projectId, 'execution-links', caseId];
  const links = useQuery({ queryKey: key, queryFn: () => executionApi.listLinks(projectId, caseId) });
  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: key });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'case-api-links', caseId] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'case-history', caseId] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'api-linked-cases'] });
  };
  const create = useMutation({
    mutationFn: (assetId: number) =>
      executionApi.createLink(projectId, caseId, { asset_type: assetType, asset_id: assetId, coverage_role: coverage, is_required: isRequired, note: '' }),
    onSuccess: () => { message.success('已添加执行绑定'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const update = useMutation({
    mutationFn: (v: { id: number; coverage_role?: 'full' | 'partial'; is_required?: boolean }) =>
      executionApi.updateLink(projectId, caseId, v.id, { coverage_role: v.coverage_role, is_required: v.is_required }),
    onSuccess: invalidate,
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (id: number) => executionApi.deleteLink(projectId, caseId, id),
    onSuccess: () => { message.success('已解除绑定'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const returnTo = `${location.pathname}${location.search}`;

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <CaseApiLinksBar projectId={projectId} caseId={caseId} />
      <Alert type="info" showIcon message="仅「完整覆盖」且满足全部「必选」绑定可判定通过；部分覆盖不会误判为完整通过，修改绑定不会追溯改写历史结果。" />
      <Space wrap>
        <Select<AssetType> style={{ width: 150 }} value={assetType} onChange={setAssetType} options={[...ASSET_TYPE_OPTIONS]} aria-label="资产类型" />
        <Select style={{ width: 115 }} value={coverage} onChange={setCoverage} aria-label="覆盖范围"
          options={[{ value: 'full', label: '完整覆盖' }, { value: 'partial', label: '部分覆盖' }]} />
        <Tooltip title="标记为必选后，该绑定必须产生当前版本通过证据，不可被其他替代绑定掩盖">
          <Space size={4}>
            <span>必选</span>
            <Switch size="small" checked={isRequired} onChange={setIsRequired} />
          </Space>
        </Tooltip>
        <RemoteResourceSelect key={assetType} style={{ width: 300 }} placeholder="搜索并选择要绑定的资产" aria-label="选择资产"
          queryKeyPrefix={['project', projectId, 'link-picker', assetType]} fetchPage={fetcher(projectId, assetType)}
          value={undefined} onChange={(v) => create.mutate(Number(v))} />
      </Space>
      <Table<ExecutionLinkOut> rowKey="id" size="small" loading={links.isFetching} dataSource={links.data} pagination={false} scroll={{ x: 780 }}
        locale={{ emptyText: '尚未绑定执行资产' }}
        columns={[
          { title: '类型', width: 115, render: (_, r) => <Tag>{r.asset_type_label}</Tag> },
          { title: '资产', render: (_, r) => (
            <Space size={4} wrap>
              <span>{r.asset_title}</span>
              {r.asset_revision ? <Tag>r{r.asset_revision}</Tag> : null}
              {!r.asset_available ? <Tag color="error">不可用</Tag> : null}
            </Space>
          ) },
          { title: '执行能力', width: 105, render: (_, r) => {
            const cap = CAPABILITY_TAG[r.capability ?? 'unavailable'] ?? CAPABILITY_TAG.unavailable;
            return <Tag color={cap.color}>{cap.label}</Tag>;
          } },
          { title: '覆盖', width: 105, render: (_, r) => (
            <Select size="small" value={r.coverage_role} style={{ width: 90 }} onChange={(v) => update.mutate({ id: r.id, coverage_role: v as 'full' | 'partial' })}
              options={[{ value: 'full', label: '完整' }, { value: 'partial', label: '部分' }]} />
          ) },
          { title: '策略', width: 85, render: (_, r) => (
            <Switch size="small" checked={Boolean(r.is_required)} checkedChildren="必选" unCheckedChildren="替代"
              onChange={(checked) => update.mutate({ id: r.id, is_required: checked })} />
          ) },
          { title: '来源', width: 80, render: (_, r) => ({ manual: '手动', migrated: '迁移', label: '标签' }[r.provenance] ?? r.provenance) },
          { title: '操作', width: 90, render: (_, r) => {
            const target = resolveAssetRoute(r, returnTo);
            return (
              <Space size={2}>
                {target ? (
                  <Tooltip title="打开对应资产页">
                    <Button type="text" size="small" icon={<ExportOutlined />} onClick={() => navigate(target)} aria-label="打开资产页" />
                  </Tooltip>
                ) : null}
                <Popconfirm title="解除该执行绑定？历史结果不受影响。" onConfirm={() => remove.mutate(r.id)}>
                  <Button type="text" size="small" danger icon={<DeleteOutlined />} aria-label="解除绑定" />
                </Popconfirm>
              </Space>
            );
          } },
        ]} />
    </Space>
  );
}
