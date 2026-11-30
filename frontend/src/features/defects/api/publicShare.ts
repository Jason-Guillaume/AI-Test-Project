// 免登录缺陷分享客户端。
// 不走平台 axios 实例，避免公开接口的 401/403 触发登录跳转。
// 凭证只放在 Authorization 头，不写入 URL、日志或本地存储。
import axios from 'axios';

const publicClient = axios.create({
  baseURL: '/api/v1',
  timeout: 30000,
  withCredentials: false,
});

export interface PublicDefectContent {
  bug_no?: string | null;
  title?: string | null;
  severity_label?: string | null;
  status?: string | null;
  project_name?: string | null;
  description?: string | null;
  steps_to_reproduce?: string | null;
  environment?: string | null;
  expected_result?: string | null;
  actual_result?: string | null;
  created_at?: string | null;
  reporter_name?: string | null;
  sources?: Array<Record<string, unknown>>;
  agent_executions?: unknown[];
  allure?: string | null;
  api_method?: string | null;
  api_url?: string | null;
  api_request_headers?: string | Record<string, unknown> | null;
  api_request_body?: string | null;
  api_response?: string | null;
  attachments?: Array<{ id: number; filename: string; size: number; content_type: string; available: boolean }>;
}

export interface PublicResolution {
  repair_description: string;
  fix_version: string | null;
  commit_sha: string | null;
  actor_display_name: string | null;
  actor_type: string;
  old_status: string;
  new_status: string;
  submitted_at: string;
  identity_note: string;
}

export interface PublicDefect {
  share_state: 'active';
  live_status: string;
  allow_resolve: boolean;
  can_submit: boolean;
  expires_at: string | null;
  content: PublicDefectContent;
  resolution: PublicResolution | null;
  identity_note: string;
}

export interface PublicBatchItem {
  share_id: string;
  bug_no: string;
  title: string | null;
  severity_label: string | null;
  status: string | null;
}

export interface PublicBatch {
  batch_state: 'active';
  expires_at: string | null;
  items: PublicBatchItem[];
}

export interface PublicResolveResult {
  live_status: string;
  idempotent: boolean;
  message: string;
  repair_description: string | null;
  submitted_at: string | null;
  actor_display_name: string | null;
}

function authHeader(token: string, signal?: AbortSignal) {
  return { headers: { Authorization: `Bearer ${token}` }, signal };
}

/**
 * 公开缺陷接口。调用方必须传入内存中的凭证，不能把凭证拼进请求路径。
 */
export const publicDefectApi = {
  /** 读取授权后的缺陷详情。支持传入 signal 在切换或卸载时取消在途请求。 */
  get: async (shareId: string, token: string, signal?: AbortSignal) => {
    const response = await publicClient.get<PublicDefect>(
      `/public/defect-shares/${encodeURIComponent(shareId)}`,
      authHeader(token, signal),
    );
    return response.data;
  },
  /** 记录一次访问。失败不影响阅读。 */
  recordView: async (shareId: string, token: string) => {
    await publicClient.post(`/public/defect-shares/${encodeURIComponent(shareId)}/views`, null, authHeader(token));
  },
  /** 提交已解决。 */
  resolve: async (shareId: string, token: string, body: { repair_description: string; fix_version?: string; commit_sha?: string; reporter_name?: string }) => {
    const response = await publicClient.post<PublicResolveResult>(
      `/public/defect-shares/${encodeURIComponent(shareId)}/resolve`,
      body,
      authHeader(token),
    );
    return response.data;
  },
  /** 读取批次摘要清单。支持传入 signal 取消在途请求。 */
  batch: async (batchId: string, token: string, signal?: AbortSignal) => {
    const response = await publicClient.get<PublicBatch>(
      `/public/defect-shares/batches/${encodeURIComponent(batchId)}`,
      authHeader(token, signal),
    );
    return response.data;
  },
  /** 读取批次内单条缺陷详情。支持传入 signal 防止快速切换时慢响应覆盖当前视图。 */
  batchItem: async (batchId: string, shareId: string, token: string, signal?: AbortSignal) => {
    const response = await publicClient.get<PublicDefect>(
      `/public/defect-shares/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(shareId)}`,
      authHeader(token, signal),
    );
    return response.data;
  },
  /** 记录批次内单条缺陷访问。仅在用户实际打开并加载成功详情时调用。 */
  recordBatchView: async (batchId: string, shareId: string, token: string) => {
    await publicClient.post(`/public/defect-shares/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(shareId)}/views`, null, authHeader(token));
  },
  /** 提交批次内单条缺陷已解决结果。 */
  resolveBatchItem: async (batchId: string, shareId: string, token: string, body: { repair_description: string; fix_version?: string; commit_sha?: string; reporter_name?: string }) => {
    const response = await publicClient.post<PublicResolveResult>(`/public/defect-shares/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(shareId)}/resolve`, body, authHeader(token));
    return response.data;
  },
  /** 按需读取或下载授权附件。仅在用户点击预览或下载时调用。 */
  attachment: async (shareId: string, token: string, attachmentId: number, download = false, batchId?: string, signal?: AbortSignal) => {
    const path = batchId
      ? `/public/defect-shares/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(shareId)}/attachments/${attachmentId}`
      : `/public/defect-shares/${encodeURIComponent(shareId)}/attachments/${attachmentId}`;
    const response = await publicClient.get<Blob>(
      path,
      { ...authHeader(token, signal), params: download ? { download: true } : undefined, responseType: 'blob' },
    );
    return response.data;
  },
};
