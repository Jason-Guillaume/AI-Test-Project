/**
 * SuperAgent 资源范围预览（Context Scope Preview）、Manifest 分页明细与任务分片管理 API。
 */
import { httpClient } from '@/shared/api/httpClient';

export interface ContextScopeCounts {
  matched: number;
  resolved: number;
  inlined: number;
  deferred: number;
  omitted: number;
  rejected: number;
  stale: number;
  excluded: number;
  excluded_folders?: number;
}

export interface ContextScopePreviewResponse {
  project_id: number;
  selection_digest: string;
  fingerprint: string;
  hard_limit: number;
  counts: ContextScopeCounts;
  by_resource_type: Record<string, number>;
  exclusions: Record<string, unknown>;
  scope_summary: string;
  rejected_ids: Array<Record<string, unknown>>;
  rejected_reasons: string[];
  stale_warning: boolean;
  stale_details: Array<Record<string, unknown>>;
  stale_reasons: string[];
  requires_partitioning: boolean;
  estimated_partitions: number;
  estimated_total_tokens: number;
  narrowing_message: string;
  compact_index_summary: string;
  manifest_entries_count: number;
}

export interface ContextScopeDetailsResponse {
  project_id: number;
  page: number;
  page_size: number;
  total: number;
  items: Array<Record<string, unknown>>;
  rejected: Array<Record<string, unknown>>;
  stale: Array<Record<string, unknown>>;
  is_fresh: boolean;
}

export interface TaskPartitionSummary {
  partition_id: string;
  index: number;
  resource_type: string;
  folder_id: number | null;
  worker_node_key: string;
  item_count: number;
  estimated_tokens: number;
  status: string;
  artifact_id: number | null;
  attempt_no: number;
  error_reason: string;
}

export interface TaskPartitionAssetRow {
  asset_key: string;
  resource_type: string;
  id: number;
  source_version: string | null;
  partition_id: string;
  worker_node_key: string;
  status: string;
  artifact_id: number | null;
  error_reason: string;
  updated_at: string | null;
}

export interface PartitionMergeResult {
  selection_digest: string;
  merge_digest: string;
  total_assets: number;
  status_counts: Record<string, number>;
  analyzed_count: number;
  failed_count: number;
  skipped_count: number;
  stale_count: number;
  pending_count: number;
  running_count: number;
  coverage_ratio: number;
  is_complete: boolean;
  incomplete_coverage: boolean;
  uncovered_total: number;
  uncovered_assets: Array<Record<string, unknown>>;
  artifact_ids: number[];
  summary: string;
}

export interface TaskPartitionsResponse {
  task_id: number;
  partitioned: boolean;
  selection_digest?: string;
  manifest_fingerprint?: string;
  total_assets: number;
  total_partitions: number;
  partitions: TaskPartitionSummary[];
  assets: TaskPartitionAssetRow[];
  assets_total: number;
  page: number;
  page_size: number;
  merge_result: PartitionMergeResult | null;
}

export interface PartitionRetryResponse {
  task_id: number;
  retried_partition_ids: string[];
  preserved_partition_ids: string[];
  phase: string;
  status: string;
}

export const contextManifestApi = {
  previewScope: (
    projectId: number,
    body: {
      page_context: Record<string, unknown>;
      max_scope?: number;
      hard_limit?: number;
      partition_token_budget?: number;
    },
  ) =>
    httpClient
      .post<ContextScopePreviewResponse>(`/projects/${projectId}/superagent/context/preview`, body)
      .then((r) => r.data),

  readDetailsPaged: (
    projectId: number,
    body: {
      page_context?: Record<string, unknown> | null;
      entries?: Array<Record<string, unknown>>;
      resource_type?: string | null;
      page?: number;
      page_size?: number;
      hard_limit?: number;
    },
  ) =>
    httpClient
      .post<ContextScopeDetailsResponse>(`/projects/${projectId}/superagent/context/details`, body)
      .then((r) => r.data),

  getTaskPartitions: (
    projectId: number,
    taskId: number,
    params?: { status?: string; page?: number; page_size?: number },
  ) =>
    httpClient
      .get<TaskPartitionsResponse>(`/projects/${projectId}/superagent/tasks/${taskId}/partitions`, { params })
      .then((r) => r.data),

  retryFailedPartitions: (projectId: number, taskId: number, partitionIds?: string[]) =>
    httpClient
      .post<PartitionRetryResponse>(
        `/projects/${projectId}/superagent/tasks/${taskId}/partitions/retry-failed`,
        partitionIds && partitionIds.length > 0 ? { partition_ids: partitionIds } : {},
      )
      .then((r) => r.data),
};
