/**
 * 本地流水线领域 API：本地项目工作区、远端 Git 仓库、原生流水线、定时调度、Allure 报告与飞书卡片投递。
 * 严格遵循 V2 架构规范：不暴露任何外部 CI、Jenkins、Dagu、云效连接接口。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { ArtifactOut, GitRepoOut, PipelineOut, Schemas } from '@/shared/api/types';

export interface PipelineLatestRunSummary {
  id: number;
  status: string;
  branch: string;
  trigger_source: string;
  created_at: string;
  finished_at: string | null;
  report_id: number | null;
}

export interface PipelineInventoryItem extends PipelineOut {
  archived_at?: string | null;
  latest_run?: PipelineLatestRunSummary | null;
}

export interface PipelineInventorySummary {
  total: number;
  scheduled_enabled: number;
  archived: number;
  running: number;
  recent_failures: number;
}

export interface PipelineInventoryResponse {
  items: PipelineInventoryItem[];
  total: number;
  page: number;
  page_size: number;
  summary: PipelineInventorySummary;
}

export interface PipelineArchiveResponse {
  pipeline: PipelineOut;
  active_run_ids: number[];
  cancelled_run_ids: number[];
}

export const pipelinesApi = {
  // 授权本地项目工作区（LocalProject）
  listLocalProjects: (projectId: number) =>
    httpClient.get<Schemas['LocalProjectOut'][]>(`/projects/${projectId}/local-projects`).then((r) => r.data),
  createLocalProject: (projectId: number, body: Schemas['LocalProjectCreate']) =>
    httpClient.post<Schemas['LocalProjectOut']>(`/projects/${projectId}/local-projects`, body).then((r) => r.data),

  // 远端 Git / Codeup 仓库（GitRepository）
  listWorkspaces: (projectId: number) =>
    httpClient.get<GitRepoOut[]>(`/projects/${projectId}/git-repositories`).then((r) => r.data),
  createWorkspace: (projectId: number, body: Schemas['GitRepoCreate']) =>
    httpClient.post<GitRepoOut>(`/projects/${projectId}/git-repositories`, body).then((r) => r.data),
  syncWorkspaceBranches: (projectId: number, repoId: number) =>
    httpClient.post(`/projects/${projectId}/git-repositories/${repoId}/sync-branches`).then((r) => r.data),

  // 项目环境与通知渠道（复用既有项目设置与通知接口）
  listEnvironments: (projectId: number) =>
    httpClient.get<Schemas['EnvironmentOut'][]>(`/projects/${projectId}/environments`).then((r) => r.data),
  listNotificationChannels: (projectId: number) =>
    httpClient.get<Schemas['NotificationChannelOut'][]>(`/projects/${projectId}/notification-channels`).then((r) => r.data),
  createNotificationChannel: (projectId: number, body: Schemas['NotificationChannelCreate']) =>
    httpClient
      .post<Schemas['NotificationChannelOut']>(`/projects/${projectId}/notification-channels`, body)
      .then((r) => r.data),
  testNotificationChannel: (projectId: number, channelId: number) =>
    httpClient
      .post<Schemas['NotificationDeliveryOut']>(`/projects/${projectId}/notification-channels/${channelId}/test`)
      .then((r) => r.data),

  // 流水线清单、定义、发布与生命周期
  listInventory: (
    projectId: number,
    params: {
      keyword?: string;
      status?: string;
      scheduled?: boolean;
      include_archived?: boolean;
      page?: number;
      page_size?: number;
    },
  ) =>
    httpClient
      .get<PipelineInventoryResponse>(`/projects/${projectId}/pipelines/inventory`, { params })
      .then((r) => r.data),
  archivePipeline: (projectId: number, pipelineId: number, cancelActive = false) =>
    httpClient
      .post<PipelineArchiveResponse>(`/projects/${projectId}/pipelines/${pipelineId}/archive`, null, {
        params: { cancel_active: cancelActive },
      })
      .then((r) => r.data),
  restorePipeline: (projectId: number, pipelineId: number) =>
    httpClient.post<PipelineOut>(`/projects/${projectId}/pipelines/${pipelineId}/restore`).then((r) => r.data),
  duplicatePipeline: (projectId: number, pipelineId: number) =>
    httpClient.post<PipelineOut>(`/projects/${projectId}/pipelines/${pipelineId}/duplicate`).then((r) => r.data),
  getPipeline: (projectId: number, id: number) =>
    httpClient.get<PipelineOut>(`/projects/${projectId}/pipelines/${id}`).then(r => r.data),
  listPipelines: (projectId: number) =>
    httpClient.get<PipelineOut[]>(`/projects/${projectId}/pipelines`).then((r) => r.data),
  createPipeline: (projectId: number, body: Schemas['PipelineCreate']) =>
    httpClient.post<PipelineOut>(`/projects/${projectId}/pipelines`, body).then((r) => r.data),
  savePipeline: (projectId: number, pipelineId: number, body: Partial<Schemas['PipelineUpdate']>) =>
    httpClient.patch<PipelineOut>(`/projects/${projectId}/pipelines/${pipelineId}`, body).then((r) => r.data),
  publishPipeline: (projectId: number, pipelineId: number) =>
    httpClient.post<PipelineOut>(`/projects/${projectId}/pipelines/${pipelineId}/publish`, {}).then((r) => r.data),
  validate: (projectId: number, body: {
    definition_format: string; definition_yaml: string; definition_json: Record<string, unknown>;
  }) => httpClient.post<Schemas['PipelineValidateResponse']>(`/projects/${projectId}/pipelines/validate`, body).then((r) => r.data),

  // Runner 预检与 Cron 预览
  getRunnerPreflight: (projectId: number) =>
    httpClient.get<Schemas['RunnerPreflightOut']>(`/projects/${projectId}/pipelines/runner-preflight`).then((r) => r.data),
  previewCron: (projectId: number, body: Schemas['CronPreviewRequest']) =>
    httpClient.post<Schemas['CronPreviewResponse']>(`/projects/${projectId}/pipelines/cron-preview`, body).then((r) => r.data),
  listScheduleEvents: (projectId: number, pipelineId: number, page: number, pageSize: number) =>
    httpClient
      .get<Schemas['PaginatedResponse_PipelineScheduleEventOut_']>(
        `/projects/${projectId}/pipelines/${pipelineId}/schedule-events/paged`,
        { params: { page, page_size: pageSize } },
      )
      .then((r) => r.data),

  // 触发、运行历史、日志与重跑
  triggerPipeline: (projectId: number, pipelineId: number, body: Partial<Schemas['PipelineTriggerRequest']>) =>
    httpClient.post<Schemas['PipelineRunOut']>(`/projects/${projectId}/pipelines/${pipelineId}/trigger`, body).then((r) => r.data),
  listRuns: (projectId: number, pipelineId?: number) =>
    httpClient
      .get<Schemas['PipelineRunOut'][]>(`/projects/${projectId}/pipeline-runs`, {
        params: pipelineId ? { pipeline_id: pipelineId } : undefined,
      })
      .then((r) => r.data),
  listRunsPaged: (
    projectId: number,
    params?: {
      pipeline_id?: number;
      status?: string;
      keyword?: string;
      date_from?: string;
      date_to?: string;
      page?: number;
      page_size?: number;
    },
  ) =>
    httpClient
      .get<Schemas['PaginatedResponse_PipelineRunOut_']>(`/projects/${projectId}/pipeline-runs/paged`, { params })
      .then((r) => r.data),
  getRun: (projectId: number, runId: number) =>
    httpClient.get<Schemas['PipelineRunOut']>(`/projects/${projectId}/pipeline-runs/${runId}`).then((r) => r.data),
  rerun: (projectId: number, runId: number, useLatestCommit = false) =>
    httpClient
      .post<Schemas['PipelineRunOut']>(`/projects/${projectId}/pipeline-runs/${runId}/rerun-failed`, {
        use_latest_commit: useLatestCommit,
      })
      .then((r) => r.data),
  stepLog: (projectId: number, runId: number, step: string, offset: number, limitBytes = 65536, attempt?: number, signal?: AbortSignal) =>
    httpClient
      .get<Schemas['LogPageOut']>(
        `/projects/${projectId}/pipeline-runs/${runId}/steps/${encodeURIComponent(step)}/logs`,
        { params: { offset, limit_bytes: limitBytes, attempt }, signal },
      )
      .then((r) => r.data),
  cancelJob: (projectId: number, jobId: number) =>
    httpClient.post(`/projects/${projectId}/jobs/${jobId}/cancel`).then((r) => r.data),

  // Allure 在线报告与飞书卡片投递
  createRunShareLink: (projectId: number, runId: number) =>
    httpClient
      .post<Schemas['PipelineRunShareLinkOut']>(`/projects/${projectId}/pipeline-runs/${runId}/share-link`)
      .then((r) => r.data),
  previewRunCard: (projectId: number, runId: number) =>
    httpClient
      .get<Schemas['PipelineCardPreviewOut']>(`/projects/${projectId}/pipeline-runs/${runId}/card-preview`)
      .then((r) => r.data),
  listDeliveries: (
    projectId: number,
    pipelineId: number | undefined,
    page: number,
    pageSize: number,
    pipelineRunId?: number,
  ) =>
    httpClient
      .get<Schemas['PaginatedResponse_PipelineDeliveryOut_']>(`/projects/${projectId}/pipeline-deliveries/paged`, {
        params: { pipeline_id: pipelineId, pipeline_run_id: pipelineRunId, page, page_size: pageSize },
      })
      .then((r) => r.data),
  listNotificationDeliveriesPaged: (
    projectId: number,
    params?: {
      page?: number;
      page_size?: number;
      channel_id?: number;
      status?: string;
      event_type?: string;
      keyword?: string;
    },
  ) =>
    httpClient
      .get<Schemas['PaginatedResponse_NotificationDeliveryOut_']>(
        `/projects/${projectId}/notification-deliveries/paged`,
        { params },
      )
      .then((r) => r.data),
  resendDelivery: (projectId: number, deliveryId: number) =>
    httpClient
      .post<Schemas['PipelineDeliveryOut']>(`/projects/${projectId}/pipeline-deliveries/${deliveryId}/resend`)
      .then((r) => r.data),
  listAllureVersions: (projectId: number) =>
    httpClient.get<Schemas['AllureVersionOut'][]>(`/projects/${projectId}/allure-reports`).then((r) => r.data),
  listAllureVersionsPaged: (
    projectId: number,
    params?: {
      page?: number;
      page_size?: number;
      report_id?: number;
      pipeline_id?: number;
      run_id?: number;
      source_type?: string;
      include_cleaned?: boolean;
      keyword?: string;
    },
  ) =>
    httpClient
      .get<Schemas['PaginatedResponse_AllureVersionOut_']>(`/projects/${projectId}/allure-reports/paged`, { params })
      .then((r) => r.data),
  downloadAllureVersion: (projectId: number, versionId: number) =>
    httpClient
      .get<Blob>(`/projects/${projectId}/allure-reports/${versionId}/download`, { responseType: 'blob' })
      .then((r) => r.data),

  listArtifacts: (projectId: number) =>
    httpClient.get<ArtifactOut[]>(`/projects/${projectId}/artifacts`).then((r) => r.data),
  downloadArtifact: (projectId: number, artifactId: number) =>
    httpClient.get<Blob>(`/projects/${projectId}/artifacts/${artifactId}/download`, { responseType: 'blob' }).then((r) => r.data),
};
