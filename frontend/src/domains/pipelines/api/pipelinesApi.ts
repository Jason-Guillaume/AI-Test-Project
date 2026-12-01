/**
 * 本地流水线领域 API：本地项目工作区、原生流水线列表/创建/触发、运行任务取消、制品与 Allure 报告。
 * 严格遵循 V2 架构规范：不暴露任何外部 CI、Jenkins、Dagu、云效连接接口。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { ArtifactOut, ExecutionJobOut, GitRepoOut, Paginated, PipelineOut, Schemas } from '@/shared/api/types';

export const pipelinesApi = {
  listWorkspaces: (projectId: number) =>
    httpClient.get<GitRepoOut[]>(`/projects/${projectId}/git-repositories`).then((r) => r.data),
  createWorkspace: (projectId: number, body: Schemas['GitRepoCreate']) =>
    httpClient.post<GitRepoOut>(`/projects/${projectId}/git-repositories`, body).then((r) => r.data),
  syncWorkspaceBranches: (projectId: number, repoId: number) =>
    httpClient.post(`/projects/${projectId}/git-repositories/${repoId}/sync-branches`).then((r) => r.data),

  listPipelines: (projectId: number) =>
    httpClient.get<PipelineOut[]>(`/projects/${projectId}/pipelines`).then((r) => r.data),
  createPipeline: (projectId: number, body: Schemas['PipelineCreate']) =>
    httpClient.post<PipelineOut>(`/projects/${projectId}/pipelines`, body).then((r) => r.data),
  triggerPipeline: (projectId: number, pipelineId: number, body: Schemas['PipelineTriggerRequest']) =>
    httpClient.post(`/projects/${projectId}/pipelines/${pipelineId}/trigger`, body).then((r) => r.data),

  listJobs: (projectId: number, params?: { page?: number; page_size?: number }) =>
    httpClient.get<Paginated<ExecutionJobOut>>(`/projects/${projectId}/jobs`, { params }).then((r) => r.data),
  cancelJob: (projectId: number, jobId: number) =>
    httpClient.post(`/projects/${projectId}/jobs/${jobId}/cancel`).then((r) => r.data),

  listArtifacts: (projectId: number) =>
    httpClient.get<ArtifactOut[]>(`/projects/${projectId}/artifacts`).then((r) => r.data),
  artifactDownloadUrl: (projectId: number, artifactId: number) =>
    `/api/v1/projects/${projectId}/artifacts/${artifactId}/download`,
};
