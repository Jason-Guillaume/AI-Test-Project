/**
 * SuperAgent 共享左侧对话列表栏（支持搜索、新建对话、重命名、归档/恢复与运行中任务指示器）。
 * 清晰区分「对话」与「执行记录」，底部保留「我的任务」与「待处理事项」直达入口。
 */
import {
  EditOutlined,
  InboxOutlined,
  MoreOutlined,
  PlusOutlined,
  RollbackOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons';
import { Badge, Button, Dropdown, Input, Modal, Space, Switch, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { ConversationSummary } from '../api/conversationApi';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';

interface ConversationSidebarProps {
  conversations: ConversationSummary[];
  total?: number;
  hasMore?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void | Promise<void>;
  loading: boolean;
  error: unknown;
  activeSessionId: number | null;
  searchText: string;
  includeArchived: boolean;
  onSearchChange: (q: string) => void;
  onToggleIncludeArchived: (val: boolean) => void;
  onSelect: (sessionId: number) => void;
  onCreateNew: () => void;
  onRename: (sessionId: number, title: string, rev: number) => Promise<unknown>;
  onToggleArchive: (sessionId: number, archived: boolean, rev: number) => Promise<unknown>;
  onRetry: () => void;
}

export function ConversationSidebar({
  conversations, total, hasMore = false, loadingMore = false, onLoadMore,
  loading, error, activeSessionId, searchText, includeArchived,
  onSearchChange, onToggleIncludeArchived, onSelect, onCreateNew, onRename, onToggleArchive, onRetry,
}: ConversationSidebarProps) {
  const navigate = useNavigate();
  const [renaming, setRenaming] = useState<ConversationSummary | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [savingRename, setSavingRename] = useState(false);

  async function confirmRename() {
    if (!renaming || !renameValue.trim()) return;
    setSavingRename(true);
    try {
      await onRename(renaming.id, renameValue.trim(), renaming.revision);
      setRenaming(null);
    } finally {
      setSavingRename(false);
    }
  }

  return (
    <div className="atp-conv-sidebar">
      <div className="atp-conv-sidebar-head">
        <Typography.Title level={5} style={{ margin: 0 }}>对话</Typography.Title>
        <Button type="primary" block icon={<PlusOutlined />} onClick={onCreateNew}>
          新建对话
        </Button>
        <Input.Search
          size="small"
          allowClear
          aria-label="搜索历史对话"
          placeholder="搜索对话…"
          value={searchText}
          onChange={(e) => onSearchChange(e.target.value)}
        />
        <div className="atp-conv-sidebar-filter">
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {includeArchived ? '包含已归档' : '最近对话'} · 共 {total ?? conversations.length} 条
          </Typography.Text>
          <Switch
            size="small"
            aria-label="显示已归档对话"
            checked={includeArchived}
            onChange={onToggleIncludeArchived}
          />
        </div>
      </div>

      <div className="atp-conv-list">
        {loading ? (
          <LoadingState tip="加载对话…" />
        ) : error ? (
          <ErrorState error={error} onRetry={onRetry} />
        ) : conversations.length === 0 ? (
          <EmptyState description={searchText ? '没有匹配的对话' : '暂无历史对话，直接提问即可开始'} />
        ) : (
          <>
            {conversations.map((item) => {
              const isSelected = item.id === activeSessionId;
              const isArchived = item.status === 'archived';
              return (
                <div
                  key={item.id}
                  role="button"
                  tabIndex={0}
                  className="atp-conv-item"
                  data-active={isSelected}
                  onClick={() => onSelect(item.id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      onSelect(item.id);
                    }
                  }}
                >
                  <div className="atp-conv-item-main">
                    <Typography.Text strong={isSelected} ellipsis className="atp-conv-item-title">
                      {item.title || '新对话'}
                    </Typography.Text>
                    <Space size={4} wrap style={{ marginTop: 2 }}>
                      {item.running_worker_count > 0 ? (
                        <Badge status="processing" text={<span style={{ fontSize: 11.5 }}>{item.running_worker_count} 个运行中</span>} />
                      ) : null}
                      {item.pending_human_requests_count > 0 ? (
                        <Tag color="gold" style={{ margin: 0, fontSize: 11 }}>待处理 {item.pending_human_requests_count}</Tag>
                      ) : null}
                      {isArchived ? <Tag style={{ margin: 0, fontSize: 11 }}>已归档</Tag> : null}
                    </Space>
                  </div>
                  <Dropdown
                    trigger={['click']}
                    menu={{
                      items: [
                        {
                          key: 'rename',
                          label: '重命名',
                          icon: <EditOutlined />,
                          onClick: (info) => {
                            info.domEvent.stopPropagation();
                            setRenaming(item);
                            setRenameValue(item.title || '');
                          },
                        },
                        {
                          key: 'archive',
                          label: isArchived ? '恢复对话' : '归档对话',
                          icon: isArchived ? <RollbackOutlined /> : <InboxOutlined />,
                          onClick: (info) => {
                            info.domEvent.stopPropagation();
                            void onToggleArchive(item.id, !isArchived, item.revision);
                          },
                        },
                      ],
                    }}
                  >
                    <Button
                      size="small"
                      type="text"
                      aria-label={`管理对话 ${item.title}`}
                      icon={<MoreOutlined />}
                      onClick={(e) => e.stopPropagation()}
                    />
                  </Dropdown>
                </div>
              );
            })}
            {hasMore && onLoadMore ? (
              <div style={{ padding: '6px 4px', textAlign: 'center' }}>
                <Button size="small" block loading={loadingMore} onClick={() => void onLoadMore()}>
                  {loadingMore ? '加载中…' : `加载更多（${conversations.length}/${total ?? conversations.length}）`}
                </Button>
              </div>
            ) : null}
          </>
        )}
      </div>

      <div className="atp-conv-sidebar-footer">
        <Button size="small" type="text" icon={<UnorderedListOutlined />} onClick={() => navigate('/workspace/ai/tasks')}>
          我的任务
        </Button>
        <Button size="small" type="text" icon={<InboxOutlined />} onClick={() => navigate('/workspace/ai/inbox')}>
          待处理
        </Button>
      </div>

      <Modal
        open={Boolean(renaming)}
        title="重命名对话"
        okText="保存"
        cancelText="取消"
        confirmLoading={savingRename}
        onOk={() => void confirmRename()}
        onCancel={() => setRenaming(null)}
      >
        <Input
          aria-label="对话标题"
          maxLength={200}
          value={renameValue}
          onChange={(e) => setRenameValue(e.target.value)}
          onPressEnter={() => void confirmRename()}
        />
      </Modal>
    </div>
  );
}
