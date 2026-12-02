/**
 * 测试管理领域 API：用例 CRUD/审核/批量操作/导入导出/AI草稿、测试套件、测试计划与运行结果。
 */
import { httpClient } from '@/shared/api/httpClient';
import type {
  Paginated,
  Schemas,
  TestCaseOut,
  TestPlanOut,
  TestResultOut,
  TestRunOut,
  TestSuiteOut,
} from '@/shared/api/types';

export const testManagementApi = {
  listCases: (
    projectId: number,
    params: {
      page?: number;
      page_size?: number;
      keyword?: string;
      suite_id?: number;
      review_status?: string;
      include_archived?: boolean;
    },
  ) =>
    httpClient
      .get<Paginated<TestCaseOut>>(`/projects/${projectId}/test-cases`, { params })
      .then((r) => r.data),
  createCase: (projectId: number, body: Schemas['TestCaseCreate']) =>
    httpClient.post<TestCaseOut>(`/projects/${projectId}/test-cases`, body).then((r) => r.data),
  updateCase: (projectId: number, caseId: number, body: Schemas['TestCaseUpdate']) =>
    httpClient.patch<TestCaseOut>(`/projects/${projectId}/test-cases/${caseId}`, body).then((r) => r.data),
  listCaseRevisions: (projectId: number, caseId: number) =>
    httpClient
      .get<Schemas['TestCaseRevisionOut'][]>(`/projects/${projectId}/test-cases/${caseId}/revisions`)
      .then((r) => r.data),
  diffCaseRevisions: (projectId: number, caseId: number, fromVersion: number, toVersion: number) =>
    httpClient
      .get<Schemas['TestCaseDiffOut']>(`/projects/${projectId}/test-cases/${caseId}/diff`, {
        params: { from_version: fromVersion, to_version: toVersion },
      })
      .then((r) => r.data),
  reviewCase: (projectId: number, caseId: number, body: Schemas['TestCaseReviewRequest']) =>
    httpClient.post<TestCaseOut>(`/projects/${projectId}/test-cases/${caseId}/review`, body).then((r) => r.data),
  archiveCase: (projectId: number, caseId: number) =>
    httpClient.post<TestCaseOut>(`/projects/${projectId}/test-cases/${caseId}/archive`).then((r) => r.data),
  restoreCase: (projectId: number, caseId: number) =>
    httpClient.post<TestCaseOut>(`/projects/${projectId}/test-cases/${caseId}/restore`).then((r) => r.data),
  batchUpdateCases: (projectId: number, body: Schemas['TestCaseBatchUpdate']) =>
    httpClient.post(`/projects/${projectId}/test-cases/batch-update`, body).then((r) => r.data),
  batchDeleteCases: (projectId: number, caseIds: number[]) =>
    httpClient.post(`/projects/${projectId}/test-cases/batch-delete`, { case_ids: caseIds }).then((r) => r.data),
  importCasesExcel: (projectId: number, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return httpClient
      .post(`/projects/${projectId}/test-cases/import-excel`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data);
  },
  exportCasesExcel: (projectId: number) =>
    httpClient.get<Blob>(`/projects/${projectId}/test-cases/export-excel`, { responseType: 'blob' }).then((r) => r.data),

  draftAiCases: (projectId: number, requirement_text: string) =>
    httpClient.post(`/projects/${projectId}/ai/case-generation/draft`, { requirement_text }).then((r) => r.data),
  commitAiCases: (projectId: number, suite_id: number | null, approved_cases: unknown[]) =>
    httpClient
      .post(`/projects/${projectId}/ai/case-generation/commit`, { suite_id, approved_cases })
      .then((r) => r.data),

  listSuites: (projectId: number) =>
    httpClient.get<TestSuiteOut[]>(`/projects/${projectId}/test-suites`).then((r) => r.data),
  createSuite: (projectId: number, body: Schemas['TestSuiteCreate']) =>
    httpClient.post<TestSuiteOut>(`/projects/${projectId}/test-suites`, body).then((r) => r.data),
  executeSuite: (projectId: number, suiteId: number) =>
    httpClient.post(`/projects/${projectId}/test-suites/${suiteId}/execute`, {}).then((r) => r.data),

  listPlans: (projectId: number) =>
    httpClient.get<TestPlanOut[]>(`/projects/${projectId}/test-plans`).then((r) => r.data),
  createPlan: (projectId: number, body: Schemas['TestPlanCreate']) =>
    httpClient.post<TestPlanOut>(`/projects/${projectId}/test-plans`, body).then((r) => r.data),
  executePlan: (projectId: number, planId: number) =>
    httpClient.post(`/projects/${projectId}/test-plans/${planId}/execute`, {}).then((r) => r.data),

  listRuns: (projectId: number, params?: { page?: number; page_size?: number }) =>
    httpClient.get<Paginated<TestRunOut>>(`/projects/${projectId}/test-runs`, { params }).then((r) => r.data),
  listRunResults: (projectId: number, runId: number) =>
    httpClient.get<TestResultOut[]>(`/projects/${projectId}/test-runs/${runId}/results`).then((r) => r.data),
  importJunit: (projectId: number, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return httpClient
      .post(`/projects/${projectId}/test-runs/import-junit`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data);
  },
};
