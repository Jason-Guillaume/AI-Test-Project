/**
 * 接口目录树与未分类计数共享数据 Hook：聚合目录列表、目录树与全量接口总数计算。
 */
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useMemo } from 'react';
import { apiTestingApi, calcTotalAllApis } from '@/domains/api-testing/api/apiTestingApi';
import { queryKeys } from '@/shared/api/queryKeys';

export function useApiCollectionTreeData(projectId: number | null | undefined) {
  const queryClient = useQueryClient();
  const pid = projectId ?? 0;

  const collectionsQuery = useQuery({
    queryKey: queryKeys.apiTesting.collections(pid),
    queryFn: () => apiTestingApi.listCollections(projectId!),
    enabled: Boolean(projectId),
  });
  const treeQuery = useQuery({
    queryKey: queryKeys.apiTesting.collectionTree(pid),
    queryFn: () => apiTestingApi.getCollectionTree(projectId!),
    enabled: Boolean(projectId),
  });
  const uncategorizedQuery = useQuery({
    queryKey: queryKeys.apiTesting.uncategorizedCount(pid),
    queryFn: () => apiTestingApi.listApis(projectId!, { page: 1, page_size: 1, uncategorized: true }),
    enabled: Boolean(projectId),
  });

  const uncategorizedCount = uncategorizedQuery.data?.total ?? 0;
  const totalReady = treeQuery.data !== undefined && uncategorizedQuery.data !== undefined;
  const totalAllApis = useMemo(
    () => (totalReady ? calcTotalAllApis(treeQuery.data ?? [], uncategorizedCount) : undefined),
    [totalReady, treeQuery.data, uncategorizedCount],
  );

  const invalidateApiAssets = () => {
    if (!projectId) return;
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'apis'] });
    void queryClient.invalidateQueries({ queryKey: queryKeys.apiTesting.collectionTree(projectId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.apiTesting.collections(projectId) });
  };

  return {
    collections: collectionsQuery.data ?? [],
    treeNodes: treeQuery.data ?? [],
    treeLoading: treeQuery.isLoading,
    treeError: treeQuery.error,
    refetchTree: () => void treeQuery.refetch(),
    uncategorizedCount,
    totalAllApis,
    invalidateApiAssets,
  };
}
