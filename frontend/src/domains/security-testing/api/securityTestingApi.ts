/**
 * 安全测试领域 API：扫描配置、受控扫描触发、漏洞发现查询与人工研判。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas, SecurityFindingOut, SecurityScanConfigOut } from '@/shared/api/types';

export const securityTestingApi = {
  listScans: (projectId: number) =>
    httpClient.get<SecurityScanConfigOut[]>(`/projects/${projectId}/security-scans`).then((r) => r.data),
  createScan: (projectId: number, body: Schemas['SecurityScanConfigCreate']) =>
    httpClient.post<SecurityScanConfigOut>(`/projects/${projectId}/security-scans`, body).then((r) => r.data),
  updateScan: (projectId: number, configId: number, body: Schemas['SecurityScanConfigUpdate']) =>
    httpClient.patch<SecurityScanConfigOut>(`/projects/${projectId}/security-scans/${configId}`, body).then((r) => r.data),
  deleteScan: (projectId: number, configId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/security-scans/${configId}`).then(() => undefined),
  executeScan: (projectId: number, configId: number) =>
    httpClient.post(`/projects/${projectId}/security-scans/${configId}/execute`).then((r) => r.data),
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
