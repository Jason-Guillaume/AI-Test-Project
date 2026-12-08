/**
 * SuperAgent 历史对话服务端分页 Hook：
 * 对接 GET /projects/{projectId}/superagent/conversations/paged，支持关键词筛选、归档切换、页码与追加加载。
 */
import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { conversationApi, type ConversationSummary } from '../api/conversationApi';

const DEFAULT_PAGE_SIZE = 20;

export function useConversationList(projectId: number) {
  const [searchText, setSearchTextState] = useState('');
  const [includeArchived, setIncludeArchivedState] = useState(false);
  const [page, setPage] = useState(1);
  const [extraItems, setExtraItems] = useState<ConversationSummary[]>([]);
  const [loadingMore, setLoadingMore] = useState(false);

  useEffect(() => {
    setPage(1);
    setExtraItems([]);
    setLoadingMore(false);
  }, [projectId, searchText, includeArchived]);

  const setSearchText = useCallback((q: string) => {
    setSearchTextState(q);
    setPage(1);
  }, []);

  const setIncludeArchived = useCallback((val: boolean) => {
    setIncludeArchivedState(val);
    setPage(1);
  }, []);

  const firstPageQuery = useQuery({
    queryKey: ['superagent', projectId, 'conversations', 'paged', searchText.trim(), includeArchived, 1, DEFAULT_PAGE_SIZE],
    queryFn: () =>
      conversationApi.listPaged(projectId, {
        page: 1,
        page_size: DEFAULT_PAGE_SIZE,
        keyword: searchText.trim() || undefined,
        include_archived: includeArchived,
      }),
  });

  const conversations = useMemo(() => {
    const firstItems = firstPageQuery.data?.items ?? [];
    if (extraItems.length === 0) return firstItems;
    const seen = new Set(firstItems.map((c) => c.id));
    const merged = [...firstItems];
    for (const item of extraItems) {
      if (!seen.has(item.id)) {
        seen.add(item.id);
        merged.push(item);
      }
    }
    return merged;
  }, [firstPageQuery.data?.items, extraItems]);

  const total = firstPageQuery.data?.total ?? conversations.length;
  const hasMoreConversations = conversations.length < total;

  const loadMoreConversations = useCallback(async () => {
    if (loadingMore || !hasMoreConversations) return;
    const nextPage = page + 1;
    setLoadingMore(true);
    try {
      const res = await conversationApi.listPaged(projectId, {
        page: nextPage,
        page_size: DEFAULT_PAGE_SIZE,
        keyword: searchText.trim() || undefined,
        include_archived: includeArchived,
      });
      setExtraItems((prev) => [...prev, ...(res.items ?? [])]);
      setPage(nextPage);
    } finally {
      setLoadingMore(false);
    }
  }, [hasMoreConversations, includeArchived, loadingMore, page, projectId, searchText]);

  const refetchConversations = useCallback(async () => {
    setPage(1);
    setExtraItems([]);
    return firstPageQuery.refetch();
  }, [firstPageQuery]);

  return {
    searchText,
    setSearchText,
    includeArchived,
    setIncludeArchived,
    conversations,
    conversationsTotal: total,
    hasMoreConversations,
    loadingMoreConversations: loadingMore,
    loadMoreConversations,
    conversationsLoading: firstPageQuery.isPending,
    conversationsError: firstPageQuery.error,
    refetchConversations,
  };
}
