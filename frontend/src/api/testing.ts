/**
 * P2-P3 业务模块强类型 API 客户端（全部直连后端 /api/v1/*）。
 */
import { httpClient } from '@/api/client';
import type { Paginated } from '@/api/endpoints';

export interface ApiDef {
  id: number;
  project_id: number;
  name: string;
  method: string;
  path: string;
  version: number;
  source_type: string;
  headers: Record<string, string>;
  body_type: string;
  body_content?: unknown;
  updated_at: string;
}

export interface TestCaseItem {
  id: number;
  project_id: number;
  suite_id?: number | null;
  api_definition_id?: number | null;
  title: string;
  case_type: string;
  priority: string;
  review_status: string;
  version: number;
  created_at: string;
}

export interface TestSuiteItem {
  id: number;
  name: string;
  execution_mode: string;
  description: string;
}

export interface TestPlanItem {
  id: number;
  name: string;
  version_name: string;
  status: string;
  created_at: string;
}

export interface ScenarioItem {
  id: number;
  name: string;
  description: string;
  steps: unknown[];
  version: number;
}

export interface DefectItem {
  id: number;
  defect_key: string;
  title: string;
  category: string;
  severity: string;
  priority: string;
  status: string;
  fix_record: string;
  created_at: string;
}

export interface DefectShareBatch {
  id: number;
  title: string;
  share_token: string;
  expires_at: string;
  revoked_at?: string | null;
  require_review_before_writeback: boolean;
}

export interface ReportItem {
  id: number;
  run_id?: number | null;
  report_type: string;
  title: string;
  summary_json: Record<string, unknown>;
  created_at: string;
}

export const apiTestingApi = {
  list: (pid: number, params: { page?: number; page_size?: number; keyword?: string }) =>
    httpClient.get<Paginated<ApiDef>>(`/projects/${pid}/apis`, { params }).then((r) => r.data),
  create: (pid: number, body: { name: string; method: string; path: string; body_type?: string }) =>
    httpClient.post<ApiDef>(`/projects/${pid}/apis`, body).then((r) => r.data),
  importApis: (pid: number, body: { source_type: 'openapi' | 'curl' | 'postman' | 'bruno'; content: string }) =>
    httpClient.post(`/projects/${pid}/apis/import`, body).then((r) => r.data),
  debug: (pid: number, apiId: number, body: { base_url_override?: string; environment_id?: number }) =>
    httpClient.post(`/projects/${pid}/apis/${apiId}/debug`, body).then((r) => r.data),
};

export const testMgmtApi = {
  listCases: (pid: number, params: { page?: number; page_size?: number; keyword?: string }) =>
    httpClient.get<Paginated<TestCaseItem>>(`/projects/${pid}/test-cases`, { params }).then((r) => r.data),
  createCase: (pid: number, body: { title: string; case_type: string; priority: string; suite_id?: number; api_definition_id?: number }) =>
    httpClient.post<TestCaseItem>(`/projects/${pid}/test-cases`, body).then((r) => r.data),
  reviewCase: (pid: number, caseId: number, review_status: 'approved' | 'rejected') =>
    httpClient.post(`/projects/${pid}/test-cases/${caseId}/review`, { review_status }).then((r) => r.data),
  listSuites: (pid: number) => httpClient.get<TestSuiteItem[]>(`/projects/${pid}/test-suites`).then((r) => r.data),
  createSuite: (pid: number, body: { name: string; execution_mode?: string }) =>
    httpClient.post<TestSuiteItem>(`/projects/${pid}/test-suites`, body).then((r) => r.data),
  executeSuite: (pid: number, suiteId: number) =>
    httpClient.post(`/projects/${pid}/test-suites/${suiteId}/execute`, {}).then((r) => r.data),
  listPlans: (pid: number) => httpClient.get<TestPlanItem[]>(`/projects/${pid}/test-plans`).then((r) => r.data),
  createPlan: (pid: number, body: { name: string; version_name?: string; suite_ids?: number[] }) =>
    httpClient.post<TestPlanItem>(`/projects/${pid}/test-plans`, body).then((r) => r.data),
  executePlan: (pid: number, planId: number) =>
    httpClient.post(`/projects/${pid}/test-plans/${planId}/execute`, {}).then((r) => r.data),
  listScenarios: (pid: number) => httpClient.get<ScenarioItem[]>(`/projects/${pid}/scenarios`).then((r) => r.data),
  createScenario: (pid: number, body: { name: string; description?: string; steps: unknown[] }) =>
    httpClient.post<ScenarioItem>(`/projects/${pid}/scenarios`, body).then((r) => r.data),
  executeScenario: (pid: number, scId: number) =>
    httpClient.post(`/projects/${pid}/scenarios/${scId}/execute`, {}).then((r) => r.data),
};

export const defectsApi = {
  list: (pid: number, params: { page?: number; page_size?: number; keyword?: string }) =>
    httpClient.get<Paginated<DefectItem>>(`/projects/${pid}/defects`, { params }).then((r) => r.data),
  create: (pid: number, body: { title: string; severity: string; priority: string; reproduction_steps?: string }) =>
    httpClient.post<DefectItem>(`/projects/${pid}/defects`, body).then((r) => r.data),
  updateStatus: (pid: number, defectId: number, status: string) =>
    httpClient.patch<DefectItem>(`/projects/${pid}/defects/${defectId}`, { status }).then((r) => r.data),
  listShares: (pid: number) => httpClient.get<DefectShareBatch[]>(`/projects/${pid}/defect-shares`).then((r) => r.data),
  createShare: (pid: number, body: { title: string; defect_ids: number[]; expires_hours?: number }) =>
    httpClient.post<DefectShareBatch>(`/projects/${pid}/defect-shares`, body).then((r) => r.data),
  revokeShare: (pid: number, batchId: number) =>
    httpClient.post(`/projects/${pid}/defect-shares/${batchId}/revoke`).then(() => undefined),
  getPublicShare: (token: string) => httpClient.get(`/public/defect-shares/${token}`).then((r) => r.data),
  submitPublicFeedback: (token: string, defectId: number, body: { proposed_status: string; fix_note: string; operator_name: string }) =>
    httpClient.post(`/public/defect-shares/${token}/defects/${defectId}/feedback`, body).then((r) => r.data),
};

export const reportsApi = {
  list: (pid: number, params: { page?: number; page_size?: number; report_type?: string }) =>
    httpClient.get<Paginated<ReportItem>>(`/projects/${pid}/reports`, { params }).then((r) => r.data),
  trend: (pid: number) => httpClient.get(`/projects/${pid}/reports/trend`).then((r) => r.data),
  share: (pid: number, reportId: number) =>
    httpClient.post<{ share_token: string }>(`/projects/${pid}/reports/${reportId}/share`, { expires_hours: 72 }).then((r) => r.data),
};

export const automationApi = {
  listConnections: (pid: number) => httpClient.get(`/projects/${pid}/ci-connections`).then((r) => r.data),
  createConnection: (pid: number, body: { name: string; provider: string; base_url: string }) =>
    httpClient.post(`/projects/${pid}/ci-connections`, body).then((r) => r.data),
  listRepos: (pid: number) => httpClient.get(`/projects/${pid}/git-repositories`).then((r) => r.data),
  createRepo: (pid: number, body: { name: string; repo_url: string; default_branch: string }) =>
    httpClient.post(`/projects/${pid}/git-repositories`, body).then((r) => r.data),
  listPipelines: (pid: number) => httpClient.get(`/projects/${pid}/pipelines`).then((r) => r.data),
  createPipeline: (pid: number, body: { name: string; connection_id?: number; repository_id?: number }) =>
    httpClient.post(`/projects/${pid}/pipelines`, body).then((r) => r.data),
  triggerPipeline: (pid: number, pipeId: number, branch = 'main') =>
    httpClient.post(`/projects/${pid}/pipelines/${pipeId}/trigger`, { branch }).then((r) => r.data),
  listJobs: (pid: number) => httpClient.get(`/projects/${pid}/jobs`, { params: { page: 1, page_size: 20 } }).then((r) => r.data),
};

export const toolboxApi = {
  invokeDataTool: (pid: number, tool_name: string, payload: Record<string, unknown>) =>
    httpClient.post(`/projects/${pid}/data-factory/invoke`, { tool_name, payload }).then((r) => r.data),
  listPools: (pid: number) => httpClient.get(`/projects/${pid}/data-pools`).then((r) => r.data),
  generatePool: (pid: number, body: { name: string; count: number }) =>
    httpClient.post(`/projects/${pid}/data-pools/generate`, body).then((r) => r.data),
  cleanupPool: (pid: number, poolId: number) =>
    httpClient.post(`/projects/${pid}/data-pools/${poolId}/cleanup`).then((r) => r.data),
  listMocks: (pid: number) => httpClient.get(`/projects/${pid}/mock-rules`).then((r) => r.data),
  createMock: (pid: number, body: { name: string; method: string; path_pattern: string; response_status: number; response_body: unknown }) =>
    httpClient.post(`/projects/${pid}/mock-rules`, body).then((r) => r.data),
  listWebPages: (pid: number) => httpClient.get(`/projects/${pid}/web-pages`).then((r) => r.data),
  createWebPage: (pid: number, body: { name: string; url_path: string }) =>
    httpClient.post(`/projects/${pid}/web-pages`, body).then((r) => r.data),
  listSecurityScans: (pid: number) => httpClient.get(`/projects/${pid}/security-scans`).then((r) => r.data),
  listSecurityFindings: (pid: number) => httpClient.get(`/projects/${pid}/security-findings`).then((r) => r.data),
};
