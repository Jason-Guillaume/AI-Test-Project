/**
 * 用例列表当前页的执行摘要（绑定数与推导状态），按页批量请求，查询次数与页大小无关。
 */
import { useQuery } from '@tanstack/react-query';
import { httpClient } from '@/shared/api/httpClient';

export interface LinkedApiBrief {
  id: number;
  method: string;
  path: string;
  name: string;
}

export interface CaseExecutionSummary {
  link_count: number;
  linked_api?: LinkedApiBrief | null;
  derived_status: string;
}

export function useCaseExecutionSummary(projectId: number, caseIds: number[]) {
  return useQuery({
    queryKey: ['project', projectId, 'test-cases', 'execution-summary', caseIds],
    queryFn: () =>
      httpClient
        .get<Record<string, CaseExecutionSummary>>(`/projects/${projectId}/case-execution-summary`, {
          params: { case_ids: caseIds },
          paramsSerializer: { indexes: null },
        })
        .then((r) => r.data),
    enabled: caseIds.length > 0,
  });
}
