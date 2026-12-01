/**
 * 缺陷管理领域 API：缺陷 CRUD、评论、批量删除/恢复、Excel 导出与公开分享批次。
 */
import { httpClient } from '@/shared/api/httpClient';
import type {
  DefectCommentOut,
  DefectOut,
  DefectShareBatchOut,
  Paginated,
  PublicShareBatchView,
  Schemas,
} from '@/shared/api/types';

export const defectsApi = {
  list: (projectId: number, params: { page?: number; page_size?: number; keyword?: string; status?: string; include_deleted?: boolean }) =>
    httpClient.get<Paginated<DefectOut>>(`/projects/${projectId}/defects`, { params }).then((r) => r.data),
  create: (projectId: number, body: Schemas['DefectCreate']) =>
    httpClient.post<DefectOut>(`/projects/${projectId}/defects`, body).then((r) => r.data),
  update: (projectId: number, defectId: number, body: Schemas['DefectUpdate']) =>
    httpClient.patch<DefectOut>(`/projects/${projectId}/defects/${defectId}`, body).then((r) => r.data),
  batchDelete: (projectId: number, defectIds: number[]) =>
    httpClient.post(`/projects/${projectId}/defects/batch-delete`, { defect_ids: defectIds }).then((r) => r.data),
  batchRestore: (projectId: number, defectIds: number[]) =>
    httpClient.post(`/projects/${projectId}/defects/batch-restore`, { defect_ids: defectIds }).then((r) => r.data),
  exportExcel: (projectId: number) =>
    httpClient.get<Blob>(`/projects/${projectId}/defects/export-excel`, { responseType: 'blob' }).then((r) => r.data),

  listComments: (projectId: number, defectId: number) =>
    httpClient.get<DefectCommentOut[]>(`/projects/${projectId}/defects/${defectId}/comments`).then((r) => r.data),
  addComment: (projectId: number, defectId: number, content: string) =>
    httpClient.post<DefectCommentOut>(`/projects/${projectId}/defects/${defectId}/comments`, { content }).then((r) => r.data),

  listShares: (projectId: number) =>
    httpClient.get<DefectShareBatchOut[]>(`/projects/${projectId}/defect-shares`).then((r) => r.data),
  createShare: (projectId: number, body: Schemas['DefectShareCreate']) =>
    httpClient.post<DefectShareBatchOut>(`/projects/${projectId}/defect-shares`, body).then((r) => r.data),
  revokeShare: (projectId: number, batchId: number) =>
    httpClient.post(`/projects/${projectId}/defect-shares/${batchId}/revoke`).then(() => undefined),
  getPublicShare: (token: string) =>
    httpClient.get<PublicShareBatchView>(`/public/defect-shares/${token}`).then((r) => r.data),
  submitPublicFeedback: (token: string, defectId: number, body: Schemas['PublicShareFeedbackRequest']) =>
    httpClient.post(`/public/defect-shares/${token}/defects/${defectId}/feedback`, body).then((r) => r.data),
};
