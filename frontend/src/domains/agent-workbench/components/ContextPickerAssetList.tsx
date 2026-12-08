/**
 * 多资产选择器通用分页多选列表（支持用例、需求、测试点、场景、脚本项目、缺陷、报告与知识文档）：
 * 内置请求序号防竞态保护，点击多选不自动关闭浮层。
 */
import { Checkbox, Input, Pagination, Space, Spin, Tag, Typography } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { httpClient } from '@/shared/api/httpClient';
import type { ContextReferenceItem } from '@/shared/context/PageContext';

export type FlatAssetKind =
  | 'test_case'
  | 'requirement'
  | 'test_point'
  | 'scenario'
  | 'script'
  | 'defect'
  | 'report'
  | 'knowledge_document';

interface AssetRow {
  id: number;
  name?: string;
  title?: string;
  code?: string;
  defect_key?: string;
  version?: number;
  current_version?: number;
}

interface AssetKindSpec {
  label: string;
  url: (projectId: number) => string;
  paged: boolean;
}

export const FLAT_ASSET_SPECS: Record<FlatAssetKind, AssetKindSpec> = {
  test_case: { label: '测试用例', url: (p) => `/projects/${p}/test-cases`, paged: true },
  requirement: { label: '需求', url: (p) => `/projects/${p}/test-requirements`, paged: true },
  test_point: { label: '测试点', url: (p) => `/projects/${p}/test-points`, paged: true },
  scenario: { label: '业务场景', url: (p) => `/projects/${p}/scenarios`, paged: false },
  script: { label: '脚本项目', url: (p) => `/projects/${p}/local-projects`, paged: false },
  defect: { label: '缺陷', url: (p) => `/projects/${p}/defects`, paged: true },
  report: { label: '报告', url: (p) => `/projects/${p}/reports`, paged: true },
  knowledge_document: { label: '知识文档', url: (p) => `/projects/${p}/knowledge/documents`, paged: false },
};

function formatRowTitle(row: AssetRow): string {
  const prefix = row.defect_key || row.code;
  const main = row.title || row.name || `#${row.id}`;
  return prefix ? `${prefix} ${main}` : main;
}

interface ContextPickerAssetListProps {
  projectId: number;
  assetKind: FlatAssetKind;
  active: boolean;
  selectedRefs: Map<string, ContextReferenceItem>;
  onToggleRef: (item: ContextReferenceItem) => void;
}

export function ContextPickerAssetList({
  projectId, assetKind, active, selectedRefs, onToggleRef,
}: ContextPickerAssetListProps) {
  const [keyword, setKeyword] = useState('');
  const [page, setPage] = useState(1);
  const [rows, setRows] = useState<AssetRow[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const seqRef = useRef(0);

  useEffect(() => {
    setKeyword('');
    setPage(1);
    setRows([]);
    setTotal(0);
  }, [projectId, assetKind]);

  useEffect(() => {
    if (!active) return;
    const seq = ++seqRef.current;
    const spec = FLAT_ASSET_SPECS[assetKind];
    setLoading(true);
    const load = async () => {
      if (spec.paged) {
        const resp = await httpClient.get<{ items: AssetRow[]; total: number }>(spec.url(projectId), {
          params: { page, page_size: 10, ...(keyword.trim() ? { keyword: keyword.trim() } : {}) },
        });
        return { items: resp.data.items ?? [], total: resp.data.total ?? 0 };
      }
      const all = (await httpClient.get<AssetRow[]>(spec.url(projectId))).data ?? [];
      const q = keyword.trim().toLowerCase();
      const filtered = q ? all.filter((r) => formatRowTitle(r).toLowerCase().includes(q)) : all;
      const start = (page - 1) * 10;
      return { items: filtered.slice(start, start + 10), total: filtered.length };
    };
    void load()
      .then((res) => {
        if (seqRef.current !== seq) return;
        setRows(res.items);
        setTotal(res.total);
      })
      .catch(() => {
        if (seqRef.current === seq) { setRows([]); setTotal(0); }
      })
      .finally(() => {
        if (seqRef.current === seq) setLoading(false);
      });
  }, [active, assetKind, keyword, page, projectId]);

  const spec = FLAT_ASSET_SPECS[assetKind];

  return (
    <Space direction="vertical" size={8} style={{ width: '100%' }}>
      <Input.Search
        size="small"
        allowClear
        placeholder={`搜索${spec.label}…`}
        value={keyword}
        onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
      />
      <div style={{ maxHeight: 240, overflow: 'auto', border: '1px solid var(--atp-border)', borderRadius: 6, padding: 8 }}>
        {loading ? (
          <div style={{ textAlign: 'center', padding: 18 }}><Spin size="small" /></div>
        ) : rows.length === 0 ? (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>暂无匹配的{spec.label}</Typography.Text>
        ) : (
          <Space direction="vertical" size={6} style={{ width: '100%' }}>
            {rows.map((row) => {
              const key = `${assetKind}:${row.id}`;
              const title = formatRowTitle(row);
              const rev = row.version ?? row.current_version;
              return (
                <Checkbox
                  key={row.id}
                  checked={selectedRefs.has(key)}
                  onChange={() =>
                    onToggleRef({
                      key,
                      resource_type: assetKind,
                      resource_id: row.id,
                      label: `${spec.label} · ${title}`,
                      revision: rev,
                    })
                  }
                >
                  <Space size={4}>
                    <Typography.Text style={{ fontSize: 12.5 }}>#{row.id} {title}</Typography.Text>
                    {rev ? <Tag style={{ margin: 0, fontSize: 11 }}>v{rev}</Tag> : null}
                  </Space>
                </Checkbox>
              );
            })}
          </Space>
        )}
      </div>
      {total > 10 ? (
        <Pagination size="small" simple current={page} pageSize={10} total={total} onChange={setPage} />
      ) : null}
    </Space>
  );
}
