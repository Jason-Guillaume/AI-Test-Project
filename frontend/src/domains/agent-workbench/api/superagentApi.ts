/**
 * SuperAgent 全栈协作 API 客户端：
 * 完整封装任务编排、计划确认/修订、Worker 精准控制、人工 Inbox、结构化产物审核/Diff/乐观锁/幂等入库与 Trace 查询。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';
import type {
  AgentTeamSummary,
  AiTracesResponse,
  ArtifactCommitResponse,
  ArtifactDetailResponse,
  ArtifactDiffResponse,
  ArtifactRevision,
  HumanDecision,
  HumanRequest,
  HumanRequestPage,
  PlanEdgeSpec,
  PlanNodeSpec,
  PlanReviseResponse,
  PlanRevision,
  RecoverTaskResponse,
  SuperAgentArtifact,
  SuperAgentEventEnvelope,
  SuperAgentTask,
  TaskChatResponse,
  TaskCreateRequest,
  TaskCreateResponse,
  TaskDetailResponse,
  WorkerControlAction,
  WorkerRun,
} from './superagentTypes';

export * from './superagentTypes';

export const superagentApi = {
  listTeams: (projectId: number) =>
    httpClient.get<AgentTeamSummary[]>(`/projects/${projectId}/teams`).then((r) => r.data),

  listTasks: (projectId: number, params?: { phase?: string; limit?: number; execution_only?: boolean }) =>
    httpClient
      .get<SuperAgentTask[]>(`/projects/${projectId}/superagent/tasks`, { params })
      .then((r) => r.data),

  listTasksPaged: (
    projectId: number,
    params?: {
      page?: number;
      page_size?: number;
      keyword?: string;
      mine?: boolean;
      phase?: string | null;
      execution_only?: boolean;
      sort_by?: 'id' | 'created_at' | 'updated_at' | 'phase';
      sort_order?: 'asc' | 'desc';
    },
  ) =>
    httpClient
      .get<Schemas['SuperAgentTaskPageOut']>(`/projects/${projectId}/superagent/tasks/paged`, { params })
      .then((r) => r.data),

  createTask: (projectId: number, body: TaskCreateRequest) =>
    httpClient
      .post<TaskCreateResponse>(`/projects/${projectId}/superagent/tasks`, body)
      .then((r) => r.data),

  getTaskDetail: (projectId: number, taskId: number) =>
    httpClient
      .get<TaskDetailResponse>(`/projects/${projectId}/superagent/tasks/${taskId}`)
      .then((r) => r.data),

  chatWithSupervisor: (
    projectId: number,
    taskId: number,
    body: { message: string; page_context?: Record<string, unknown> | null },
  ) =>
    httpClient
      .post<TaskChatResponse>(`/projects/${projectId}/superagent/tasks/${taskId}/chat`, body)
      .then((r) => r.data),

  confirmChatAction: (projectId: number, taskId: number, messageId: number) =>
    httpClient
      .post<{ phase: string }>(`/projects/${projectId}/superagent/tasks/${taskId}/chat/${messageId}/confirm`)
      .then((r) => r.data),

  pauseTask: (projectId: number, taskId: number) =>
    httpClient
      .post<SuperAgentTask>(`/projects/${projectId}/superagent/tasks/${taskId}/pause`)
      .then((r) => r.data),

  resumeTask: (projectId: number, taskId: number) =>
    httpClient
      .post<SuperAgentTask>(`/projects/${projectId}/superagent/tasks/${taskId}/resume`)
      .then((r) => r.data),

  cancelTask: (projectId: number, taskId: number) =>
    httpClient
      .post<SuperAgentTask>(`/projects/${projectId}/superagent/tasks/${taskId}/cancel`)
      .then((r) => r.data),

  recoverTask: (projectId: number, taskId: number) =>
    httpClient
      .post<RecoverTaskResponse>(`/projects/${projectId}/superagent/tasks/${taskId}/recover`)
      .then((r) => r.data),

  confirmPlan: (
    projectId: number,
    taskId: number,
    body?: { plan_version?: number; nodes?: PlanNodeSpec[]; edges?: PlanEdgeSpec[] },
  ) =>
    httpClient
      .post<{ task: SuperAgentTask; plan: PlanRevision }>(
        `/projects/${projectId}/superagent/tasks/${taskId}/plan/confirm`,
        body ?? {},
      )
      .then((r) => r.data),

  revisePlan: (
    projectId: number,
    taskId: number,
    body: { expected_version?: number; goal?: string; nodes: PlanNodeSpec[]; edges?: PlanEdgeSpec[] },
  ) =>
    httpClient
      .post<PlanReviseResponse>(
        `/projects/${projectId}/superagent/tasks/${taskId}/plan/revise`,
        body,
      )
      .then((r) => r.data),

  listTaskEvents: (
    projectId: number,
    taskId: number,
    params?: { after_id?: number; before_id?: number; tail?: boolean; limit?: number },
  ) =>
    httpClient
      .get<SuperAgentEventEnvelope[]>(`/projects/${projectId}/superagent/tasks/${taskId}/events`, {
        params,
      })
      .then((r) => r.data),

  controlWorker: (projectId: number, taskId: number, workerId: number, action: WorkerControlAction) =>
    httpClient
      .post<WorkerRun>(
        `/projects/${projectId}/superagent/tasks/${taskId}/workers/${workerId}/${action}`,
      )
      .then((r) => r.data),

  listInboxPaged: (
    projectId: number,
    params: { status?: string; request_type?: string; keyword?: string; page: number; page_size: number },
  ) =>
    httpClient
      .get<HumanRequestPage>(`/projects/${projectId}/superagent/inbox/paged`, { params })
      .then((r) => r.data),

  respondInbox: (
    projectId: number,
    reqId: number,
    body: { decision: HumanDecision; response_json?: Record<string, unknown> | null; comment?: string },
  ) =>
    httpClient
      .post<HumanRequest>(`/projects/${projectId}/superagent/inbox/${reqId}/respond`, body)
      .then((r) => r.data),

  listArtifacts: (
    projectId: number,
    params?: { task_id?: number; artifact_type?: string; status?: string },
  ) =>
    httpClient
      .get<SuperAgentArtifact[]>(`/projects/${projectId}/superagent/artifacts`, { params })
      .then((r) => r.data),

  getArtifact: (projectId: number, artifactId: number) =>
    httpClient
      .get<ArtifactDetailResponse>(`/projects/${projectId}/superagent/artifacts/${artifactId}`)
      .then((r) => r.data),

  diffArtifact: (projectId: number, artifactId: number, fromRev: number, toRev: number) =>
    httpClient
      .get<ArtifactDiffResponse>(`/projects/${projectId}/superagent/artifacts/${artifactId}/diff`, {
        params: { from_rev: fromRev, to_rev: toRev },
      })
      .then((r) => r.data),

  saveArtifactEdit: (
    projectId: number,
    artifactId: number,
    body: { expected_version: number; content_json: Record<string, unknown>; change_note?: string },
  ) =>
    httpClient
      .put<SuperAgentArtifact>(`/projects/${projectId}/superagent/artifacts/${artifactId}`, body)
      .then((r) => r.data),

  addArtifactSuggestion: (
    projectId: number,
    artifactId: number,
    body: {
      base_revision: number;
      content_json: Record<string, unknown>;
      author_type?: 'worker' | 'reviewer';
      author_label?: string;
    },
  ) =>
    httpClient
      .post<ArtifactRevision>(
        `/projects/${projectId}/superagent/artifacts/${artifactId}/suggestions`,
        body,
      )
      .then((r) => r.data),

  selectiveApplyArtifact: (
    projectId: number,
    artifactId: number,
    body: {
      source_revision: number;
      expected_version: number;
      accepted_item_ids?: string[];
      rejected_item_ids?: string[];
      accepted_fields?: string[];
    },
  ) =>
    httpClient
      .post<SuperAgentArtifact>(
        `/projects/${projectId}/superagent/artifacts/${artifactId}/selective-apply`,
        body,
      )
      .then((r) => r.data),

  rollbackArtifact: (projectId: number, artifactId: number, rev: number, expectedVersion?: number) =>
    httpClient
      .post<SuperAgentArtifact>(
        `/projects/${projectId}/superagent/artifacts/${artifactId}/rollback/${rev}`,
        expectedVersion ? { expected_version: expectedVersion } : {},
      )
      .then((r) => r.data),

  reworkArtifact: (projectId: number, artifactId: number, feedback: string) =>
    httpClient
      .post<SuperAgentArtifact>(
        `/projects/${projectId}/superagent/artifacts/${artifactId}/rework`,
        { feedback },
      )
      .then((r) => r.data),

  commitArtifact: (
    projectId: number,
    artifactId: number,
    body: {
      approved_revision: number;
      selected_item_ids?: string[];
      target_expected_versions?: Record<string, unknown>;
      extra_options?: Record<string, unknown>;
    },
  ) =>
    httpClient
      .post<ArtifactCommitResponse>(
        `/projects/${projectId}/superagent/artifacts/${artifactId}/commit`,
        body,
      )
      .then((r) => r.data),

  listAiTraces: (projectId: number, params?: { task_id?: number; limit?: number }) =>
    httpClient
      .get<AiTracesResponse>(`/projects/${projectId}/ai-traces`, { params })
      .then((r) => r.data),
};
