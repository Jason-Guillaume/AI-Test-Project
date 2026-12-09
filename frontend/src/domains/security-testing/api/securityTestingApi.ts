/**
 * 安全测试领域 API：扫描引擎状态、扫描配置 CRUD/克隆、主动扫描审批、执行/取消与漏洞发现研判。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas, SecurityFindingOut, SecurityScanConfigOut, TestRunOut } from '@/shared/api/types';

export type SecurityEnginesStatusOut = Schemas['SecurityEnginesStatusOut'];
export type SecurityFindingRetestOut = Schemas['SecurityFindingRetestOut'];

export const securityTestingApi = {
  getEnginesStatus: (projectId: number) =>
    httpClient.get<SecurityEnginesStatusOut>(`/projects/${projectId}/security-testing/engines`).then((r) => r.data),
  listScans: (projectId: number) =>
    httpClient.get<SecurityScanConfigOut[]>(`/projects/${projectId}/security-scans`).then((r) => r.data),
  createScan: (projectId: number, body: Schemas['SecurityScanConfigCreate']) =>
    httpClient.post<SecurityScanConfigOut>(`/projects/${projectId}/security-scans`, body).then((r) => r.data),
  updateScan: (projectId: number, configId: number, body: Schemas['SecurityScanConfigUpdate']) =>
    httpClient.patch<SecurityScanConfigOut>(`/projects/${projectId}/security-scans/${configId}`, body).then((r) => r.data),
  cloneScan: (projectId: number, configId: number, body?: Schemas['SecurityScanConfigCloneRequest'] | null) =>
    httpClient.post<SecurityScanConfigOut>(`/projects/${projectId}/security-scans/${configId}/clone`, body ?? null).then((r) => r.data),
  approveActiveScan: (projectId: number, configId: number, body: Schemas['ActiveScanApprovalRequest']) =>
    httpClient
      .post<SecurityScanConfigOut>(`/projects/${projectId}/security-scans/${configId}/approve-active`, body)
      .then((r) => r.data),
  deleteScan: (projectId: number, configId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/security-scans/${configId}`).then(() => undefined),
  executeScan: (projectId: number, configId: number) =>
    httpClient.post<TestRunOut>(`/projects/${projectId}/security-scans/${configId}/execute`).then((r) => r.data),
  cancelRun: (projectId: number, runId: number) =>
    httpClient.post<Record<string, unknown>>(`/projects/${projectId}/security-scans/runs/${runId}/cancel`).then((r) => r.data),
  retestRun: (projectId: number, runId: number) =>
    httpClient.post<TestRunOut>(`/projects/${projectId}/security-scans/runs/${runId}/retest`).then((r) => r.data),
  retestFinding: (projectId: number, findingId: number) =>
    httpClient.post<SecurityFindingRetestOut>(`/projects/${projectId}/security-findings/${findingId}/retest`).then((r) => r.data),
  listFindings: (projectId: number) =>
    httpClient.get<SecurityFindingOut[]>(`/projects/${projectId}/security-findings`).then((r) => r.data),
  getDefectDraft: (projectId: number, findingId: number) =>
    httpClient
      .get<Schemas['SecurityDefectDraftOut']>(`/projects/${projectId}/security-findings/${findingId}/defect-draft`)
      .then((r) => r.data),
  reviewFinding: (projectId: number, findingId: number, review_status: string) =>
    httpClient
      .post<SecurityFindingOut>(`/projects/${projectId}/security-findings/${findingId}/review`, { review_status })
      .then((r) => r.data),
};
