/**
 * ARTEX 风格统一 AI 资产目录视图组件（原创实现，未复制任何受限许可证源码）：
 * 支持卡片/列表双视图切换、关键字搜索、状态筛选、批量选择与统一详情抽屉入口。
 */
import { AppstoreOutlined, UnorderedListOutlined } from '@ant-design/icons';
import { Card, Checkbox, Col, Input, Row, Segmented, Select, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import React, { useMemo, useState } from 'react';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';

export interface AiCatalogItem {
  id: string | number;
  title: string;
  subtitle?: string;
  description?: string;
  status: 'enabled' | 'disabled' | string;
  version?: string;
  tags?: string[];
  meta?: string;
}

export function AiAssetCatalogView<T extends AiCatalogItem>({
  items,
  loading,
  error,
  onRetry,
  columns,
  onInspect,
  renderCardActions,
  toolbarExtra,
  batchActions,
}: {
  items: T[];
  loading?: boolean;
  error?: unknown;
  onRetry?: () => void;
  columns: ColumnsType<T>;
  onInspect: (item: T) => void;
  renderCardActions?: (item: T) => React.ReactNode;
  toolbarExtra?: React.ReactNode;
  batchActions?: (selectedIds: Array<string | number>, clear: () => void) => React.ReactNode;
}) {
  const [viewMode, setViewMode] = useState<'card' | 'table'>('card');
  const [keyword, setKeyword] = useState('');
  const [statusFilter, setStatusFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<Array<string | number>>([]);

  const filtered = useMemo(() => {
    return items.filter((item) => {
      if (statusFilter && item.status !== statusFilter) return false;
      if (keyword.trim()) {
        const kw = keyword.toLowerCase();
        const hay = `${item.title} ${item.subtitle ?? ''} ${item.description ?? ''} ${(item.tags ?? []).join(' ')}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [items, keyword, statusFilter]);

  const toggleSelect = (id: string | number, checked: boolean) => {
    setSelectedIds((prev) => (checked ? [...prev, id] : prev.filter((x) => x !== id)));
  };

  return (
    <Card size="small">
      <div className="atp-toolbar">
        <Space wrap>
          <Input.Search allowClear placeholder="搜索名称、标识或标签" style={{ width: 240 }} onSearch={setKeyword} onChange={(e) => setKeyword(e.target.value)} />
          <Select
            allowClear
            placeholder="状态筛选"
            style={{ width: 120 }}
            value={statusFilter}
            onChange={setStatusFilter}
            options={[{ value: 'enabled', label: '已启用' }, { value: 'disabled', label: '已停用' }]}
          />
          {toolbarExtra}
        </Space>
        <Space wrap>
          {selectedIds.length > 0 && batchActions ? batchActions(selectedIds, () => setSelectedIds([])) : null}
          <Segmented
            size="small"
            value={viewMode}
            onChange={(v) => setViewMode(v as 'card' | 'table')}
            options={[
              { value: 'card', icon: <AppstoreOutlined />, label: '卡片' },
              { value: 'table', icon: <UnorderedListOutlined />, label: '列表' },
            ]}
          />
        </Space>
      </div>

      {error ? <ErrorState error={error} onRetry={onRetry} /> : loading && items.length === 0 ? <LoadingState /> : viewMode === 'table' ? (
        <Table
          size="small"
          rowKey="id"
          loading={loading}
          dataSource={filtered}
          rowSelection={{
            selectedRowKeys: selectedIds,
            onChange: (keys) => setSelectedIds(keys as Array<string | number>),
          }}
          columns={columns}
        />
      ) : filtered.length === 0 ? (
        <EmptyState description="暂无匹配的 AI 治理资产" />
      ) : (
        <Row gutter={[12, 12]}>
          {filtered.map((item) => {
            const checked = selectedIds.includes(item.id);
            return (
              <Col key={item.id} xs={24} sm={12} lg={8} xl={6}>
                <Card
                  size="small"
                  hoverable
                  style={{ height: '100%', borderColor: checked ? 'var(--atp-brand)' : 'var(--atp-border)' }}
                  styles={{ body: { padding: 14, display: 'flex', flexDirection: 'column', gap: 8, height: '100%' } }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                    <Space size={6} align="center" style={{ minWidth: 0 }}>
                      <Checkbox checked={checked} onChange={(e) => toggleSelect(item.id, e.target.checked)} />
                      <button type="button" className="atp-text-button" onClick={() => onInspect(item)}>
                        {item.title}
                      </button>
                    </Space>
                    <StatusTag value={item.status} />
                  </div>
                  {item.subtitle ? (
                    <Typography.Text type="secondary" ellipsis style={{ fontSize: 12 }}>
                      {item.subtitle}
                    </Typography.Text>
                  ) : null}
                  <Typography.Paragraph type="secondary" ellipsis={{ rows: 2 }} style={{ fontSize: 12, margin: 0, flex: 1 }}>
                    {item.description || '暂无能力说明'}
                  </Typography.Paragraph>
                  <Space size={4} wrap>
                    {item.version ? <Tag style={{ margin: 0 }}>v{item.version}</Tag> : null}
                    {(item.tags ?? []).slice(0, 3).map((t) => (
                      <Tag key={t} style={{ margin: 0 }}>{t}</Tag>
                    ))}
                  </Space>
                  <div
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      paddingTop: 8,
                      borderTop: '1px solid var(--atp-border)',
                    }}
                  >
                    <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                      {item.meta ?? ''}
                    </Typography.Text>
                    <Space size={4}>
                      <button type="button" className="atp-text-button" onClick={() => onInspect(item)}>
                        详情
                      </button>
                      {renderCardActions?.(item)}
                    </Space>
                  </div>
                </Card>
              </Col>
            );
          })}
        </Row>
      )}
    </Card>
  );
}
