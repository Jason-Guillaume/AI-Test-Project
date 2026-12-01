/**
 * 项目概览领域 API：仅聚合当前选中项目的测试资产统计、执行情况与质量趋势，不请求平台级管理统计。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { ApiDefinitionOut, Paginated, ReportTrendPoint, Schemas, TestCaseOut, TestRunOut } from '@/shared/api/types';

export interface ProjectOverviewSummary {
  testCaseTotal: number;
  apiTotal: number;
  defects: Schemas['DefectAnalyticsOut'];
  latestPipeline?: TestRunOut;
  runTotal: number;
  recentRuns: TestRunOut[];
}

export const dashboardApi = {
  projectSummary: async (projectId: number): Promise<ProjectOverviewSummary> => {
    const [casesResp, apisResp, defectsResp, runsResp, pipelinesResp] = await Promise.all([
      httpClient.get<Paginated<TestCaseOut>>(`/projects/${projectId}/test-cases`, { params: { page: 1, page_size: 1 } }),
      httpClient.get<Paginated<ApiDefinitionOut>>(`/projects/${projectId}/apis`, { params: { page: 1, page_size: 1 } }),
      httpClient.get<Schemas['DefectAnalyticsOut']>(`/projects/${projectId}/defects/analytics`),
      httpClient.get<Paginated<TestRunOut>>(`/projects/${projectId}/test-runs`, { params: { page: 1, page_size: 8 } }),
      httpClient.get<Paginated<TestRunOut>>(`/projects/${projectId}/test-runs`, { params: { page: 1, page_size: 1, run_type: 'local_pipeline' } }),
    ]);
    return {
      testCaseTotal: casesResp.data.total,
      apiTotal: apisResp.data.total,
      defects: defectsResp.data,
      latestPipeline: pipelinesResp.data.items[0],
      runTotal: runsResp.data.total,
      recentRuns: runsResp.data.items,
    };
  },
  trend: (projectId: number) =>
    httpClient.get<ReportTrendPoint[]>(`/projects/${projectId}/reports/trend`).then((r) => r.data),
};
