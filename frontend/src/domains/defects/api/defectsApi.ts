/**
 * 缺陷管理领域 API：缺陷 CRUD、评论、批量更新/删除/恢复、范围导出、公开分享与外部反馈审核回写。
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
  list: (
    projectId: number,
    params: {
      page?: number;
      page_size?: number;
      keyword?: string;
      status?: string;
      severity?: string;
      priority?: string;
      category?: string;
      sort_by?: string;
      sort_order?: 'asc' | 'desc';
    },
  ) => httpClient.get<Paginated<DefectOut>>(`/projects/${projectId}/defects`, { params }).then((r) => r.data),
  listAllMatchingIds: async (
    projectId: number,
    filters: { keyword?: string; status?: string; severity?: string; priority?: string; category?: string },
    maxItems = 200,
  ): Promise<{ ids: number[]; total: number; truncated: boolean }> => {
    const ids: number[] = [];
    let page = 1;
    let total = 0;
    while (ids.length < maxItems) {
      const res = await httpClient
        .get<Paginated<DefectOut>>(`/projects/${projectId}/defects`, {
          params: { ...filters, page, page_size: 100, sort_by: 'id', sort_order: 'desc' },
        })
        .then((r) => r.data);
      total = res.total;
      if (res.items.length === 0) break;
      for (const item of res.items) {
        if (ids.length >= maxItems) break;
        ids.push(item.id);
      }
      if (ids.length >= total || res.items.length < 100) break;
      page += 1;
    }
    return { ids, total, truncated: total > ids.length };
  },
  create: (projectId: number, body: Schemas['DefectCreate']) =>
    httpClient.post<DefectOut>(`/projects/${projectId}/defects`, body).then((r) => r.data),
  update: (projectId: number, defectId: number, body: Schemas['DefectUpdate']) =>
    httpClient.patch<DefectOut>(`/projects/${projectId}/defects/${defectId}`, body).then((r) => r.data),
  batchUpdate: (projectId: number, body: Schemas['DefectBatchUpdateRequest']) =>
    httpClient.post(`/projects/${projectId}/defects/batch-update`, body).then((r) => r.data),
  batchDelete: (projectId: number, defectIds: number[]) =>
    httpClient.post(`/projects/${projectId}/defects/batch-delete`, { defect_ids: defectIds }).then((r) => r.data),
  batchRestore: (projectId: number, defectIds: number[]) =>
    httpClient.post(`/projects/${projectId}/defects/batch-restore`, { defect_ids: defectIds }).then((r) => r.data),
  exportExcel: (
    projectId: number,
    params?: { defect_ids?: string; status?: string; severity?: string; priority?: string; keyword?: string },
  ) =>
    httpClient
      .get<Blob>(`/projects/${projectId}/defects/export-excel`, { params, responseType: 'blob' })
      .then((r) => r.data),

  listComments: (projectId: number, defectId: number) =>
    httpClient.get<DefectCommentOut[]>(`/projects/${projectId}/defects/${defectId}/comments`).then((r) => r.data),
  addComment: (projectId: number, defectId: number, content: string) =>
    httpClient.post<DefectCommentOut>(`/projects/${projectId}/defects/${defectId}/comments`, { content }).then((r) => r.data),
  uploadAttachment: (projectId: number, defectId: number, file: File, isInternal = true) => {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('is_internal', String(isInternal));
    return httpClient
      .post<Schemas['DefectAttachmentOut']>(`/projects/${projectId}/defects/${defectId}/attachments`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data);
  },
  listAttachments: (projectId: number, defectId: number) =>
    httpClient
      .get<Schemas['DefectAttachmentOut'][]>(`/projects/${projectId}/defects/${defectId}/attachments`)
      .then((r) => r.data),
  updateAttachmentVisibility: (projectId: number, defectId: number, attachmentId: number, isInternal: boolean) =>
    httpClient
      .patch<Schemas['DefectAttachmentOut']>(
        `/projects/${projectId}/defects/${defectId}/attachments/${attachmentId}`,
        { is_internal: isInternal },
      )
      .then((r) => r.data),
  downloadAttachment: (projectId: number, defectId: number, attachmentId: number) =>
    httpClient
      .get<Blob>(`/projects/${projectId}/defects/${defectId}/attachments/${attachmentId}/download`, {
        responseType: 'blob',
      })
      .then((r) => r.data),
  getPublicAttachmentUrl: (token: string, defectId: number, attachmentId: number, inline = false) => {
    const base = (httpClient.defaults.baseURL ?? '/api/v1').replace(/\/$/, '');
    const suffix = inline ? '?inline=true' : '';
    return `${base}/public/defect-shares/${encodeURIComponent(token)}/defects/${defectId}/attachments/${attachmentId}/download${suffix}`;
  },
  searchTestCases: (projectId: number, keyword?: string) =>
    httpClient
      .get<Paginated<Schemas['TestCaseOut']>>(`/projects/${projectId}/test-cases`, {
        params: { page: 1, page_size: 20, keyword: keyword || undefined },
      })
      .then((r) => r.data.items),

  listShares: (projectId: number) =>
    httpClient.get<DefectShareBatchOut[]>(`/projects/${projectId}/defect-shares`).then((r) => r.data),
  getShareAttachmentSummary: (projectId: number, defectIds: number[]) =>
    httpClient
      .get<Schemas['DefectShareAttachmentSummaryOut']>(`/projects/${projectId}/defect-shares/attachment-summary`, {
        params: { defect_ids: defectIds.join(',') },
      })
      .then((r) => r.data),
  listShareItems: (projectId: number, batchId: number) =>
    httpClient
      .get<Schemas['DefectShareItemOut'][]>(`/projects/${projectId}/defect-shares/${batchId}/items`)
      .then((r) => r.data),
  reviewShareItem: (projectId: number, itemId: number, body: Schemas['ShareReviewDecision']) =>
    httpClient
      .post<Schemas['DefectShareItemOut']>(`/projects/${projectId}/defect-share-items/${itemId}/review`, body)
      .then((r) => r.data),
  createShare: (projectId: number, body: Schemas['DefectShareCreate']) =>
    httpClient.post<DefectShareBatchOut>(`/projects/${projectId}/defect-shares`, body).then((r) => r.data),
  revokeShare: (projectId: number, batchId: number) =>
    httpClient.post(`/projects/${projectId}/defect-shares/${batchId}/revoke`).then(() => undefined),
  getPublicShare: (token: string) =>
    httpClient.get<PublicShareBatchView>(`/public/defect-shares/${token}`).then((r) => r.data),
  submitPublicFeedback: (token: string, defectId: number, body: Schemas['PublicShareFeedbackRequest']) =>
    httpClient.post(`/public/defect-shares/${token}/defects/${defectId}/feedback`, body).then((r) => r.data),
};
