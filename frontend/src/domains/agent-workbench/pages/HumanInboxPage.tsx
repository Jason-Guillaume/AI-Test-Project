/**
 * 人工介入待处理事项页（/workspace/ai/inbox）：
 * 统一聚合 SuperAgent Inbox（plan_confirm / missing_input / risk_approval / artifact_review）
 * 与传统 Agent 会话工具审批（agent-approvals），支持按类型/状态筛选、提交缺失规则、审批与跳转产物/原任务。
 */
import { ReloadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Segmented, Select, Space, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { superagentApi, type HumanDecision } from '../api/superagentApi';
import { ApprovalCardList } from '../components/ApprovalCardList';
import { HumanRequestCard } from '../components/HumanRequestCard';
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
  const [typeFilter, setTypeFilter] = useState<string>('all');
  const [keyword, setKeyword] = useState('');
  const [respondingId, setRespondingId] = useState<number | null>(null);

  const inboxQuery = useQuery({
    queryKey: ['superagent', projectId, 'inbox'],
    queryFn: () => superagentApi.listInbox(projectId),
  });
  const approvalsQuery = useQuery({
    queryKey: queryKeys.agentWorkbench.approvals(projectId),
    queryFn: () => agentWorkbenchApi.listApprovals(projectId),
  });

  const decideLegacy = useMutation({
    mutationFn: ({ id, approve }: { id: number; approve: boolean }) =>
      agentWorkbenchApi.decideApproval(projectId, id, approve),
    onSuccess: () => {
      message.success('工具审批决策已落库生效');
      void client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.approvals(projectId) });
      void client.invalidateQueries({ queryKey: ['superagent', projectId, 'inbox'] });
    },
    onError: (cause) => message.error(getErrorMessage(cause)),
  });

  async function handleRespondInbox(
    reqId: number,
    decision: HumanDecision,
    responseJson?: Record<string, unknown>,
    comment?: string,
  ) {
    setRespondingId(reqId);
    try {
      await superagentApi.respondInbox(projectId, reqId, {
        decision,
        response_json: responseJson ?? null,
        comment: comment ?? '',
      });
      message.success('人工介入决策已提交生效');
      await Promise.all([
        client.invalidateQueries({ queryKey: ['superagent', projectId, 'inbox'] }),
        client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.approvals(projectId) }),
      ]);
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setRespondingId(null);
    }
  }

  function handleOpenTask(taskId: number, tab?: string, artifactId?: number | null) {
    const query = new URLSearchParams();
    if (tab) query.set('tab', tab);
    if (artifactId) query.set('artifactId', String(artifactId));
    const qs = query.toString();
    navigate(`/workspace/ai/workbench/${taskId}${qs ? `?${qs}` : ''}`);
  }

  const linkedApprovalIds = useMemo(
    () => new Set((inboxQuery.data ?? []).map((x) => x.approval_id).filter((id): id is number => Boolean(id))),
    [inboxQuery.data],
  );

  const kw = keyword.trim().toLowerCase();
  const inboxItems = (inboxQuery.data ?? []).filter((item) => {
    const matchStatus = statusFilter === 'all' || item.status === statusFilter;
    const matchType = typeFilter === 'all' || item.request_type === typeFilter;
    const matchKw = !kw || `${item.title} ${item.prompt} ${item.requested_by_worker} ${item.impact_summary}`.toLowerCase().includes(kw);
    return matchStatus && matchType && matchKw;
  });

  const legacyApprovals = (approvalsQuery.data ?? []).filter((item) => {
    if (linkedApprovalIds.has(item.id)) return false;
    const matchType = typeFilter === 'all' || typeFilter === 'tool_approval';
    const matchStatus = statusFilter === 'all'
      || (statusFilter === 'approved' ? item.status === 'executed' || item.status === 'approved' : item.status === statusFilter);
    const matchKw = !kw || `${item.tool_name} ${item.operation_summary}`.toLowerCase().includes(kw);
    return matchType && matchStatus && matchKw;
  });

  const totalPending = (inboxQuery.data ?? []).filter((x) => x.status === 'pending').length
    + (approvalsQuery.data ?? []).filter((x) => !linkedApprovalIds.has(x.id) && x.status === 'pending').length;

  if (inboxQuery.isPending && approvalsQuery.isPending) return <LoadingState tip="正在加载待处理事项…" />;
  if (inboxQuery.isError) return <ErrorState error={inboxQuery.error} onRetry={inboxQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="待处理事项 (Human Inbox)"
        subtitle="集中处理计划确认、缺失业务规则补充、高风险工具审批与结构化草稿产物审核入库"
        extra={(
          <Space>
            <Tag color="gold">待处理总计 {totalPending}</Tag>
            <Button icon={<ReloadOutlined />} onClick={() => { void inboxQuery.refetch(); void approvalsQuery.refetch(); }}>刷新</Button>
            <Button onClick={() => navigate('/workspace/ai/workbench')}>返回工作台</Button>
          </Space>
        )}
      />

      <Card size="small">
        <div className="atp-toolbar">
          <Space wrap size={8}>
            <Segmented
              value={statusFilter}
              onChange={(val) => setStatusFilter(String(val))}
              options={[
                { label: '待处理', value: 'pending' },
                { label: '已通过', value: 'approved' },
                { label: '已拒绝', value: 'rejected' },
                { label: '全部状态', value: 'all' },
              ]}
            />
            <Select
              size="small"
              aria-label="筛选事项类型"
              style={{ width: 164 }}
              value={typeFilter}
              onChange={setTypeFilter}
              options={[
                { value: 'all', label: '全部类型' },
                { value: 'plan_confirm', label: '计划确认' },
                { value: 'missing_input', label: '缺失信息补充' },
                { value: 'risk_approval', label: '高风险审批' },
                { value: 'artifact_review', label: '产物审核入库' },
                { value: 'tool_approval', label: '单会话工具审批' },
              ]}
            />
          </Space>
          <Input.Search
            allowClear
            placeholder="搜索标题、Worker、规则或工具"
            style={{ width: 250 }}
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>

        <Space direction="vertical" size={12} className="atp-full-width">
          {typeFilter !== 'tool_approval' && inboxItems.length > 0 ? (
            inboxItems.map((item) => (
              <HumanRequestCard
                key={item.id}
                item={item}
                loading={respondingId === item.id}
                onRespond={handleRespondInbox}
                onOpenTask={handleOpenTask}
              />
            ))
          ) : null}

          {legacyApprovals.length > 0 ? (
            <Card size="small" title={`关联会话工具审批 (${legacyApprovals.length})`}>
              <ApprovalCardList
                approvals={legacyApprovals}
                loading={decideLegacy.isPending}
                onDecide={(id, approve) => decideLegacy.mutate({ id, approve })}
              />
            </Card>
          ) : null}

          {inboxItems.length === 0 && legacyApprovals.length === 0 ? (
            <EmptyState description="当前筛选条件下暂无待处理事项" />
          ) : null}
        </Space>
      </Card>
    </div>
  );
}
