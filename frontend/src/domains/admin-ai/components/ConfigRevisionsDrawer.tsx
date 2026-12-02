/**
 * 通用 AI 治理资源不可变版本历史、发布与一键回滚抽屉（支持 Team / Agent / Skill 共用）。
 */
import { CloudUploadOutlined, HistoryOutlined, RollbackOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { App, Button, Drawer, Input, Popconfirm, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import type { ConfigRevisionOut } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

export interface ConfigRevisionsDrawerProps {
  open: boolean;
  title: string;
  queryKey: readonly unknown[];
  fetchRevisions: () => Promise<ConfigRevisionOut[]>;
  onPublish?: (changeNote: string) => Promise<unknown>;
  onRollback: (versionNo: number) => Promise<unknown>;
  onSuccessRefresh: () => void;
  onClose: () => void;
}

export function ConfigRevisionsDrawer({
  open,
  title,
  queryKey,
  fetchRevisions,
  onPublish,
  onRollback,
  onSuccessRefresh,
  onClose,
}: ConfigRevisionsDrawerProps) {
  const { message } = App.useApp();
  const [changeNote, setChangeNote] = useState('');
  const [inspectRev, setInspectRev] = useState<ConfigRevisionOut | null>(null);

  const revisionsQuery = useQuery({
    queryKey,
    queryFn: fetchRevisions,
    enabled: open,
  });

  const publishMutation = useMutation({
    mutationFn: () => onPublish!(changeNote.trim() || '发布不可变配置快照'),
    onSuccess: () => {
      message.success('已发布新版本快照');
      setChangeNote('');
      void revisionsQuery.refetch();
      onSuccessRefresh();
    },
    onError: (err) => message.error(getErrorMessage(err, '发布版本失败')),
  });

  const rollbackMutation = useMutation({
    mutationFn: (versionNo: number) => onRollback(versionNo),
    onSuccess: (_, versionNo) => {
      message.success(`已回滚至版本 v${versionNo}`);
      void revisionsQuery.refetch();
      onSuccessRefresh();
    },
    onError: (err) => message.error(getErrorMessage(err, '回滚失败')),
  });

  const rows = revisionsQuery.data ?? [];

  return (
    <Drawer
      title={
        <Space>
          <HistoryOutlined />
          <span>{title}</span>
        </Space>
      }
      open={open}
      onClose={() => {
        setInspectRev(null);
        onClose();
      }}
      width="min(840px, 100vw)"
      destroyOnHidden
    >
      <Space direction="vertical" className="atp-full-width" size={14}>
        {onPublish ? (
          <Space.Compact className="atp-full-width">
            <Input
              placeholder="输入本次版本发布说明（可选）"
              value={changeNote}
              onChange={(e) => setChangeNote(e.target.value)}
            />
            <Button
              type="primary"
              icon={<CloudUploadOutlined />}
              loading={publishMutation.isPending}
              onClick={() => publishMutation.mutate()}
            >
              发布当前快照
            </Button>
          </Space.Compact>
        ) : null}

        {revisionsQuery.isError ? (
          <ErrorState error={revisionsQuery.error} onRetry={revisionsQuery.refetch} />
        ) : revisionsQuery.isPending ? (
          <LoadingState tip="正在加载不可变版本历史..." />
        ) : rows.length === 0 ? (
          <EmptyState description="暂无已归档的历史配置版本" />
        ) : (
          <Table<ConfigRevisionOut>
            size="small"
            rowKey="id"
            pagination={{ pageSize: 8, showSizeChanger: false }}
            dataSource={rows}
            columns={[
              { title: '版本', dataIndex: 'version_no', width: 75, render: (v: number) => <Tag color="blue">v{v}</Tag> },
              { title: '变更说明', dataIndex: 'change_note', ellipsis: true },
              { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
              {
                title: '操作',
                width: 150,
                render: (_, row) => (
                  <Space size={4}>
                    <Button size="small" type="link" onClick={() => setInspectRev(row)}>
                      查看快照
                    </Button>
                    <Popconfirm
                      title={`确认回滚到版本 v${row.version_no}？`}
                      onConfirm={() => rollbackMutation.mutate(row.version_no)}
                    >
                      <Button
                        size="small"
                        type="link"
                        icon={<RollbackOutlined />}
                        loading={rollbackMutation.isPending}
                      >
                        回滚
                      </Button>
                    </Popconfirm>
                  </Space>
                ),
              },
            ]}
          />
        )}

        {inspectRev ? (
          <div>
            <Typography.Text strong style={{ display: 'block', marginBottom: 6 }}>
              v{inspectRev.version_no} 配置快照详情
            </Typography.Text>
            <CodeEditor
              title={`v${inspectRev.version_no} · ${inspectRev.change_note || '配置快照'}`}
              language="json"
              readOnly
              height={260}
              value={safeJsonStringify(inspectRev.snapshot_json)}
            />
          </div>
        ) : null}
      </Space>
    </Drawer>
  );
}
