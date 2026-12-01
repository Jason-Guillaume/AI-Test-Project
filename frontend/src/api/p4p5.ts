/**
 * P4-P5 Agent、模型中心、Skill、MCP、知识库与 AI 评测 API 客户端。
 */
import { httpClient } from '@/api/client';

export interface AgentConfigItem {
  id: number;
  name: string;
  slug: string;
  description: string;
  allowed_tools: string[];
  token_budget: number;
  max_tool_calls: number;
  require_approval_for_side_effects: boolean;
  enabled: boolean;
}

export interface AgentSessionItem {
  id: number;
  project_id: number;
  agent_id?: number | null;
  title: string;
  status: string;
  loaded_skills: string[];
  total_tokens: number;
  last_trace_id: string;
  created_at: string;
}

export interface AgentMessageItem {
  id: number;
  role: string;
  content: string;
  tool_calls_json: Array<Record<string, unknown>>;
  structured_output?: { pending_approvals?: Array<Record<string, unknown>> } | null;
  trace_id: string;
  token_count: number;
  created_at: string;
}

export interface ApprovalItem {
  id: number;
  session_id: number;
  tool_name: string;
  operation_summary: string;
  actual_args: Record<string, unknown>;
  status: string;
  expires_at: string;
  execution_result?: Record<string, unknown> | null;
}

export const p4p5Api = {
  listModels: (orgId: number) => httpClient.get(`/organizations/${orgId}/models`).then((r) => r.data),
  createModel: (orgId: number, body: Record<string, unknown>) =>
    httpClient.post(`/organizations/${orgId}/models`, body).then((r) => r.data),
  testModel: (orgId: number, modelId: number) =>
    httpClient.post(`/organizations/${orgId}/models/${modelId}/test`).then((r) => r.data),
  listAgents: (pid: number) => httpClient.get<AgentConfigItem[]>(`/projects/${pid}/agents`).then((r) => r.data),
  listTools: (pid: number) => httpClient.get(`/projects/${pid}/tools`).then((r) => r.data),
  listSkills: (pid: number) => httpClient.get(`/projects/${pid}/skills`).then((r) => r.data),
  importLocalSkills: (pid: number) => httpClient.post(`/projects/${pid}/skills/import-local`).then((r) => r.data),
  listMcpServers: (pid: number) => httpClient.get(`/projects/${pid}/mcp-servers`).then((r) => r.data),
  createMcpServer: (pid: number, body: Record<string, unknown>) =>
    httpClient.post(`/projects/${pid}/mcp-servers`, body).then((r) => r.data),
  discoverMcp: (pid: number, serverId: number) =>
    httpClient.post(`/projects/${pid}/mcp-servers/${serverId}/discover`).then((r) => r.data),
  listSessions: (pid: number) => httpClient.get<AgentSessionItem[]>(`/projects/${pid}/agent-sessions`).then((r) => r.data),
  createSession: (pid: number, body: { agent_id?: number; title?: string }) =>
    httpClient.post<AgentSessionItem>(`/projects/${pid}/agent-sessions`, body).then((r) => r.data),
  listMessages: (pid: number, sid: number) =>
    httpClient.get<AgentMessageItem[]>(`/projects/${pid}/agent-sessions/${sid}/messages`).then((r) => r.data),
  chatTurn: (pid: number, sid: number, body: { message: string; load_skill_slugs?: string[] }) =>
    httpClient.post(`/projects/${pid}/agent-sessions/${sid}/chat`, body).then((r) => r.data),
  cancelSession: (pid: number, sid: number) =>
    httpClient.post(`/projects/${pid}/agent-sessions/${sid}/cancel`).then((r) => r.data),
  listApprovals: (pid: number) => httpClient.get<ApprovalItem[]>(`/projects/${pid}/agent-approvals`).then((r) => r.data),
  decideApproval: (pid: number, approvalId: number, approve: boolean) =>
    httpClient.post<ApprovalItem>(`/projects/${pid}/agent-approvals/${approvalId}/decide`, { approve }).then((r) => r.data),
  draftCases: (pid: number, requirement_text: string) =>
    httpClient.post(`/projects/${pid}/ai/case-generation/draft`, { requirement_text }).then((r) => r.data),
  commitCases: (pid: number, approved_cases: unknown[]) =>
    httpClient.post(`/projects/${pid}/ai/case-generation/commit`, { approved_cases }).then((r) => r.data),
  listKnowledgeDocs: (pid: number) => httpClient.get(`/projects/${pid}/knowledge/documents`).then((r) => r.data),
  createKnowledgeDoc: (pid: number, body: { title: string; content: string }) =>
    httpClient.post(`/projects/${pid}/knowledge/documents`, body).then((r) => r.data),
  searchKnowledge: (pid: number, q: string) =>
    httpClient.get(`/projects/${pid}/knowledge/search`, { params: { q } }).then((r) => r.data),
  listEvalDatasets: (pid: number) => httpClient.get(`/projects/${pid}/ai-eval/datasets`).then((r) => r.data),
  createEvalDataset: (pid: number, body: { name: string; dataset_type: string; has_ground_truth: boolean }) =>
    httpClient.post(`/projects/${pid}/ai-eval/datasets`, body).then((r) => r.data),
  listFunasrExperiments: (pid: number) => httpClient.get(`/projects/${pid}/ai-eval/funasr-experiments`).then((r) => r.data),
};
