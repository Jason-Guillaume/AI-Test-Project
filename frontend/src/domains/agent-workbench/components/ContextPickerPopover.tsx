/**
 * 共享上下文资产选择浮层（供首页对话、工作台和全局助手统一复用）：
 * 通过服务端搜索与分页挂载需求、测试点、用例、接口、业务场景或知识文档，超过首页的记录同样可选。
 * 知识库检索范围在「设置 → 知识检索」中配置，这里只挂载需要聚焦分析的具体资产。
 */
import { PlusOutlined } from '@ant-design/icons';
import { Button, Popover, Select, Space, Typography } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { httpClient } from '@/shared/api/httpClient';
import { RemoteResourceSelect, type RemoteSelectOption } from '@/shared/components/RemoteResourceSelect';
import type { ContextReferenceItem } from '@/shared/context/PageContext';
interface AssetRow {
  id: number;
  name?: string;
  title?: string;
  method?: string;
  path?: string;
  version?: number;
  current_version?: number;
}
type AssetKind = 'requirement' | 'test_point' | 'test_case' | 'api_definition' | 'scenario' | 'knowledge_document';
interface KindSpec {
  label: string;
  url: (projectId: number) => string;
  /** 后端已支持 page/page_size/keyword 分页搜索；否则取完整列表在本地过滤分页 */
  paged: boolean;
}
const KIND_SPECS: Record<AssetKind, KindSpec> = {
  requirement: { label: '需求', url: (p) => `/projects/${p}/test-requirements`, paged: true },
  test_point: { label: '测试点', url: (p) => `/projects/${p}/test-points`, paged: true },
  test_case: { label: '用例', url: (p) => `/projects/${p}/test-cases`, paged: true },
  api_definition: { label: '接口', url: (p) => `/projects/${p}/apis`, paged: true },
  scenario: { label: '业务场景', url: (p) => `/projects/${p}/scenarios`, paged: false },
  knowledge_document: { label: '知识文档', url: (p) => `/projects/${p}/knowledge/documents`, paged: false },
};
function rowTitle(row: AssetRow): string {
  const base = row.title ?? row.name ?? row.path ?? `#${row.id}`;
  return row.method ? `${row.method} ${base}` : base;
}
function rowRevision(row: AssetRow): number | undefined {
  return row.version ?? row.current_version;
}
interface ContextPickerPopoverProps {
  projectId: number;
  onAttach: (item: ContextReferenceItem) => void;
}
export function ContextPickerPopover({ projectId, onAttach }: ContextPickerPopoverProps) {
  const [open, setOpen] = useState(false);
  const [assetType, setAssetType] = useState<AssetKind>('test_case');
  const rowsById = useRef(new Map<number, AssetRow>());
  // 切换项目或资产类型时丢弃缓存的候选记录，避免把其他项目的资产挂进对话
  useEffect(() => {
    rowsById.current = new Map();
  }, [projectId, assetType]);
  const spec = KIND_SPECS[assetType];
  async function fetchPage(params: { page: number; page_size: number; keyword?: string }) {
    let rows: AssetRow[];
    let total: number;
    if (spec.paged) {
      const resp = await httpClient.get<{ items: AssetRow[]; total: number }>(spec.url(projectId), { params });
      rows = resp.data.items ?? [];
      total = resp.data.total ?? rows.length;
    } else {
      const all = (await httpClient.get<AssetRow[]>(spec.url(projectId))).data ?? [];
      const kw = params.keyword?.toLowerCase();
      const filtered = kw ? all.filter((r) => rowTitle(r).toLowerCase().includes(kw)) : all;
      const start = (params.page - 1) * params.page_size;
      rows = filtered.slice(start, start + params.page_size);
      total = filtered.length;
    }
    rows.forEach((row) => rowsById.current.set(row.id, row));
    const items: RemoteSelectOption[] = rows.map((row) => {
      const revision = rowRevision(row);
      return { value: row.id, label: `#${row.id} ${rowTitle(row)}${revision ? ` · v${revision}` : ''}` };
    });
    return { items, total };
  }
  function handleSelect(assetId: number | string) {
    const found = rowsById.current.get(Number(assetId));
    if (!found) return;
    onAttach({
      key: `${assetType}:${found.id}`,
      resource_type: assetType,
      resource_id: found.id,
      label: `${spec.label} · ${rowTitle(found)}`,
      revision: rowRevision(found),
    });
    setOpen(false);
  }
  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      trigger="click"
      placement="topLeft"
      title="添加项目资产上下文"
      content={(
        <Space direction="vertical" size={8} style={{ width: 340 }}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            仅从当前项目选择；知识库默认自动检索，可在「设置」中限定范围。
          </Typography.Text>
          <Select<AssetKind>
            size="small"
            style={{ width: '100%' }}
            aria-label="选择资产类型"
            value={assetType}
            onChange={setAssetType}
            options={(Object.keys(KIND_SPECS) as AssetKind[]).map((kind) => ({ value: kind, label: KIND_SPECS[kind].label }))}
          />
          {open ? (
            <RemoteResourceSelect
              key={`${projectId}:${assetType}`}
              size="small"
              style={{ width: '100%' }}
              aria-label="选择具体资产"
              placeholder="输入关键词搜索并点击添加…"
              queryKeyPrefix={['superagent', projectId, 'picker-assets', assetType]}
              fetchPage={fetchPage}
              value={undefined}
              onChange={handleSelect}
            />
          ) : null}
        </Space>
      )}
    >
      <Button size="small" icon={<PlusOutlined />} className="atp-pill-button">
        上下文
      </Button>
    </Popover>
  );
}
