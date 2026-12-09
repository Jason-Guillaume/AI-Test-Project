/**
 * Agent 工作台领域 API：会话管理、真实 SSE 流式对话、工具调用审批卡片与技能挂载。
 */
import { httpClient, streamSsePost, type SseEventPacket } from '@/shared/api/httpClient';
import type { AgentConfigOut, AgentSkillOut, ApprovalOut, MessageOut, SessionOut, Schemas } from '@/shared/api/types';

export const agentWorkbenchApi = {
  listAgents: (projectId: number) =>
    httpClient.get<AgentConfigOut[]>(`/projects/${projectId}/agents`).then((r) => r.data),
  listModels: (orgId: number) =>
    httpClient.get<Schemas['ModelConfigOut'][]>(`/organizations/${orgId}/models`, { params: { model_kind: 'chat' } }).then((r) => r.data),
  listSkills: (projectId: number) =>
    httpClient.get<AgentSkillOut[]>(`/projects/${projectId}/skills`).then((r) => r.data),
  listSessions: (projectId: number) =>
    httpClient.get<SessionOut[]>(`/projects/${projectId}/agent-sessions`).then((r) => r.data),
  createSession: (projectId: number, body: { agent_id?: number | null; title?: string }) =>
    httpClient.post<SessionOut>(`/projects/${projectId}/agent-sessions`, body).then((r) => r.data),
  cancelSession: (projectId: number, sessionId: number) =>
    httpClient.post(`/projects/${projectId}/agent-sessions/${sessionId}/cancel`).then((r) => r.data),
  restoreSession: (projectId: number, sessionId: number) =>
    httpClient.post<SessionOut>(`/projects/${projectId}/agent-sessions/${sessionId}/restore`).then((r) => r.data),
  listMessages: (projectId: number, sessionId: number) =>
    httpClient.get<MessageOut[]>(`/projects/${projectId}/agent-sessions/${sessionId}/messages`).then((r) => r.data),
  streamTurn: (
    projectId: number,
    sessionId: number,
    body: { message: string; load_skill_slugs?: string[]; model_id?: number },
    onEvent: (packet: SseEventPacket) => void,
    signal?: AbortSignal,
  ) => streamSsePost(`/projects/${projectId}/agent-sessions/${sessionId}/stream`, body, onEvent, signal),
  listApprovals: (projectId: number) =>
    httpClient.get<ApprovalOut[]>(`/projects/${projectId}/agent-approvals`).then((r) => r.data),
  listUnlinkedApprovalsPaged: (projectId: number, params: { status?: string; keyword?: string; page: number; page_size: number }) =>
    httpClient
      .get<Schemas['ApprovalPageOut']>(`/projects/${projectId}/agent-approvals/paged`, { params })
      .then((r) => r.data),
  decideApproval: (projectId: number, approvalId: number, approve: boolean) =>
    httpClient
      .post<ApprovalOut>(`/projects/${projectId}/agent-approvals/${approvalId}/decide`, { approve })
      .then((r) => r.data),
};
