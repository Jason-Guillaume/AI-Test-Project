/**
 * 通用远程搜索与分页资源选择器：支持防抖检索与「加载更多」，确保超过首页的授权资源也可准确检索选中。
 */
import { useQuery } from '@tanstack/react-query';
import { Button, Divider, Select, Spin } from 'antd';
import type { SelectProps } from 'antd';
import { useEffect, useMemo, useState } from 'react';

export interface RemoteSelectOption {
  value: number | string;
  label: string;
}

interface RemoteResourceSelectProps
  extends Omit<SelectProps<number | string>, 'options' | 'onSearch' | 'filterOption'> {
  queryKeyPrefix: readonly unknown[];
  fetchPage: (params: { page: number; page_size: number; keyword?: string }) => Promise<{
    items: RemoteSelectOption[];
    total: number;
  }>;
  pageSize?: number;
  fallbackOption?: RemoteSelectOption | null;
}

export function RemoteResourceSelect({
  queryKeyPrefix,
  fetchPage,
  pageSize = 30,
  fallbackOption,
  ...rest
}: RemoteResourceSelectProps) {
  const [searchInput, setSearchInput] = useState('');
  const [debouncedKeyword, setDebouncedKeyword] = useState('');
  const [page, setPage] = useState(1);
  const [accumulated, setAccumulated] = useState<RemoteSelectOption[]>([]);

  useEffect(() => {
    if (searchInput.trim() === debouncedKeyword) return;
    const timer = window.setTimeout(() => {
      setDebouncedKeyword(searchInput.trim());
      setPage(1);
      setAccumulated([]);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput, debouncedKeyword]);

  const query = useQuery({
    queryKey: [...queryKeyPrefix, debouncedKeyword, page, pageSize],
    queryFn: () => fetchPage({ page, page_size: pageSize, keyword: debouncedKeyword || undefined }),
  });

  useEffect(() => {
    if (!query.data) return;
    setAccumulated((prev) => {
      if (page === 1) return query.data.items;
      const seen = new Set(prev.map((item) => item.value));
      const merged = [...prev];
      query.data.items.forEach((item) => {
        if (!seen.has(item.value)) merged.push(item);
      });
      return merged;
    });
  }, [query.data, page]);

  const options = useMemo(() => {
    const base = accumulated.length > 0 ? accumulated : (query.data?.items ?? []);
    if (!debouncedKeyword && fallbackOption && !base.some((item) => item.value === fallbackOption.value)) {
      return [fallbackOption, ...base];
    }
    return base;
  }, [accumulated, query.data?.items, fallbackOption, debouncedKeyword]);

  const total = query.data?.total ?? options.length;
  const shown = accumulated.length || query.data?.items.length || 0;
  const hasMore = shown < total;

  return (
    <Select
      showSearch
      filterOption={false}
      onSearch={setSearchInput}
      notFoundContent={query.isFetching ? <Spin size="small" /> : '无匹配记录'}
      options={options}
      popupRender={(menu) => (
        <>
          {menu}
          {hasMore && (
            <>
              <Divider style={{ margin: '4px 0' }} />
              <div style={{ padding: '4px 8px', textAlign: 'center' }}>
                <Button
                  type="link"
                  size="small"
                  loading={query.isFetching}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => setPage((p) => p + 1)}
                >
                  加载更多（已显示 {shown} / 共 {total} 条）
                </Button>
              </div>
            </>
          )}
        </>
      )}
      {...rest}
    />
  );
}
