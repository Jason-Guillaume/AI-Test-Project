import { RowActions } from '@/shared/components/RowActions';
/**
 * 流水线清单表格与归档确认弹窗：承担列渲染、服务端分页与行级生命周期操作。
 */
import { CopyOutlined, HistoryOutlined, PlayCircleOutlined, UndoOutlined } from '@ant-design/icons';
import { Button, Modal, Space, Switch, Table, Tag, Grid, Typography } from 'antd';
import { useState } from 'react';
import type { PipelineInventoryItem } from '@/domains/pipelines/api/pipelinesApi';
import type { GitRepoOut, Schemas } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface PipelineInventoryTableProps {
  items: PipelineInventoryItem[];
  total: number;
  page: number;
  pageSize: number;
  loading: boolean;
  workspaces: GitRepoOut[];
  environments: Schemas['EnvironmentOut'][];
  togglingSchedule: boolean;
  archiving: boolean;
  onPageChange: (page: number, pageSize: number) => void;
  onOpenDetail: (pipelineId: number, tab?: string) => void;
  onOpenRun: (runId: number) => void;
  onTrigger: (item: PipelineInventoryItem) => void;
  onDuplicate: (id: number) => void;
  onToggleSchedule: (id: number, enabled: boolean) => void;
  onArchive: (id: number, cancelActive: boolean) => void;
  onRestore: (id: number) => void;
}

export function PipelineInventoryTable({
  items, total, page, pageSize, loading, workspaces, environments, togglingSchedule, archiving,
  onPageChange, onOpenDetail, onOpenRun, onTrigger, onDuplicate, onToggleSchedule, onArchive, onRestore,
}: PipelineInventoryTableProps) {
  const compact = Grid.useBreakpoint().md === false;
  const [archiveTarget, setArchiveTarget] = useState<PipelineInventoryItem | null>(null);
  const [cancelActive, setCancelActive] = useState(false);
  const repoMap = new Map(workspaces.map((r) => [r.id, r]));
  const envMap = new Map(environments.map((e) => [e.id, e.name]));

  return (
    <>
      <Table<PipelineInventoryItem>
        rowKey="id"
        size="small"
        loading={loading}
        dataSource={items}
        scroll={{ x: 1080 }}
        locale={{ emptyText: '暂无流水线，点击右上角「新建流水线」创建' }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (t) => `共 ${t} 条流水线`,
          onChange: onPageChange,
        }}
        columns={[
          {
            title: '流水线',
            width: 240,
            render: (_, item) => (
              <Space direction="vertical" size={0}>
                <button type="button" className="atp-text-button" onClick={() => onOpenDetail(item.id)}>
                  {item.name}
                </button>
                <Space size={4}>
                  <StatusTag value={item.status} />
                  <Tag>{item.published_version ? `已发布 v${item.published_version}` : `草稿 v${item.current_version}`}</Tag>
                </Space>
              </Space>
            ),
          },
          {
            title: '代码源 / 分支',
            width: 200,
            ellipsis: true,
            render: (_, item) => {
              const repo = item.repository_id ? repoMap.get(item.repository_id) : undefined;
              return (
                <Space direction="vertical" size={0}>
                  <Typography.Text ellipsis>
                    {repo?.name ?? (item.local_project_id ? `本地项目 #${item.local_project_id}` : '未绑定代码源')}
                  </Typography.Text>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    分支：{item.schedule_branch || repo?.default_branch || '默认'}
                  </Typography.Text>
                </Space>
              );
            },
          },
          {
            title: '定时调度',
            width: 170,
            render: (_, item) => (
              <Space direction="vertical" size={0}>
                <Space size={6}>
                  <Switch
                    size="small"
                    checked={item.schedule_enabled}
                    disabled={item.status !== 'published' || !item.schedule_cron || (!item.local_project_id && !item.repository_id)}
                    loading={togglingSchedule}
                    onChange={(enabled) => onToggleSchedule(item.id, enabled)}
                  />
                  <Typography.Text style={{ fontSize: 12 }}>{item.schedule_cron || '未配置 Cron'}</Typography.Text>
                </Space>
                {item.next_scheduled_run_at ? (
                  <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                    下次：{formatDateTime(item.next_scheduled_run_at)}
                  </Typography.Text>
                ) : null}
              </Space>
            ),
          },
          {
            title: '最近运行',
            width: 170,
            render: (_, item) =>
              item.latest_run ? (
                <Space direction="vertical" size={0}>
                  <Space size={4}>
                    <StatusTag value={item.latest_run.status} />
                    <Button type="link" size="small" style={{ padding: 0 }} onClick={() => onOpenRun(item.latest_run!.id)}>
                      #{item.latest_run.id}
                    </Button>
                  </Space>
                  <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                    {formatDateTime(item.latest_run.created_at)}
                  </Typography.Text>
                </Space>
              ) : (
                <Typography.Text type="secondary">从未运行</Typography.Text>
              ),
          },
          {
            title: '目标环境',
            width: 110,
            render: (_, item) =>
              item.schedule_environment_id ? envMap.get(item.schedule_environment_id) ?? `#${item.schedule_environment_id}` : '默认环境',
          },
          {
            title: '操作', fixed: 'right',
            width: compact ? 76 : 240,
            render: (_, item) => (
              <RowActions name={item.name}>
                {item.status === 'published' && (item.local_project_id || item.repository_id) ? (
                  <Button size="small" type="link" icon={<PlayCircleOutlined />} onClick={() => onTrigger(item)}>运行</Button>
                ) : null}
                <Button size="small" type="link" onClick={() => onOpenDetail(item.id)}>详情</Button>
                <Button size="small" type="link" icon={<HistoryOutlined />} onClick={() => onOpenDetail(item.id, 'runs')}>历史</Button>
                <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => onDuplicate(item.id)}>复制</Button>
                {item.status === 'archived' ? (
                  <Button size="small" type="link" icon={<UndoOutlined />} onClick={() => onRestore(item.id)}>恢复</Button>
                ) : (
                  <Button size="small" type="link" danger onClick={() => { setArchiveTarget(item); setCancelActive(false); }}>归档</Button>
                )}
              </RowActions>
            ),
          },
        ]}
      />
      <Modal
        open={Boolean(archiveTarget)}
        title={`归档流水线：${archiveTarget?.name ?? ''}`}
        okText="确认归档"
        okButtonProps={{ danger: true }}
        confirmLoading={archiving}
        onCancel={() => setArchiveTarget(null)}
        onOk={() => {
          if (!archiveTarget) return;
          onArchive(archiveTarget.id, cancelActive);
          setArchiveTarget(null);
        }}
      >
        <Space direction="vertical" size={10}>
          <Typography.Paragraph style={{ marginBottom: 0 }}>
            归档将立即关闭定时调度并拒绝新触发与编辑；全部历史运行记录、版本快照与 Allure 报告链接仍保持只读可查。
          </Typography.Paragraph>
          <Space>
            <Switch checked={cancelActive} onChange={setCancelActive} />
            <span>同时取消当前排队中或运行中的任务（关闭则允许现有任务自然完成）</span>
          </Space>
        </Space>
      </Modal>
    </>
  );
}
