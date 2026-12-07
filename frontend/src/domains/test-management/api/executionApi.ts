/**
 * 用例执行侧 API：执行集、用例执行绑定、无计划直接运行（预览/启动/手工登记/完成/失败重跑）、执行证据与代码优先自动化资产。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { ArtifactOut, Paginated, Schemas, TestResultOut, TestRunOut } from '@/shared/api/types';

export type ExecutionSetOut = Schemas['ExecutionSetOut'];
export type ExecutionSetDetailOut = Schemas['ExecutionSetDetailOut'];
export type ExecutionSetMemberIn = Schemas['ExecutionSetMemberIn'];
export type ExecutionLinkOut = Schemas['ExecutionLinkOut'];
export type ExecutionLinkCreate = Schemas['ExecutionLinkCreate'];
export type CaseRunSelection = Schemas['CaseRunSelection'];
export type CaseRunStart = Schemas['CaseRunStart'];
export type CaseRunPreviewOut = Schemas['CaseRunPreviewOut'];
export type CaseRunTargetOut = Schemas['CaseRunTargetOut'];
export type ManualResultUpdate = Schemas['ManualResultUpdate'];
export type AutomationTestOut = Schemas['AutomationTestOut'];
export type AutomationIngestOut = Schemas['AutomationIngestOut'];

export interface CaseHistoryResult {
  result_id: number;
  run_id: number;
  run_name: string;
  run_type: string;
  environment_id: number | null;
  environment_name?: string;
  status: string;
  is_final: boolean;
  attempt_no: number;
  automation_test_id: number | null;
  case_version: number | null;
  binding_id?: number | null;
  binding_version?: number | null;
  asset_type?: string | null;
  asset_id?: number | null;
  asset_revision?: string;
  coverage_role?: string;
  is_required?: boolean;
  provenance?: string;
  evidence_scope?: string;
  historical_unverified?: boolean;
  reconciliation_conflict?: boolean;
  is_stale?: boolean;
  stale_reason?: string;
  artifact_ids?: number[];
  executed_by: number | null;
  duration_ms: number;
  error_message: string;
  created_at: string;
}

export interface EnvironmentVerdictOut {
  environment_id: number | null;
  environment_name: string;
  environment_key: string;
  status: string;
  reason: string;
  current_version_verified: boolean;
  has_contradiction: boolean;
  needs_review: boolean;
  executed: boolean;
  latest_run_id: number | null;
  evidence_count: number;
}

export interface CaseHistoryOut {
  case_id: number;
  case_version: number;
  environment_id?: number | null;
  derived_status: string;
  verdict_reason?: string;
  has_contradiction?: boolean;
  needs_review?: boolean;
  current_version_verified?: boolean;
  coverage_policy: string;
  environment_verdicts?: EnvironmentVerdictOut[];
  results: CaseHistoryResult[];
}

export interface ExecutionCoverageOut {
  window_days: number;
  total_cases: number;
  design_linked_cases: number;
  design_linked_rate: number | null;
  approved_cases: number;
  approved_rate: number | null;
  executed_cases: number;
  execution_rate: number | null;
  verified_pass_cases: number;
  verified_pass_rate: number | null;
  status_breakdown: Record<string, number>;
}

export interface AutomationLabelLinkRow {
  link_id: number;
  case_id: number;
  case_title: string;
  asset_id: number;
  canonical_key: string;
  source_key: string;
  coverage_role: string;
  is_required: boolean;
  note: string;
}

export interface LegacyReconcileReport {
  dry_run: boolean;
  scanned_legacy_assets: number;
  proposed_merges: Array<Record<string, unknown>>;
  proposed_rekeys: Array<Record<string, unknown>>;
  unresolved: Array<Record<string, unknown>>;
  applied_merges: number;
  applied_rekeys: number;
}

export interface AutomationIngestionRow {
  id: number;
  source_key: string;
  run_identity: string;
  amendment_no: number;
  run_id: number;
  git_sha: string;
  branch: string;
  logical_count: number;
  attempt_count: number;
  created_asset_count: number;
  unresolved: Array<Record<string, unknown>>;
  reconciliation: Record<string, unknown>;
  created_at: string;
}

const base = (projectId: number) => `/projects/${projectId}`;

export const executionApi = {
  listSets: (projectId: number, includeArchived = false) =>
    httpClient.get<ExecutionSetOut[]>(`${base(projectId)}/execution-sets`, { params: { include_archived: includeArchived } }).then((r) => r.data),
  getSet: (projectId: number, setId: number) =>
    httpClient.get<ExecutionSetDetailOut>(`${base(projectId)}/execution-sets/${setId}`).then((r) => r.data),
  createSet: (projectId: number, body: Schemas['ExecutionSetCreate']) =>
    httpClient.post<ExecutionSetDetailOut>(`${base(projectId)}/execution-sets`, body).then((r) => r.data),
  updateSet: (projectId: number, setId: number, body: Schemas['ExecutionSetUpdate']) =>
    httpClient.patch<ExecutionSetDetailOut>(`${base(projectId)}/execution-sets/${setId}`, body).then((r) => r.data),
  archiveSet: (projectId: number, setId: number, archived: boolean) =>
    httpClient.post<ExecutionSetOut>(`${base(projectId)}/execution-sets/${setId}/${archived ? 'archive' : 'restore'}`).then((r) => r.data),

  listLinks: (projectId: number, caseId: number) =>
    httpClient.get<ExecutionLinkOut[]>(`${base(projectId)}/test-cases/${caseId}/execution-links`).then((r) => r.data),
  createLink: (projectId: number, caseId: number, body: ExecutionLinkCreate) =>
    httpClient.post<ExecutionLinkOut>(`${base(projectId)}/test-cases/${caseId}/execution-links`, body).then((r) => r.data),
  updateLink: (projectId: number, caseId: number, linkId: number, body: Schemas['ExecutionLinkUpdate']) =>
    httpClient.patch<ExecutionLinkOut>(`${base(projectId)}/test-cases/${caseId}/execution-links/${linkId}`, body).then((r) => r.data),
  deleteLink: (projectId: number, caseId: number, linkId: number) =>
    httpClient.delete(`${base(projectId)}/test-cases/${caseId}/execution-links/${linkId}`).then((r) => r.data),

  previewRun: (projectId: number, body: CaseRunSelection) =>
    httpClient.post<CaseRunPreviewOut>(`${base(projectId)}/case-runs/preview`, body).then((r) => r.data),
  startRun: (projectId: number, body: CaseRunStart) =>
    httpClient.post<TestRunOut>(`${base(projectId)}/case-runs`, body).then((r) => r.data),
  recordManual: (projectId: number, runId: number, resultId: number, body: ManualResultUpdate) =>
    httpClient.patch<TestResultOut>(`${base(projectId)}/case-runs/${runId}/results/${resultId}`, body).then((r) => r.data),
  amendManual: (projectId: number, runId: number, resultId: number, body: Schemas['ManualResultAmendRequest']) =>
    httpClient.post<TestResultOut>(`${base(projectId)}/case-runs/${runId}/results/${resultId}/amend`, body).then((r) => r.data),
  uploadManualAttachment: (projectId: number, runId: number, resultId: number, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return httpClient
      .post<ArtifactOut>(`${base(projectId)}/case-runs/${runId}/results/${resultId}/attachments`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data);
  },
  completeRun: (projectId: number, runId: number) =>
    httpClient.post<TestRunOut>(`${base(projectId)}/case-runs/${runId}/complete`).then((r) => r.data),
  rerunFailed: (projectId: number, runId: number, body?: Partial<Schemas['CaseRunRerunRequest']>) =>
    httpClient.post<TestRunOut>(`${base(projectId)}/test-runs/${runId}/rerun-failed`, body ?? { mode: 'current_version' }).then((r) => r.data),
  getRun: (projectId: number, runId: number) =>
    httpClient.get<TestRunOut>(`${base(projectId)}/test-runs/${runId}`).then((r) => r.data),
  listRunResults: (projectId: number, runId: number) =>
    httpClient.get<TestResultOut[]>(`${base(projectId)}/test-runs/${runId}/results`).then((r) => r.data),

  caseHistory: (projectId: number, caseId: number, environmentId?: number | null) =>
    httpClient
      .get<CaseHistoryOut>(`${base(projectId)}/test-cases/${caseId}/execution-history`, {
        params: environmentId ? { environment_id: environmentId } : undefined,
      })
      .then((r) => r.data),
  coverage: (projectId: number, days = 30, environmentId?: number | null) =>
    httpClient
      .get<ExecutionCoverageOut>(`${base(projectId)}/test-coverage/execution`, {
        params: environmentId ? { days, environment_id: environmentId } : { days },
      })
      .then((r) => r.data),
  requirementCoverage: (projectId: number, days = 30, environmentId?: number | null) =>
    httpClient
      .get<Schemas['TestCoverageSummary']>(`${base(projectId)}/test-coverage`, {
        params: environmentId ? { days, environment_id: environmentId } : { days },
      })
      .then((r) => r.data),

  listAutomationTests: (projectId: number, params: { page?: number; page_size?: number; keyword?: string; source_key?: string }) =>
    httpClient.get<Paginated<AutomationTestOut>>(`${base(projectId)}/automation-tests`, { params }).then((r) => r.data),
  ingestResults: (
    projectId: number,
    file: File,
    meta: { source_key: string; run_identity: string; git_sha?: string; branch?: string; allow_amendment?: boolean },
  ) => {
    const form = new FormData();
    form.append('file', file);
    form.append('source_key', meta.source_key);
    form.append('run_identity', meta.run_identity);
    form.append('git_sha', meta.git_sha ?? '');
    form.append('branch', meta.branch ?? '');
    if (meta.allow_amendment) form.append('allow_amendment', 'true');
    return httpClient
      .post<AutomationIngestOut>(`${base(projectId)}/automation-tests/ingest`, form, { headers: { 'Content-Type': 'multipart/form-data' } })
      .then((r) => r.data);
  },
  listIngestions: (projectId: number, limit = 20) =>
    httpClient.get<AutomationIngestionRow[]>(`${base(projectId)}/automation-tests/ingestions`, { params: { limit } }).then((r) => r.data),
  listLabelLinks: (projectId: number, coverageRole?: string) =>
    httpClient
      .get<AutomationLabelLinkRow[]>(`${base(projectId)}/automation-tests/label-links`, {
        params: coverageRole ? { coverage_role: coverageRole } : undefined,
      })
      .then((r) => r.data),
  bulkReviewLinks: (projectId: number, body: Schemas['AutomationBulkReviewRequest']) =>
    httpClient.post<{ updated: number; coverage_role: string }>(`${base(projectId)}/automation-tests/bulk-review-links`, body).then((r) => r.data),
  reconcileLegacy: (projectId: number, dryRun = true) =>
    httpClient
      .post<LegacyReconcileReport>(`${base(projectId)}/automation-tests/reconcile-legacy`, null, { params: { dry_run: dryRun } })
      .then((r) => r.data),
  aliasAutomationTest: (projectId: number, testId: number, targetId: number) =>
    httpClient.post<AutomationTestOut>(`${base(projectId)}/automation-tests/${testId}/alias`, { target_id: targetId }).then((r) => r.data),
};

export const ASSET_TYPE_OPTIONS = [
  { value: 'api_definition', label: '接口' },
  { value: 'scenario', label: '业务场景' },
  { value: 'web_case', label: 'Web UI 用例' },
  { value: 'pipeline', label: '脚本流水线' },
  { value: 'security_scan', label: '安全扫描配置' },
  { value: 'automation_test', label: '代码自动化测试' },
] as const;

export const DERIVED_STATUS_LABELS: Record<string, { label: string; color: string }> = {
  passed: { label: '已验证通过', color: 'success' },
  failed: { label: '失败', color: 'error' },
  blocked: { label: '阻塞', color: 'warning' },
  partial_evidence: { label: '仅部分覆盖证据', color: 'gold' },
  needs_verification: { label: '待补齐验证', color: 'orange' },
  needs_reverification: { label: '需重新验证', color: 'orange' },
  historical_unverified: { label: '历史未验证', color: 'default' },
  not_verified: { label: '未验证', color: 'default' },
  no_evidence: { label: '无执行证据', color: 'default' },
};
