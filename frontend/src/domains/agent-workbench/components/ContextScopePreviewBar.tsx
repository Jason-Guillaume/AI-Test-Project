/**
 * 上下文选择器服务端范围预览条 + Manifest 分页资源明细弹窗：
 * 调用 POST /superagent/context/preview 与 POST /superagent/context/details，
 * 展示真实命中数量、预计分片数、拒绝/过期提示，并支持分页核对完整资产清单（不受 200 条内联限制）。
 */
import { EyeOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Modal, Space, Spin, Table, Tag, Typography } from 'antd';
import { useMemo, useState } from 'react';
import { contextManifestApi } from '../api/contextManifestApi';
import { getErrorMessage } from '@/shared/api/httpClient';

interface ContextScopePreviewBarProps {
  projectId: number;
  pageContext: Record<string, unknown> | null;
  enabled: boolean;
}

export function ContextScopePreviewBar({ projectId, pageContext, enabled }: ContextScopePreviewBarProps) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  const ctxKey = useMemo(() => (pageContext ? JSON.stringify(pageContext) : ''), [pageContext]);

  const previewQuery = useQuery({
    queryKey: ['superagent', projectId, 'context-preview', ctxKey],
    queryFn: () => contextManifestApi.previewScope(projectId, { page_context: pageContext! }),
    enabled: enabled && Boolean(pageContext),
    retry: false,
    staleTime: 10_000,
  });

  const detailsQuery = useQuery({
    queryKey: ['superagent', projectId, 'context-details', ctxKey, page, pageSize],
    queryFn: () =>
      contextManifestApi.readDetailsPaged(projectId, {
        page_context: pageContext!,
        page,
        page_size: pageSize,
      }),
    enabled: detailsOpen && Boolean(pageContext),
    retry: false,
  });

  if (!pageContext) return null;

  const data = previewQuery.data;

  return (
    <>
      <div
        style={{
          padding: '6px 10px',
          borderRadius: 6,
          background: 'var(--atp-subtle)',
          border: '1px solid var(--atp-border)',
        }}
      >
        {previewQuery.isPending ? (
          <Space size={6}>
            <Spin size="small" />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              正在向服务端解析完整范围与分片预估…
            </Typography.Text>
          </Space>
        ) : previewQuery.isError ? (
          <Alert
            type="error"
            showIcon
            banner
            message="范围预览失败（可能超出硬上限或权限不足）"
            description={getErrorMessage(previewQuery.error)}
          />
        ) : data ? (
          <Space direction="vertical" size={4} style={{ width: '100%' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <Space wrap size={4}>
                <Tag color="geekblue" style={{ margin: 0, fontSize: 11 }}>
                  真实命中 {data.counts.matched} 项
                </Tag>
                <Tag color={data.requires_partitioning ? 'purple' : 'cyan'} style={{ margin: 0, fontSize: 11 }}>
                  预计分片 {data.estimated_partitions} 个
                </Tag>
                {data.counts.excluded > 0 ? (
                  <Tag color="warning" style={{ margin: 0, fontSize: 11 }}>已排除 {data.counts.excluded}</Tag>
                ) : null}
                {data.counts.rejected > 0 ? (
                  <Tag color="error" style={{ margin: 0, fontSize: 11 }}>鉴权拦截 {data.counts.rejected}</Tag>
                ) : null}
                {data.counts.stale > 0 ? (
                  <Tag color="orange" style={{ margin: 0, fontSize: 11 }}>版本更新 {data.counts.stale}</Tag>
                ) : null}
              </Space>
              <Button
                size="small"
                type="link"
                style={{ padding: 0, fontSize: 12 }}
                icon={<EyeOutlined />}
                onClick={() => { setPage(1); setDetailsOpen(true); }}
              >
                查看资源清单 ({data.counts.matched})
              </Button>
            </div>
            {data.requires_partitioning ? (
              <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                超出单轮内联上限（{data.counts.inlined} 项），执行时将自动按 {data.estimated_partitions} 个分片全量处理并汇总覆盖率，不会静默截断。
              </Typography.Text>
            ) : null}
          </Space>
        ) : null}
      </div>

      <Modal
        title={`资源清单明细（共 ${detailsQuery.data?.total ?? data?.counts.matched ?? 0} 项）`}
        open={detailsOpen}
        onCancel={() => setDetailsOpen(false)}
        footer={null}
        width={760}
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          {data?.selection_digest ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              选区摘要：{data.selection_digest.slice(0, 16)} · 预估 Token：{data.estimated_total_tokens} · 分片数：{data.estimated_partitions}
            </Typography.Text>
          ) : null}
          <Table<Record<string, unknown>>
            size="small"
            loading={detailsQuery.isPending}
            rowKey={(r, idx) => `${String(r.resource_type ?? 'res')}-${String(r.id ?? idx)}`}
            dataSource={detailsQuery.data?.items ?? []}
            pagination={{
              current: page,
              pageSize,
              total: detailsQuery.data?.total ?? 0,
              showSizeChanger: true,
              pageSizeOptions: ['20', '50', '100'],
              showTotal: (t) => `共 ${t} 项资产`,
              onChange: (p, ps) => { setPage(p); setPageSize(ps); },
            }}
            columns={[
              { title: '类型', dataIndex: 'resource_type', width: 120, render: (v: unknown) => <Tag color="blue">{String(v ?? '')}</Tag> },
              { title: 'ID', dataIndex: 'id', width: 80, render: (v: unknown) => `#${String(v ?? '')}` },
              { title: '名称 / 路径', key: 'title', render: (_: unknown, r) => String(r.title ?? r.name ?? r.path ?? r.url ?? '—') },
              { title: '方法/版本', key: 'meta', width: 120, render: (_: unknown, r) => String(r.method ?? r.version ?? '—') },
            ]}
          />
        </Space>
      </Modal>
    </>
  );
}
