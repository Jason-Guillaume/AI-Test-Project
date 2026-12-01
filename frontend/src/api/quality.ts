/**
 * 质量管理闭环前端 API 客户端：缺陷生命周期/统计/附件/导入导出、统一报告/Allure/JUnit、通知管理、统一回收站。
 */
import { httpClient } from '@/api/client';
import type { Paginated } from '@/api/endpoints';

export interface DefectDetailItem {
  id: number;
  project_id: number;
  defect_key: string;
  title: string;
  module_name: string;
  category: string;
  severity: string;
  priority: string;
  status: string;
  reproduction_steps: string;
  actual_result: string;
  expected_result: string;
  fix_record: string;
  assignee_user_id?: number | null;
  reporter_user_id?: number | null;
  linked_case_id?: number | null;
  linked_plan_id?: number | null;
  linked_run_id?: number | null;
  linked_result_id?: number | null;
  allowed_next_statuses: string[];
  created_at: string;
  updated_at: string;
}

export interface DefectCommentItem {
  id: number;
  defect_id: number;
  author_name: string;
  content: string;
  is_system_event: boolean;
  event_type: string;
  field_changes?: Record<string, unknown> | null;
  created_at: string;
}

export interface DefectAttachmentItem {
  id: number;
  defect_id: number;
  file_name: string;
  content_type: string;
  size_bytes: number;
  is_screenshot: boolean;
  is_internal: boolean;
  created_at: string;
}

export interface DefectAnalytics {
  total_count: number;
  open_count: number;
  resolved_count: number;
  closed_count: number;
  by_status: Record<string, number>;
  by_severity: Record<string, number>;
  by_priority: Record<string, number>;
  by_category: Record<string, number>;
  by_assignee: Array<{ assignee_user_id: number | null; assignee_name: string; count: number }>;
  trend: Array<{ date: string; created_count: number; resolved_count: number; closed_count: number }>;
}

export interface ReportDetail {
  report: {
    id: number;
    project_id: number;
    run_id?: number | null;
    report_type: string;
    title: string;
    summary_json: Record<string, unknown>;
    created_at: string;
  };
  run_status: string;
  total_count: number;
  executed_count: number;
  passed_count: number;
  failed_count: number;
  blocked_count: number;
  skipped_count: number;
  cancelled_count: number;
  unexecuted_count: number;
  duration_ms: number;
  pass_rate: number;
  failure_reasons: Array<{ result_id: number; case_title: string; status: string; error_message: string; duration_ms: number }>;
  results: Array<{ id: number; case_title: string; status: string; duration_ms: number; error_message: string }>;
  evidences: Array<{ artifact_id: number; kind: string; name: string; content_type: string; size_bytes: number }>;
  allure_versions: AllureVersionItem[];
}

export interface AllureVersionItem {
  id: number;
  project_id: number;
  report_id?: number | null;
  run_id?: number | null;
  version_no: number;
  source_type: string;
  entry_file: string;
  summary_json: Record<string, unknown>;
  size_bytes: number;
  is_cleaned: boolean;
  cleaned_at?: string | null;
  created_at: string;
}

export interface NotificationItem {
  id: number;
  project_id?: number | null;
  event_type: string;
  title: string;
  content: string;
  resource_type: string;
  resource_id?: number | null;
  is_read: boolean;
  read_at?: string | null;
  created_at: string;
}

export interface NotificationChannelItem {
  id: number;
  project_id: number;
  name: string;
  channel_type: string;
  webhook_url_masked: string;
  has_signing_secret: boolean;
  subscribed_events: string[];
  is_enabled: boolean;
  created_at: string;
}

export interface NotificationDeliveryItem {
  id: number;
  channel_id?: number | null;
  event_type: string;
  payload_preview: string;
  status: string;
  http_status?: number | null;
  error_message: string;
  created_at: string;
}

export interface RecycleBinRecordItem {
  id: number;
  project_id: number;
  resource_type: string;
  resource_id: number;
  resource_key: string;
  resource_name: string;
  deleted_by_name: string;
  delete_source: string;
  delete_reason: string;
  status: string;
  deleted_at: string;
  retention_expires_at: string;
}

export interface RecyclePurgeApprovalItem {
  id: number;
  record_id: number;
  requested_by_name: string;
  request_reason: string;
  status: string;
  reviewed_by_name: string;
  review_comment: string;
  created_at: string;
  reviewed_at?: string | null;
}

export const qualityDefectsApi = {
  get: (pid: number, defectId: number) =>
    httpClient.get<DefectDetailItem>(`/projects/${pid}/defects/${defectId}`).then((r) => r.data),
  transition: (
    pid: number,
    defectId: number,
    body: { action: string; assignee_user_id?: number; fix_record?: string; comment?: string },
  ) => httpClient.post<DefectDetailItem>(`/projects/${pid}/defects/${defectId}/transition`, body).then((r) => r.data),
  batchUpdate: (
    pid: number,
    body: { defect_ids: number[]; priority?: string; severity?: string; status?: string; comment?: string },
  ) => httpClient.post<{ affected: number }>(`/projects/${pid}/defects/batch-update`, body).then((r) => r.data),
  batchDelete: (pid: number, defectIds: number[], reason = '') =>
    httpClient.post<{ affected: number }>(`/projects/${pid}/defects/batch-delete`, { defect_ids: defectIds, reason }).then((r) => r.data),
  listComments: (pid: number, defectId: number) =>
    httpClient.get<DefectCommentItem[]>(`/projects/${pid}/defects/${defectId}/comments`).then((r) => r.data),
  addComment: (pid: number, defectId: number, content: string) =>
    httpClient.post<DefectCommentItem>(`/projects/${pid}/defects/${defectId}/comments`, { content }).then((r) => r.data),
  listAttachments: (pid: number, defectId: number) =>
    httpClient.get<DefectAttachmentItem[]>(`/projects/${pid}/defects/${defectId}/attachments`).then((r) => r.data),
  uploadAttachment: (pid: number, defectId: number, file: File, isInternal = true) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('is_internal', String(isInternal));
    return httpClient.post<DefectAttachmentItem>(`/projects/${pid}/defects/${defectId}/attachments`, fd).then((r) => r.data);
  },
  importFile: (pid: number, file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return httpClient.post(`/projects/${pid}/defects/import`, fd).then((r) => r.data);
  },
  analytics: (pid: number, days = 14) =>
    httpClient.get<DefectAnalytics>(`/projects/${pid}/defects/analytics`, { params: { days } }).then((r) => r.data),
  listShareAccessLogs: (pid: number, batchId: number) =>
    httpClient.get(`/projects/${pid}/defect-shares/${batchId}/access-logs`).then((r) => r.data),
};

export const qualityReportsApi = {
  getDetail: (pid: number, reportId: number) =>
    httpClient.get<ReportDetail>(`/projects/${pid}/reports/${reportId}`).then((r) => r.data),
  deleteReport: (pid: number, reportId: number, reason = '') =>
    httpClient.delete(`/projects/${pid}/reports/${reportId}`, { params: { reason } }).then(() => undefined),
  importJunit: (pid: number, file: File, runName: string, idempotencyKey?: string) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('run_name', runName);
    if (idempotencyKey) fd.append('idempotency_key', idempotencyKey);
    return httpClient.post(`/projects/${pid}/reports/import-junit`, fd).then((r) => r.data);
  },
  listAllureVersions: (pid: number, reportId?: number) =>
    httpClient.get<AllureVersionItem[]>(`/projects/${pid}/allure-reports`, { params: reportId ? { report_id: reportId } : {} }).then((r) => r.data),
  uploadAllure: (pid: number, file: File, sourceType: 'allure_results' | 'allure_static_bundle', reportId?: number) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('source_type', sourceType);
    if (reportId) fd.append('report_id', String(reportId));
    return httpClient.post<AllureVersionItem>(`/projects/${pid}/allure-reports/upload`, fd).then((r) => r.data);
  },
  cleanupAllure: (pid: number, keepLatest = 5, olderThanDays = 0) =>
    httpClient.post(`/projects/${pid}/allure-reports/cleanup`, { keep_latest_versions: keepLatest, older_than_days: olderThanDays }).then((r) => r.data),
};

export const notificationsApi = {
  list: (params: { page?: number; page_size?: number; project_id?: number; is_read?: boolean }) =>
    httpClient.get<Paginated<NotificationItem>>('/notifications', { params }).then((r) => r.data),
  summary: (projectId?: number) =>
    httpClient.get<{ total_count: number; unread_count: number }>('/notifications/summary', { params: projectId ? { project_id: projectId } : {} }).then((r) => r.data),
  markRead: (notificationId: number) =>
    httpClient.post<NotificationItem>(`/notifications/${notificationId}/read`).then((r) => r.data),
  batchRead: (body: { notification_ids?: number[]; project_id?: number }) =>
    httpClient.post<{ updated: number }>('/notifications/batch-read', body).then((r) => r.data),
  listChannels: (pid: number) =>
    httpClient.get<NotificationChannelItem[]>(`/projects/${pid}/notification-channels`).then((r) => r.data),
  createChannel: (
    pid: number,
    body: { name: string; webhook_url: string; signing_secret?: string; subscribed_events: string[] },
  ) => httpClient.post<NotificationChannelItem>(`/projects/${pid}/notification-channels`, body).then((r) => r.data),
  deleteChannel: (pid: number, channelId: number) =>
    httpClient.delete(`/projects/${pid}/notification-channels/${channelId}`).then(() => undefined),
  testChannel: (pid: number, channelId: number) =>
    httpClient.post<NotificationDeliveryItem>(`/projects/${pid}/notification-channels/${channelId}/test`).then((r) => r.data),
  listDeliveries: (pid: number) =>
    httpClient.get<NotificationDeliveryItem[]>(`/projects/${pid}/notification-deliveries`).then((r) => r.data),
};

export const recycleBinApi = {
  list: (pid: number, params: { page?: number; page_size?: number; resource_type?: string; status?: string; keyword?: string }) =>
    httpClient.get<Paginated<RecycleBinRecordItem>>(`/projects/${pid}/recycle-bin`, { params }).then((r) => r.data),
  listTypes: (pid: number) =>
    httpClient.get<string[]>(`/projects/${pid}/recycle-bin/resource-types`).then((r) => r.data),
  batchRestore: (pid: number, recordIds: number[], conflictStrategy: 'reject' | 'rename' = 'reject') =>
    httpClient.post(`/projects/${pid}/recycle-bin/batch-restore`, { record_ids: recordIds, conflict_strategy: conflictStrategy }).then((r) => r.data),
  requestPurge: (pid: number, recordId: number, reason: string) =>
    httpClient.post<RecyclePurgeApprovalItem>(`/projects/${pid}/recycle-bin/${recordId}/purge-request`, { reason }).then((r) => r.data),
  listPurgeApprovals: (pid: number) =>
    httpClient.get<RecyclePurgeApprovalItem[]>(`/projects/${pid}/recycle-bin/purge-approvals`).then((r) => r.data),
  reviewPurgeApproval: (pid: number, approvalId: number, approve: boolean, comment = '') =>
    httpClient.post<RecyclePurgeApprovalItem>(`/projects/${pid}/recycle-bin/purge-approvals/${approvalId}/review`, { approve, comment }).then((r) => r.data),
  cleanup: (pid: number, retentionDays: number, dryRun = false) =>
    httpClient.post(`/projects/${pid}/recycle-bin/cleanup`, { retention_days: retentionDays, dry_run: dryRun }).then((r) => r.data),
};
