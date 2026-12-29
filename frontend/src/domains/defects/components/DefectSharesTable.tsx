/**
 * 缺陷公开分享批次表格：支持安全复制链接、撤销确认与外部反馈审核回写抽屉。
 */
import { AuditOutlined, CopyOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Drawer, Popconfirm, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectShareBatchOut } from '@/shared/api/types';
import { copyTextWithFallback } from '@/shared/lib/fileDownload';
import { formatDateTime } from '@/shared/lib/formatters';

interface DefectSharesTableProps {
  projectId: number;
  items: DefectShareBatchOut[];
  loading: boolean;
}

export function DefectSharesTable({ projectId, items, loading }: DefectSharesTableProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [inspectBatch, setInspectBatch] = useState<DefectShareBatchOut | null>(null);

  const shareItemsQuery = useQuery({
    queryKey: ['project', projectId, 'defect-share-items', inspectBatch?.id ?? 0],
    queryFn: () => defectsApi.listShareItems(projectId, inspectBatch!.id),
    enabled: Boolean(inspectBatch),
  });

  const revokeMutation = useMutation({
    mutationFn: (batchId: number) => defectsApi.revokeShare(projectId, batchId),
    onSuccess: () => {
      message.success('已撤销该分享批次');
      void queryClient.invalidateQueries({ queryKey: queryKeys.defects.shares(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '撤销分享失败')),
  });

  const reviewItemMutation = useMutation({
    mutationFn: ({ itemId, approve }: { itemId: number; approve: boolean }) =>
      defectsApi.reviewShareItem(projectId, itemId, {
        approve,
        comment: approve ? '确认回写至缺陷' : '驳回外部反馈回写',
      }),
    onSuccess: (_, vars) => {
      message.success(vars.approve ? '已审核通过并回写至缺陷' : '已驳回该条外部反馈');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defect-share-items', inspectBatch?.id ?? 0] });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e, '审核操作失败')),
  });

  return (
    <>
      <Table
        size="small"
        rowKey="id"
        loading={loading}
        dataSource={items}
        columns={[
          { title: '分享标题', dataIndex: 'title' },
          {
            title: '回写策略',
            dataIndex: 'require_review_before_writeback',
            width: 110,
            render: (v: boolean) => <Tag color={v ? 'blue' : 'default'}>{v ? '审核后回写' : '直接回写'}</Tag>,
          },
          {
            title: '飞书推送',
            dataIndex: 'feishu_webhook_notified',
            width: 90,
            render: (v: boolean) => <Tag color={v ? 'success' : 'default'}>{v ? '已推送' : '未推送'}</Tag>,
          },
          {
            title: '公开附件',
            dataIndex: 'include_attachments',
            width: 90,
            render: (v: boolean) => <Tag color={v ? 'purple' : 'default'}>{v ? '已开启' : '未开启'}</Tag>,
          },
          { title: '过期时间', dataIndex: 'expires_at', width: 165, render: (v: string) => formatDateTime(v) },
          {
            title: '状态',
            width: 85,
            render: (_, r) => (r.revoked_at ? <Tag color="default">已撤销</Tag> : <Tag color="success">有效</Tag>),
          },
          {
            title: '操作',
            width: 240,
            render: (_, r) => (
              <Space size={4}>
                <Button size="small" type="link" icon={<AuditOutlined />} onClick={() => setInspectBatch(r)}>
                  反馈审核
                </Button>
                <Button
                  size="small"
                  type="link"
                  icon={<CopyOutlined />}
                  onClick={async () => {
                    const url = `${window.location.origin}/share/defects/${r.share_token}`;
                    const ok = await copyTextWithFallback(url);
                    message[ok ? 'success' : 'warning'](ok ? '分享链接已复制' : `复制受限，链接：${url}`);
                  }}
                >
                  复制链接
                </Button>
                {!r.revoked_at && (
                  <Popconfirm title="确认撤销该分享链接？外部将立即无法访问。" onConfirm={() => revokeMutation.mutate(r.id)}>
                    <Button size="small" type="link" danger loading={revokeMutation.isPending}>
                      撤销
                    </Button>
                  </Popconfirm>
                )}
              </Space>
            ),
          },
        ]}
      />

      <Drawer
        title={inspectBatch ? `外部反馈审核 · ${inspectBatch.title}` : '外部反馈审核'}
        open={Boolean(inspectBatch)}
        onClose={() => setInspectBatch(null)}
        width={780}
        destroyOnHidden
      >
        <Table
          size="small"
          rowKey="share_item_id"
          loading={shareItemsQuery.isFetching}
          dataSource={shareItemsQuery.data ?? []}
          columns={[
            { title: '缺陷编号', dataIndex: 'defect_key', width: 105, render: (v: string) => <Tag>{v}</Tag> },
            { title: '标题', dataIndex: 'title', ellipsis: true },
            {
              title: '建议状态',
              dataIndex: 'proposed_status',
              width: 100,
              render: (v: string | null | undefined) => (v ? <Tag color="processing">{v}</Tag> : '—'),
            },
            {
              title: '外部提交反馈',
              key: 'feedback',
              render: (_, row) => (
                <Space direction="vertical" size={2}>
                  {row.proposed_fix_note ? (
                    <Typography.Text>{row.proposed_fix_note}</Typography.Text>
                  ) : row.writeback_status !== 'none' ? (
                    <Typography.Text type="secondary">已提交反馈（未填写说明）</Typography.Text>
                  ) : (
                    '暂无待审核外部反馈'
                  )}
                  {row.submitted_by_name && <Typography.Text type="secondary">提交人：{row.submitted_by_name}</Typography.Text>}
                </Space>
              ),
            },
            {
              title: '回写状态',
              dataIndex: 'writeback_status',
              width: 110,
              render: (v: string) => {
                const map: Record<string, { color: string; label: string }> = {
                  applied: { color: 'success', label: '已回写' },
                  approved: { color: 'success', label: '已回写' },
                  pending_review: { color: 'warning', label: '待审核' },
                  rejected: { color: 'error', label: '已驳回' },
                };
                const item = map[v] ?? { color: 'default', label: '无反馈' };
                return <Tag color={item.color}>{item.label}</Tag>;
              },
            },
            {
              title: '操作',
              width: 145,
              render: (_, row) =>
                row.writeback_status === 'pending_review' ? (
                  <Space size={4}>
                    <Button
                      size="small"
                      type="primary"
                      loading={reviewItemMutation.isPending}
                      onClick={() => reviewItemMutation.mutate({ itemId: row.share_item_id, approve: true })}
                    >
                      通过回写
                    </Button>
                    <Button
                      size="small"
                      danger
                      loading={reviewItemMutation.isPending}
                      onClick={() => reviewItemMutation.mutate({ itemId: row.share_item_id, approve: false })}
                    >
                      驳回
                    </Button>
                  </Space>
                ) : '—',
            },
          ]}
        />
      </Drawer>
    </>
  );
}
