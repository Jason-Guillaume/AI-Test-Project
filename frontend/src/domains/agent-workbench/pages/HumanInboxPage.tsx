/**
 * 人工介入待处理事项页（/workspace/ai/inbox）：
 * 聚合待确认计划、待补充信息、高风险操作审批与待审产物草稿，支持筛选、批准/拒绝与回跳原任务。
 */
import { ReloadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Segmented, Space, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { ApprovalCardList } from '../components/ApprovalCardList';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function HumanInboxPage() {
  const { projectId } = useWorkspace();
  if (!projectId) return <ProjectRequiredState />;
  return <HumanInboxBody projectId={projectId} />;
}

function HumanInboxBody({ projectId }: { projectId: number }) {
  const { message } = App.useApp();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [statusFilter, setStatusFilter] = useState<string>('pending');
  const [keyword, setKeyword] = useState('');

  const approvals = useQuery({
    queryKey: queryKeys.agentWorkbench.approvals(projectId),
    queryFn: () => agentWorkbenchApi.listApprovals(projectId),
  });

  const decide = useMutation({
    mutationFn: ({ id, approve }: { id: number; approve: boolean }) =>
      agentWorkbenchApi.decideApproval(projectId, id, approve),
    onSuccess: () => {
      message.success('审批决策已落库生效');
      void client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.approvals(projectId) });
    },
    onError: (cause) => message.error(getErrorMessage(cause)),
  });

  if (approvals.isPending) return <LoadingState tip="正在加载待处理事项…" />;
  if (approvals.isError) return <ErrorState error={approvals.error} onRetry={approvals.refetch} />;

  const items = (approvals.data ?? []).filter((item) => {
    const matchStatus = statusFilter === 'all' || item.status === statusFilter;
    const matchKey = !keyword.trim() || `${item.tool_name} ${item.operation_summary}`.toLowerCase().includes(keyword.trim().toLowerCase());
    return matchStatus && matchKey;
  });

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="待处理事项"
        subtitle="集中处理计划确认、缺失信息补充、高风险工具审批与结构化产物审核"
        extra={(
          <Space>
            <Tag color="gold">待处理 {items.filter((x) => x.status === 'pending').length}</Tag>
            <Button icon={<ReloadOutlined />} onClick={() => void approvals.refetch()}>刷新</Button>
            <Button onClick={() => navigate('/workspace/ai/workbench')}>返回工作台</Button>
          </Space>
        )}
      />
      <Card size="small">
        <div className="atp-toolbar">
          <Segmented
            value={statusFilter}
            onChange={(val) => setStatusFilter(String(val))}
            options={[
              { label: '待处理', value: 'pending' },
              { label: '已处理', value: 'executed' },
              { label: '已拒绝', value: 'rejected' },
              { label: '全部', value: 'all' },
            ]}
          />
          <Input.Search
            allowClear
            placeholder="搜索工具或操作说明"
            style={{ width: 240 }}
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>
        {items.length === 0 ? (
          <EmptyState description="当前筛选条件下暂无待处理事项" />
        ) : (
          <ApprovalCardList
            approvals={items}
            loading={decide.isPending}
            onDecide={(id, approve) => decide.mutate({ id, approve })}
          />
        )}
      </Card>
    </div>
  );
}
