/**
 * 缺陷公开分享批次表格：支持复制外部协作链接与撤销分享批次。
 */
import { CopyOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import { App, Button, Space, Table, Tag } from 'antd';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectShareBatchOut } from '@/shared/api/types';
import { formatDateTime } from '@/shared/lib/formatters';

interface DefectSharesTableProps {
  projectId: number;
  items: DefectShareBatchOut[];
  loading: boolean;
}

export function DefectSharesTable({ projectId, items, loading }: DefectSharesTableProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();

  return (
    <Table
      size="small"
      rowKey="id"
      loading={loading}
      dataSource={items}
      columns={[
        { title: '分享标题', dataIndex: 'title' },
        { title: '过期时间', dataIndex: 'expires_at', width: 165, render: (v: string) => formatDateTime(v) },
        {
          title: '状态',
          width: 90,
          render: (_, r) => (r.revoked_at ? <Tag color="default">已撤销</Tag> : <Tag color="success">有效</Tag>),
        },
        {
          title: '操作',
          width: 180,
          render: (_, r) => (
            <Space>
              <Button
                size="small"
                type="link"
                icon={<CopyOutlined />}
                onClick={() => {
                  const url = `${window.location.origin}/share/defects/${r.share_token}`;
                  void navigator.clipboard.writeText(url);
                  message.success('分享链接已复制');
                }}
              >
                复制链接
              </Button>
              {!r.revoked_at ? (
                <Button
                  size="small"
                  type="link"
                  danger
                  onClick={() =>
                    void defectsApi.revokeShare(projectId, r.id).then(() => {
                      message.success('已撤销分享');
                      void queryClient.invalidateQueries({ queryKey: queryKeys.defects.shares(projectId) });
                    })
                  }
                >
                  撤销
                </Button>
              ) : null}
            </Space>
          ),
        },
      ]}
    />
  );
}
