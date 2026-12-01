/**
 * 项目概览领域 API：聚合平台总览、项目报告趋势与近期执行记录。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { DashboardOverviewOut, Paginated, ReportTrendPoint, TestRunOut } from '@/shared/api/types';

export const dashboardApi = {
  overview: () => httpClient.get<DashboardOverviewOut>('/dashboard/overview').then((r) => r.data),
  trend: (projectId: number) =>
    httpClient.get<ReportTrendPoint[]>(`/projects/${projectId}/reports/trend`).then((r) => r.data),
  recentRuns: (projectId: number) =>
    httpClient
      .get<Paginated<TestRunOut>>(`/projects/${projectId}/test-runs`, { params: { page: 1, page_size: 8 } })
      .then((r) => r.data),
};
