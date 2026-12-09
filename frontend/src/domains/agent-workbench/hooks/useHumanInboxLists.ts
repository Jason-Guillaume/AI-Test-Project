/**
 * 人工介入待处理事项的服务端分页 Hook：
 * SuperAgent Inbox 与未关联会话工具审批分别分页，状态/类型/关键词筛选全部在服务端完成，
 * 待处理总数取自服务端（不受当前筛选与分页截断影响）。
 */
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { superagentApi } from '../api/superagentApi';
import { queryKeys } from '@/shared/api/queryKeys';

export const INBOX_PAGE_SIZE = 10;
export const TOOL_APPROVAL_TYPE = 'tool_approval';

export function useHumanInboxLists(projectId: number) {
  const [statusFilter, setStatusFilter] = useState<string>('pending');
  const [typeFilter, setTypeFilter] = useState<string>('all');
  const [keyword, setKeyword] = useState('');
  const [inboxPage, setInboxPage] = useState(1);
  const [approvalPage, setApprovalPage] = useState(1);
  useEffect(() => {
    setInboxPage(1);
    setApprovalPage(1);
  }, [projectId, statusFilter, typeFilter, keyword]);

  const status = statusFilter === 'all' ? undefined : statusFilter;
  const requestType = typeFilter === 'all' || typeFilter === TOOL_APPROVAL_TYPE ? undefined : typeFilter;
  const inboxQuery = useQuery({
    queryKey: ['superagent', projectId, 'inbox', 'paged', status, requestType, keyword, inboxPage],
    queryFn: () =>
      superagentApi.listInboxPaged(projectId, {
        status, request_type: requestType, keyword: keyword || undefined, page: inboxPage, page_size: INBOX_PAGE_SIZE,
      }),
    placeholderData: keepPreviousData,
  });
  const approvalsQuery = useQuery({
    queryKey: [...queryKeys.agentWorkbench.approvals(projectId), 'paged', status, keyword, approvalPage],
    queryFn: () =>
      agentWorkbenchApi.listUnlinkedApprovalsPaged(projectId, {
        status, keyword: keyword || undefined, page: approvalPage, page_size: INBOX_PAGE_SIZE,
      }),
    placeholderData: keepPreviousData,
  });

  const showInbox = typeFilter !== TOOL_APPROVAL_TYPE;
  const showApprovals = typeFilter === 'all' || typeFilter === TOOL_APPROVAL_TYPE;
  const pendingKnown = inboxQuery.data !== undefined && approvalsQuery.data !== undefined;
  const totalPending = (inboxQuery.data?.pending_total ?? 0) + (approvalsQuery.data?.pending_total ?? 0);
  return {
    statusFilter, setStatusFilter, typeFilter, setTypeFilter, keyword, setKeyword,
    inboxQuery, approvalsQuery, inboxPage, setInboxPage, approvalPage, setApprovalPage,
    showInbox, showApprovals, totalPending: pendingKnown ? totalPending : null,
  };
}
