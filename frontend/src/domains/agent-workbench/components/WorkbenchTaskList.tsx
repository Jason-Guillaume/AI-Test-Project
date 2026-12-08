/**
 * 工作台左栏任务列表：对接服务端分页接口（关键词检索、稳定排序、追加加载），
 * 显示服务端总数，避免在截断数据上做纯前端过滤。
 */
import { useInfiniteQuery } from '@tanstack/react-query';
import { Button, Input, Space, Tag, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { superagentApi } from '../api/superagentApi';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';

const PAGE_SIZE = 30;

interface WorkbenchTaskListProps {
  projectId: number;
  activeTaskId?: number;
  onSelect: (taskId: number) => void;
  onTotalChange?: (total: number) => void;
}

export function WorkbenchTaskList({ projectId, activeTaskId, onSelect, onTotalChange }: WorkbenchTaskListProps) {
  const [keyword, setKeyword] = useState('');
  const query = useInfiniteQuery({
    queryKey: ['superagent', projectId, 'tasks', 'workbench-paged', keyword],
    initialPageParam: 1,
    queryFn: ({ pageParam }) =>
      superagentApi.listTasksPaged(projectId, {
        page: pageParam,
        page_size: PAGE_SIZE,
        keyword: keyword || undefined,
        sort_by: 'id',
        sort_order: 'desc',
      }),
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((sum, p) => sum + p.items.length, 0);
      return loaded < last.total && last.items.length > 0 ? last.page + 1 : undefined;
    },
  });
  const tasks = useMemo(() => {
    // 追加加载期间若有新任务插入，按 ID 去重避免重复行
    const seen = new Set<number>();
    return (query.data?.pages ?? []).flatMap((p) => p.items).filter((t) => (seen.has(t.id) ? false : (seen.add(t.id), true)));
  }, [query.data?.pages]);
  const total = query.data?.pages[0]?.total ?? 0;
  useEffect(() => {
    if (query.data) onTotalChange?.(total);
  }, [onTotalChange, query.data, total]);

  return (
    <Space direction="vertical" size={8} className="atp-full-width">
      <Input.Search
        size="small"
        allowClear
        placeholder="搜索任务标题、目标或 ID（回车检索）"
        onSearch={(v) => setKeyword(v.trim())}
      />
      {query.isPending ? <LoadingState /> : query.isError ? <ErrorState error={query.error} onRetry={query.refetch} /> : tasks.length === 0 ? (
        <EmptyState description={keyword ? '没有匹配的任务' : '暂无协作任务，前往「AI 对话」即可直接提问或发起任务'} />
      ) : (
        <div className="atp-session-list">
          {tasks.map((item) => (
            <Button
              key={item.id}
              type={item.id === activeTaskId ? 'primary' : 'text'}
              style={{ height: 'auto', paddingBlock: 6, whiteSpace: 'normal' }}
              onClick={() => onSelect(item.id)}
            >
              <Space direction="vertical" size={2} className="atp-full-width">
                <Typography.Text strong style={{ color: 'inherit', fontSize: 13 }} ellipsis>#{item.id} {item.title}</Typography.Text>
                <Space size={4} wrap>
                  <StatusTag value={item.phase} />
                  <Tag style={{ margin: 0 }}>v{item.current_plan_version}</Tag>
                </Space>
              </Space>
            </Button>
          ))}
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>已显示 {tasks.length} / {total}</Typography.Text>
          {query.hasNextPage ? (
            <Button size="small" block loading={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
              加载更多
            </Button>
          ) : null}
        </div>
      )}
    </Space>
  );
}
