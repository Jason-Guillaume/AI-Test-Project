/**
 * 脚本修订历史、Unified Diff 对比与一键回滚抽屉组件。
 */
import { HistoryOutlined, RollbackOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Drawer, Popconfirm, Select, Space, Table, Tag, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import {
  detectScriptLanguage,
  parseUnifiedDiffToSides,
  scriptWorkspaceApi,
  type ScriptFileRevisionOut,
  type ScriptFileSaveOut,
} from '../api/scriptWorkspaceApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { CodeDiffEditor } from '@/shared/components/CodeDiffEditor';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

export interface ScriptHistoryDrawerProps {
  open: boolean;
  onClose: () => void;
  projectId: number;
  localProjectId: number;
  relPath: string | null;
  onRolledBack: (saved: ScriptFileSaveOut) => void;
}

export function ScriptHistoryDrawer({
  open,
  onClose,
  projectId,
  localProjectId,
  relPath,
  onRolledBack,
}: ScriptHistoryDrawerProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [fromRev, setFromRev] = useState<number | undefined>();
  const [toRev, setToRev] = useState<number | 'workspace'>('workspace');

  const revisionsQuery = useQuery({
    queryKey: ['project', projectId, 'script-revisions', localProjectId, relPath],
    queryFn: () => scriptWorkspaceApi.listRevisions(projectId, localProjectId, relPath!),
    enabled: open && Boolean(localProjectId) && Boolean(relPath),
  });

  const revisions = useMemo(() => revisionsQuery.data ?? [], [revisionsQuery.data]);

  useEffect(() => {
    if (!open || revisions.length === 0) return;
    if (revisions.length >= 2) {
      setFromRev(revisions[1].revision_no);
      setToRev(revisions[0].revision_no);
    } else {
      setFromRev(revisions[0].revision_no);
      setToRev('workspace');
    }
  }, [open, relPath, revisions]);

  const diffQuery = useQuery({
    queryKey: ['project', projectId, 'script-diff', localProjectId, relPath, fromRev, toRev],
    queryFn: () =>
      scriptWorkspaceApi.diffRevisions(
        projectId,
        localProjectId,
        relPath!,
        fromRev,
        toRev === 'workspace' ? undefined : toRev,
      ),
    enabled: open && Boolean(localProjectId) && Boolean(relPath) && fromRev !== undefined,
  });

  const rollbackMutation = useMutation({
    mutationFn: (targetRev: number) =>
      scriptWorkspaceApi.rollbackFile(projectId, localProjectId, {
        rel_path: relPath!,
        target_rev: targetRev,
        change_note: `从历史记录回滚至 r${targetRev}`,
      }),
    onSuccess: (saved) => {
      message.success(`已回滚 ${saved.rel_path}，生成新版本 r${saved.revision_no}`);
      void queryClient.invalidateQueries({
        queryKey: ['project', projectId, 'script-revisions', localProjectId, relPath],
      });
      onRolledBack(saved);
    },
    onError: (err) => message.error(getErrorMessage(err, '回滚失败')),
  });

  const revOptions = useMemo(
    () =>
      revisions.map((r) => ({
        value: r.revision_no,
        label: `r${r.revision_no} · ${r.change_note || '保存快照'}`,
      })),
    [revisions],
  );

  const diffSides = useMemo(
    () => parseUnifiedDiffToSides(diffQuery.data?.diff_text ?? ''),
    [diffQuery.data?.diff_text],
  );

  return (
    <Drawer
      title={
        <Space>
          <HistoryOutlined />
          <span>版本历史与差异对比</span>
          {relPath ? <Tag>{relPath}</Tag> : null}
        </Space>
      }
      open={open}
      onClose={onClose}
      width="min(920px, 100vw)"
      destroyOnHidden
    >
      {!relPath ? (
        <EmptyState description="请先在左侧打开一个脚本文件" />
      ) : revisionsQuery.isError ? (
        <ErrorState error={revisionsQuery.error} onRetry={revisionsQuery.refetch} />
      ) : revisionsQuery.isPending ? (
        <LoadingState tip="正在加载版本历史..." />
      ) : revisions.length === 0 ? (
        <EmptyState description="当前文件尚未产生历史修订记录，保存文件后将自动归档版本快照。" />
      ) : (
        <Space direction="vertical" className="atp-full-width" size={14}>
          <Space wrap align="center">
            <Typography.Text strong>差异对比：</Typography.Text>
            <Select
              size="small"
              style={{ width: 220 }}
              placeholder="选择基准版本"
              value={fromRev}
              onChange={setFromRev}
              options={revOptions}
            />
            <span>→</span>
            <Select<number | 'workspace'>
              size="small"
              style={{ width: 220 }}
              value={toRev}
              onChange={setToRev}
              options={[{ value: 'workspace', label: '当前工作区磁盘版本' }, ...revOptions]}
            />
            {diffQuery.data ? (
              <Space size={4}>
                <Tag color="green">+{diffQuery.data.added_lines}</Tag>
                <Tag color="red">-{diffQuery.data.removed_lines}</Tag>
              </Space>
            ) : null}
          </Space>

          {diffQuery.isError ? (
            <ErrorState error={diffQuery.error} onRetry={diffQuery.refetch} title="版本差异加载失败" />
          ) : diffQuery.isFetching ? (
            <LoadingState tip="正在计算版本差异..." />
          ) : diffQuery.data && !diffQuery.data.diff_text.trim() ? (
            <EmptyState description={`${diffQuery.data.from_label} 与 ${diffQuery.data.to_label} 内容完全一致，无行级差异。`} />
          ) : diffQuery.data ? (
            <CodeDiffEditor
              title={`脚本差异 · ${relPath}`}
              language={detectScriptLanguage(relPath)}
              height={320}
              original={diffSides.original}
              modified={diffSides.modified}
              originalLabel={diffQuery.data.from_label}
              modifiedLabel={diffQuery.data.to_label}
            />
          ) : null}

          <Table<ScriptFileRevisionOut>
            size="small"
            rowKey="id"
            pagination={{ pageSize: 8, showSizeChanger: false }}
            dataSource={revisions}
            columns={[
              { title: '版本', dataIndex: 'revision_no', width: 70, render: (v: number) => <Tag color="blue">r{v}</Tag> },
              { title: '变更说明', dataIndex: 'change_note', ellipsis: true },
              {
                title: '内容哈希',
                dataIndex: 'content_sha256',
                width: 120,
                render: (v: string) => <Typography.Text code>{v.slice(0, 10)}</Typography.Text>,
              },
              {
                title: '保存时间',
                dataIndex: 'created_at',
                width: 165,
                render: (v: string) => formatDateTime(v),
              },
              {
                title: '操作',
                width: 110,
                render: (_, row) => (
                  <Popconfirm
                    title={`确定回滚到 r${row.revision_no}？`}
                    description="回滚将原子覆盖当前磁盘文件并生成新的修订记录。"
                    onConfirm={() => rollbackMutation.mutate(row.revision_no)}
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
                ),
              },
            ]}
          />
        </Space>
      )}
    </Drawer>
  );
}
