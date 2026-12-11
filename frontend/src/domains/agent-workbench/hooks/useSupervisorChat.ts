import { App } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { buildScopedPageContext } from '../api/contextScopeHelpers';
import { streamSupervisorChat } from '../api/eventStreamReader';
import { superagentApi } from '../api/superagentApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { PageContextState } from '@/shared/context/PageContext';

interface SupervisorChatOptions {
  projectId: number;
  activeTaskId?: number;
  pageContext: PageContextState;
  onRefresh: () => Promise<void>;
  onBumpStream: () => void;
}

export function useSupervisorChat({
  projectId, activeTaskId, pageContext, onRefresh, onBumpStream,
}: SupervisorChatOptions) {
  const { message, modal } = App.useApp();
  const [sendingChat, setSendingChat] = useState(false);
  const [chatDraft, setChatDraft] = useState('');
  const chatRequest = useRef<AbortController | null>(null);
  const draftBufferRef = useRef('');
  const flushTimerRef = useRef<number | null>(null);

  const clearDraftFlush = () => {
    if (flushTimerRef.current !== null) {
      window.clearTimeout(flushTimerRef.current);
      flushTimerRef.current = null;
    }
  };

  // 按 50ms (~20 FPS) 节流将流式文本从 ref 缓冲区合批同步到 React state，防止逐 token 全树重渲染
  const scheduleDraftUpdate = (nextText: string) => {
    draftBufferRef.current = nextText;
    if (flushTimerRef.current !== null) return;
    flushTimerRef.current = window.setTimeout(() => {
      flushTimerRef.current = null;
      setChatDraft(draftBufferRef.current);
    }, 50);
  };

  useEffect(() => () => {
    clearDraftFlush();
    chatRequest.current?.abort();
  }, [activeTaskId]);

  async function sendChat(text: string): Promise<boolean> {
    if (!activeTaskId || chatRequest.current) return false;
    const request = new AbortController();
    chatRequest.current = request;
    draftBufferRef.current = '';
    setSendingChat(true);
    try {
      const result = await streamSupervisorChat(projectId, activeTaskId, {
        message: text,
        page_context: pageContext.resource_type || pageContext.extra_refs.length ? buildScopedPageContext(pageContext) : undefined,
      }, scheduleDraftUpdate, request.signal);
      await onRefresh();
      if (result.proposal?.kind === 'plan_change') {
        const preview = result.proposal.preview?.summary || result.proposal.summary || '已完成节点会保持不变。';
        modal.confirm({
          title: '确认计划变更',
          content: `计划 v${result.proposal.plan_version}：${preview}`,
          okText: '确认变更',
          cancelText: '取消',
          onOk: async () => {
            try {
              await superagentApi.confirmChatAction(projectId, activeTaskId, result.message_id);
              await onRefresh();
              onBumpStream();
              message.success('已确认计划变更');
            } catch (cause) {
              message.error(getErrorMessage(cause));
            }
          },
        });
      } else if (result.proposal?.action) {
        const { action, worker_id: workerId, plan_version: version } = result.proposal;
        const label = { pause: '暂停', resume: '恢复', cancel: '取消', retry: '重试' }[action];
        const target = workerId === null ? `任务 #${activeTaskId}` : `节点 #${workerId}`;
        modal.confirm({
          title: `确认${label}${target}`,
          content: `Supervisor 根据计划 v${version} 提出此操作。`,
          okText: '确认执行',
          cancelText: '返回',
          onOk: async () => {
            try {
              await superagentApi.confirmChatAction(projectId, activeTaskId, result.message_id);
              await onRefresh();
              onBumpStream();
              message.success(`已提交${label}操作`);
            } catch (cause) {
              message.error(getErrorMessage(cause));
            }
          },
        });
      }
      return true;
    } catch (cause) {
      if (!request.signal.aborted) message.error(getErrorMessage(cause));
      return false;
    } finally {
      clearDraftFlush();
      draftBufferRef.current = '';
      chatRequest.current = null;
      setChatDraft('');
      setSendingChat(false);
    }
  }

  return { sendingChat, sendChat, chatDraft, cancelChat: () => chatRequest.current?.abort() };
}
