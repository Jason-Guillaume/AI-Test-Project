/**
 * SuperAgent 会话历史游标分页 Hook：
 * - 默认加载最新页（50 条），按稳定 before 游标向上翻页并按消息 ID 去重归并；
 * - 校验请求归属（projectId + sessionId），切换会话后到达的旧历史页直接丢弃；
 * - 严格区分 403/404 与瞬时网络/5xx 故障，仅在 403/404 时通知外层重置选中会话。
 */
import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { conversationApi, type ConversationMessage } from '../api/conversationApi';
import { isNotFoundOrForbiddenError, mergeMessagesById } from '../api/conversationStateHelpers';
import { getErrorMessage } from '@/shared/api/httpClient';

export function useConversationHistory(
  projectId: number,
  activeSessionId: number | null,
  onInvalidSession: () => void,
) {
  const [olderMessages, setOlderMessages] = useState<ConversationMessage[]>([]);
  const [olderCursor, setOlderCursor] = useState<string | null>(null);
  const [olderHasMore, setOlderHasMore] = useState<boolean | null>(null);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [earlierError, setEarlierError] = useState<string | null>(null);

  const scopeRef = useRef({ projectId, sessionId: activeSessionId });
  const unmountedRef = useRef(false);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
    };
  }, []);

  useEffect(() => {
    scopeRef.current = { projectId, sessionId: activeSessionId };
    setOlderMessages([]);
    setOlderCursor(null);
    setOlderHasMore(null);
    setLoadingEarlier(false);
    setEarlierError(null);
  }, [projectId, activeSessionId]);

  const detailQuery = useQuery({
    queryKey: ['superagent', projectId, 'conversation-detail', activeSessionId],
    queryFn: () => conversationApi.get(projectId, activeSessionId!, { limit: 50 }),
    enabled: Boolean(activeSessionId),
    retry: false,
  });

  useEffect(() => {
    if (detailQuery.isError && activeSessionId && isNotFoundOrForbiddenError(detailQuery.error)) {
      onInvalidSession();
    }
  }, [detailQuery.isError, detailQuery.error, activeSessionId, onInvalidSession]);

  const messages = useMemo(
    () => mergeMessagesById(olderMessages, detailQuery.data?.messages ?? []),
    [olderMessages, detailQuery.data?.messages],
  );
  const hasMoreMessages = olderHasMore ?? Boolean(detailQuery.data?.has_more);
  const nextBeforeCursor = olderHasMore !== null ? olderCursor : (detailQuery.data?.next_before_cursor ?? null);

  const loadEarlierMessages = useCallback(async () => {
    const sid = activeSessionId;
    const cursor = nextBeforeCursor;
    if (!sid || !cursor || loadingEarlier) return;
    setLoadingEarlier(true);
    setEarlierError(null);
    try {
      const page = await conversationApi.listMessages(projectId, sid, { before: cursor, limit: 50 });
      if (unmountedRef.current || scopeRef.current.projectId !== projectId || scopeRef.current.sessionId !== sid) return;
      setOlderMessages((prev) => mergeMessagesById(page.messages, prev));
      setOlderCursor(page.next_before_cursor);
      setOlderHasMore(page.has_more);
    } catch (cause) {
      if (!unmountedRef.current && scopeRef.current.projectId === projectId && scopeRef.current.sessionId === sid) {
        setEarlierError(getErrorMessage(cause));
      }
    } finally {
      if (!unmountedRef.current && scopeRef.current.projectId === projectId && scopeRef.current.sessionId === sid) {
        setLoadingEarlier(false);
      }
    }
  }, [activeSessionId, loadingEarlier, nextBeforeCursor, projectId]);

  return {
    detail: detailQuery.data,
    detailLoading: detailQuery.isPending && Boolean(activeSessionId),
    detailError: detailQuery.isError ? detailQuery.error : null,
    refetchDetail: detailQuery.refetch,
    messages,
    hasMoreMessages,
    loadingEarlier,
    earlierError,
    loadEarlierMessages,
  };
}
