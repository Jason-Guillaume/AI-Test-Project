/**
 * Agent 团队治理与项目级 AI 全链路 Trace 观测 API。
 * 覆盖 /projects/{pid}/teams/* 完整生命周期与 /projects/{pid}/ai-traces。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';

export type AgentTeamOut = Schemas['AgentTeamOut'];
export type ConfigRevisionOut = Schemas['ConfigRevisionOut'];

export interface RoleModelPolicy {
  routing_tag?: string;
  model_id?: number | null;
}

export interface AgentTeamPayload {
  name: string;
  slug?: string | null;
  description?: string;
  supervisor_agent_id?: number | null;
  planner_agent_id?: number | null;
  reviewer_agent_id?: number | null;
  worker_agent_ids?: number[];
  role_model_policies_json?: Record<string, RoleModelPolicy>;
  knowledge_base_ids?: number[];
  approval_rules_json?: Record<string, unknown>;
  max_concurrency?: number;
  token_budget?: number;
  cost_budget_usd?: number;
  timeout_seconds?: number;
  max_nodes?: number;
  max_rework_rounds?: number;
  enabled?: boolean;
  is_default?: boolean;
  change_note?: string;
}

export interface TeamValidateResult {
  team_id: number;
  valid: boolean;
  errors: string[];
  warnings: string[];
}

export interface TeamRoleModelChainItem {
  id: number;
  name: string;
  model_id: string;
  last_health_status: string;
}

export interface TeamReferencesResponse {
  team_id: number;
  name: string;
  enabled: boolean;
  is_default: boolean;
  active_tasks: {
    count: number;
    items: Array<{ id: number; title: string; phase: string; status: string }>;
  };
  total_tasks_count: number;
  sessions_count: number;
  can_delete: boolean;
  can_disable: boolean;
  blocking_reasons: string[];
  diagnostics: {
    healthy: boolean;
    errors: string[];
    warnings: string[];
    role_model_chains: Record<string, TeamRoleModelChainItem[]>;
    bound_agents_count: number;
  };
}

export interface AiTraceWorkerRow {
  worker_run_id: number;
  task_id: number;
  node_key: string;
  role_template: string;
  phase: string;
  attempt_no: number;
  actual_model_name: string;
  actual_provider: string;
  usage: Record<string, unknown>;
  tool_calls_count: number;
  started_at: string | null;
  finished_at: string | null;
}

export interface AiTraceEventRow {
  id: number;
  task_id: number;
  worker_run_id: number | null;
  event_family: string;
  trace_id: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface AiTraceToolLogRow {
  id: number;
  tool_name: string;
  tool_source: string;
  status: string;
  duration_ms: number;
  trace_id: string;
  created_at: string;
}

export interface AiTracesResponse {
  project_id: number;
  workers: AiTraceWorkerRow[];
  events: AiTraceEventRow[];
  tool_logs: AiTraceToolLogRow[];
}

export const teamsApi = {
  listTeams: (projectId: number) =>
    httpClient.get<AgentTeamOut[]>(`/projects/${projectId}/teams`).then((r) => r.data),

  getTeam: (projectId: number, teamId: number) =>
    httpClient.get<AgentTeamOut>(`/projects/${projectId}/teams/${teamId}`).then((r) => r.data),

  createTeam: (projectId: number, body: AgentTeamPayload) =>
    httpClient.post<AgentTeamOut>(`/projects/${projectId}/teams`, body).then((r) => r.data),

  updateTeam: (projectId: number, teamId: number, body: Partial<AgentTeamPayload>) =>
    httpClient.patch<AgentTeamOut>(`/projects/${projectId}/teams/${teamId}`, body).then((r) => r.data),

  deleteTeam: (projectId: number, teamId: number) =>
    httpClient.delete<{ deleted: boolean; team_id: number }>(`/projects/${projectId}/teams/${teamId}`).then((r) => r.data),

  copyTeam: (projectId: number, teamId: number, name?: string) =>
    httpClient
      .post<AgentTeamOut>(`/projects/${projectId}/teams/${teamId}/copy`, name ? { name } : {})
      .then((r) => r.data),

  toggleTeam: (projectId: number, teamId: number, enabled: boolean) =>
    httpClient
      .post<AgentTeamOut>(`/projects/${projectId}/teams/${teamId}/toggle`, { enabled })
      .then((r) => r.data),

  validateTeam: (projectId: number, teamId: number) =>
    httpClient.post<TeamValidateResult>(`/projects/${projectId}/teams/${teamId}/validate`).then((r) => r.data),

  getTeamReferences: (projectId: number, teamId: number) =>
    httpClient.get<TeamReferencesResponse>(`/projects/${projectId}/teams/${teamId}/references`).then((r) => r.data),

  listTeamRevisions: (projectId: number, teamId: number) =>
    httpClient.get<ConfigRevisionOut[]>(`/projects/${projectId}/teams/${teamId}/revisions`).then((r) => r.data),

  publishTeamRevision: (projectId: number, teamId: number, changeNote = '') =>
    httpClient
      .post<ConfigRevisionOut>(`/projects/${projectId}/teams/${teamId}/revisions`, { change_note: changeNote })
      .then((r) => r.data),

  rollbackTeam: (projectId: number, teamId: number, rev: number) =>
    httpClient.post<AgentTeamOut>(`/projects/${projectId}/teams/${teamId}/rollback/${rev}`).then((r) => r.data),

  listAiTraces: (projectId: number, params?: { task_id?: number; limit?: number }) =>
    httpClient
      .get<AiTracesResponse>(`/projects/${projectId}/ai-traces`, { params })
      .then((r) => r.data),
};
