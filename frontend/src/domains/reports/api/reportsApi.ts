/**
 * 报告中心领域 API：报告列表、历史趋势、公开分享与运行明细查询。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Paginated, ReportOut, ReportTrendPoint, TestResultOut } from '@/shared/api/types';

export const reportsApi = {
  list: (projectId: number, params: { page?: number; page_size?: number; report_type?: string }) =>
    httpClient.get<Paginated<ReportOut>>(`/projects/${projectId}/reports`, { params }).then((r) => r.data),
  trend: (projectId: number) =>
    httpClient.get<ReportTrendPoint[]>(`/projects/${projectId}/reports/trend`).then((r) => r.data),
  share: (projectId: number, reportId: number) =>
    httpClient
      .post<{ share_token: string }>(`/projects/${projectId}/reports/${reportId}/share`, { expires_hours: 72 })
      .then((r) => r.data),
  getPublicReport: (token: string) =>
    httpClient.get<Record<string, unknown>>(`/public/reports/${token}`).then((r) => r.data),
  listRunResults: (projectId: number, runId: number) =>
    httpClient.get<TestResultOut[]>(`/projects/${projectId}/test-runs/${runId}/results`).then((r) => r.data),
};
