/**
 * 测试管理领域 API：用例 CRUD/审核/批量操作/导入导出/AI草稿、测试目录与运行结果（测试计划已下线，运行见 executionApi）。
 */
import { httpClient } from '@/shared/api/httpClient';
import type {
  Paginated,
  Schemas,
  TestCaseOut,
  TestResultOut,
  TestRunOut,
  TestSuiteOut,
} from '@/shared/api/types';

interface ImportFormOpts {
  file_format?: string;
  field_mapping?: Record<string, string>;
  duplicate_strategy?: 'skip' | 'overwrite' | 'create_new';
  partial_success?: boolean;
  default_suite_id?: number | null;
  sheet_name?: string;
  sheet_names?: string[];
  header_row?: number | null;
  sheet_header_rows?: Record<string, number>;
  sheet_field_mappings?: Record<string, Record<string, string>>;
  use_sheet_as_suite?: boolean;
  default_case_type?: string;
  auto_bind_api?: boolean;
  preview_digest?: string;
}

function buildImportFormData(file: File, opts?: ImportFormOpts): FormData {
  const form = new FormData();
  form.append('file', file);
  if (!opts) return form;
  if (opts.file_format) form.append('file_format', opts.file_format);
  if (opts.field_mapping && Object.keys(opts.field_mapping).length > 0) {
    form.append('field_mapping', JSON.stringify(opts.field_mapping));
  }
  if (opts.duplicate_strategy) form.append('duplicate_strategy', opts.duplicate_strategy);
  if (opts.partial_success !== undefined) form.append('partial_success', String(opts.partial_success));
  if (opts.default_suite_id != null) form.append('default_suite_id', String(opts.default_suite_id));
  if (opts.sheet_names && opts.sheet_names.length > 0) {
    form.append('sheet_names', JSON.stringify(opts.sheet_names));
  } else if (opts.sheet_name) {
    form.append('sheet_name', opts.sheet_name);
  }
  if (opts.header_row != null) form.append('header_row', String(opts.header_row));
  if (opts.sheet_header_rows && Object.keys(opts.sheet_header_rows).length > 0) {
    form.append('sheet_header_rows', JSON.stringify(opts.sheet_header_rows));
  }
  if (opts.sheet_field_mappings && Object.keys(opts.sheet_field_mappings).length > 0) {
    form.append('sheet_field_mappings', JSON.stringify(opts.sheet_field_mappings));
  }
  if (opts.use_sheet_as_suite !== undefined) form.append('use_sheet_as_suite', String(opts.use_sheet_as_suite));
  if (opts.default_case_type) form.append('default_case_type', opts.default_case_type);
  if (opts.auto_bind_api !== undefined) form.append('auto_bind_api', String(opts.auto_bind_api));
  if (opts.preview_digest) form.append('preview_digest', opts.preview_digest);
  return form;
}

export const testManagementApi = {
  listCases: (
    projectId: number,
    params: {
      page?: number;
      page_size?: number;
      keyword?: string;
      suite_id?: number;
      requirement_id?: number;
      api_definition_id?: number;
      include_descendants?: boolean;
      case_type?: string;
      priority?: string;
      review_status?: string;
      include_archived?: boolean;
      archived_only?: boolean;
      sort_by?: string;
      sort_order?: 'asc' | 'desc';
    },
  ) =>
    httpClient
      .get<Paginated<TestCaseOut>>(`/projects/${projectId}/test-cases`, { params })
      .then((r) => r.data),
  getCase: (projectId: number, caseId: number) =>
    httpClient.get<TestCaseOut>(`/projects/${projectId}/test-cases/${caseId}`).then((r) => r.data),
  cloneCase: (projectId: number, caseId: number, body?: Schemas['TestCaseCloneRequest']) =>
    httpClient.post<TestCaseOut>(`/projects/${projectId}/test-cases/${caseId}/clone`, body ?? {}).then((r) => r.data),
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
  autoBindApis: (projectId: number, body: Partial<Schemas['AutoBindApisRequest']>) =>
    httpClient.post<Schemas['AutoBindApisOut']>(`/projects/${projectId}/test-cases/auto-bind-apis`, body).then((r) => r.data),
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
  countExportCases: (
    projectId: number,
    params: {
      scope?: 'selected' | 'filtered' | 'all';
      case_ids?: string;
      suite_id?: number;
      include_descendants?: boolean;
      keyword?: string;
      case_type?: string;
      priority?: string;
      review_status?: string;
      include_archived?: boolean;
    },
  ) =>
    httpClient
      .get<Schemas['ExportCountOut']>(`/projects/${projectId}/test-cases/export/count`, { params })
      .then((r) => r.data),
  exportCases: (
    projectId: number,
    params: {
      format: 'xlsx' | 'csv' | 'xmind';
      scope?: 'selected' | 'filtered' | 'all';
      case_ids?: string;
      suite_id?: number;
      include_descendants?: boolean;
      keyword?: string;
      case_type?: string;
      priority?: string;
      review_status?: string;
      include_archived?: boolean;
    },
  ) =>
    httpClient
      .get<Blob>(`/projects/${projectId}/test-cases/export`, { params, responseType: 'blob' })
      .then((r) => r.data),
  downloadImportTemplate: (projectId: number, format: 'xlsx' | 'csv') =>
    httpClient
      .get<Blob>(`/projects/${projectId}/test-cases/import/template`, {
        params: { format },
        responseType: 'blob',
      })
      .then((r) => r.data),
  previewImportCases: (
    projectId: number,
    file: File,
    opts?: {
      file_format?: string;
      field_mapping?: Record<string, string>;
      sheet_name?: string;
      sheet_names?: string[];
      header_row?: number | null;
      sheet_header_rows?: Record<string, number>;
      sheet_field_mappings?: Record<string, Record<string, string>>;
      use_sheet_as_suite?: boolean;
      default_case_type?: string;
      auto_bind_api?: boolean;
      duplicate_strategy?: 'skip' | 'overwrite' | 'create_new';
    },
  ) => {
    const form = buildImportFormData(file, opts);
    return httpClient
      .post<Schemas['ImportPreviewOut']>(`/projects/${projectId}/test-cases/import/preview`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data);
  },
  confirmImportCases: (
    projectId: number,
    file: File,
    opts: {
      file_format?: string;
      field_mapping?: Record<string, string>;
      duplicate_strategy: 'skip' | 'overwrite' | 'create_new';
      partial_success: boolean;
      default_suite_id?: number | null;
      sheet_name?: string;
      sheet_names?: string[];
      header_row?: number | null;
      sheet_header_rows?: Record<string, number>;
      sheet_field_mappings?: Record<string, Record<string, string>>;
      use_sheet_as_suite?: boolean;
      default_case_type?: string;
      auto_bind_api?: boolean;
      preview_digest?: string;
    },
  ) => {
    const form = buildImportFormData(file, opts);
    return httpClient
      .post<Schemas['ImportConfirmOut']>(`/projects/${projectId}/test-cases/import/confirm`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data);
  },

  draftAiCases: (projectId: number, requirement_text: string) =>
    httpClient.post(`/projects/${projectId}/ai/case-generation/draft`, { requirement_text }).then((r) => r.data),
  commitAiCases: (projectId: number, suite_id: number | null, approved_cases: unknown[]) =>
    httpClient
      .post(`/projects/${projectId}/ai/case-generation/commit`, { suite_id, approved_cases })
      .then((r) => r.data),

  listSuites: (projectId: number) =>
    httpClient.get<TestSuiteOut[]>(`/projects/${projectId}/test-suites`).then((r) => r.data),
  listSuitesTree: (projectId: number) =>
    httpClient.get<Schemas['TestSuiteTreeNode'][]>(`/projects/${projectId}/test-suites/tree`).then((r) => r.data),
  createSuite: (projectId: number, body: Schemas['TestSuiteCreate']) =>
    httpClient.post<TestSuiteOut>(`/projects/${projectId}/test-suites`, body).then((r) => r.data),
  updateSuite: (projectId: number, suiteId: number, body: Schemas['TestSuiteUpdate']) =>
    httpClient.patch<TestSuiteOut>(`/projects/${projectId}/test-suites/${suiteId}`, body).then((r) => r.data),
  deleteSuite: (projectId: number, suiteId: number) =>
    httpClient.delete(`/projects/${projectId}/test-suites/${suiteId}`).then((r) => r.data),
  executeSuite: (projectId: number, suiteId: number, environment_id?: number | null) =>
    httpClient
      .post(`/projects/${projectId}/test-suites/${suiteId}/execute`, environment_id ? { environment_id } : {})
      .then((r) => r.data),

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
