/**
 * 系统管理后台 - AI 资产治理 API（模型、Agent、Skill、Tool、MCP 全生命周期）。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { AgentConfigOut, AgentSkillOut, McpServerOut, ModelConfigOut, Schemas } from '@/shared/api/types';

export type ConfigRevisionOut = Schemas['ConfigRevisionOut'];
export type ToolExecutionLogOut = Schemas['ToolExecutionLogOut'];

/** 对话类模型（model_kind === 'chat'）生效的角色路由标签（与后端团队策略及 ROLE_TEMPLATES 一致）。 */
export const CHAT_ROUTING_TAG_OPTIONS = [
  { value: 'fast_chat', label: '快速对话 (Supervisor / 检索汇总)' },
  { value: 'reasoning', label: '深度推理 (Planner / 需求用例分析)' },
  { value: 'coding', label: '代码与脚本 (自动化 / 流水线 Worker)' },
  { value: 'review', label: '质量复审 (独立 Reviewer)' },
] as const;

export const CHAT_ROUTING_TAG_LABELS: Record<string, string> = Object.fromEntries(
  CHAT_ROUTING_TAG_OPTIONS.map((item) => [item.value, item.label]),
);

export interface PlatformToolItem {
  name: string;
  category?: string;
  description?: string;
  json_schema?: Record<string, unknown>;
  return_contract?: Record<string, unknown> | string;
  permission?: string;
  risk_level?: string;
  has_side_effects?: boolean;
  requires_approval?: boolean;
  timeout_seconds?: number;
  parameters?: Record<string, unknown>;
  schema?: Record<string, unknown>;
  source?: string;
}

export interface AgentConfigPayload {
  name: string;
  slug?: string;
  role_type?: 'supervisor' | 'planner' | 'worker' | 'reviewer';
  version?: string;
  description?: string;
  system_prompt?: string;
  default_model_id?: number | null;
  fallback_model_id?: number | null;
  allowed_tools?: string[];
  allowed_skills?: string[];
  allowed_mcp_ids?: number[];
  knowledge_base_ids?: number[];
  max_model_calls?: number;
  max_tool_calls?: number;
  token_budget?: number;
  output_reserve_tokens?: number;
  timeout_seconds?: number;
  require_approval_for_side_effects?: boolean;
  enabled?: boolean;
}

export interface AgentSkillPayload {
  slug?: string;
  name: string;
  description?: string;
  markdown_content?: string;
  resources_json?: Record<string, unknown>;
  version?: string;
  source?: string;
  tags?: string[];
  applicable_agents?: string[];
  allowed_roles?: string[];
  enabled?: boolean;
}

export interface McpServerUpdatePayload {
  name?: string;
  endpoint_url?: string;
  allowed_tools?: string[];
  disabled_tools?: string[];
  required_role?: 'viewer' | 'tester' | 'owner';
  timeout_seconds?: number;
  enabled?: boolean;
}

export const adminAiApi = {
  listModels: (orgId: number) =>
    httpClient.get<ModelConfigOut[]>(`/organizations/${orgId}/models`).then((r) => r.data),
  createModel: (orgId: number, body: Schemas['ModelConfigCreate']) =>
    httpClient.post<ModelConfigOut>(`/organizations/${orgId}/models`, body).then((r) => r.data),
  testModel: (orgId: number, modelId: number) =>
    httpClient.post<Record<string, unknown>>(`/organizations/${orgId}/models/${modelId}/test`).then((r) => r.data),

  listAgents: (projectId: number) =>
    httpClient.get<AgentConfigOut[]>(`/projects/${projectId}/agents`).then((r) => r.data),
  createAgent: (projectId: number, body: AgentConfigPayload & { slug: string }) =>
    httpClient.post<AgentConfigOut>(`/projects/${projectId}/agents`, body).then((r) => r.data),
  updateAgent: (projectId: number, agentId: number, body: Partial<AgentConfigPayload>) =>
    httpClient.patch<AgentConfigOut>(`/projects/${projectId}/agents/${agentId}`, body).then((r) => r.data),
  copyAgent: (projectId: number, agentId: number, name?: string) =>
    httpClient
      .post<AgentConfigOut>(`/projects/${projectId}/agents/${agentId}/copy`, name ? { name } : {})
      .then((r) => r.data),
  deleteAgent: (projectId: number, agentId: number) =>
    httpClient
      .delete<{ deleted: boolean; agent_id: number }>(`/projects/${projectId}/agents/${agentId}`)
      .then((r) => r.data),
  listAgentRevisions: (projectId: number, agentId: number) =>
    httpClient.get<ConfigRevisionOut[]>(`/projects/${projectId}/agents/${agentId}/revisions`).then((r) => r.data),
  publishAgentRevision: (projectId: number, agentId: number, changeNote = '') =>
    httpClient
      .post<ConfigRevisionOut>(`/projects/${projectId}/agents/${agentId}/revisions`, { change_note: changeNote })
      .then((r) => r.data),
  rollbackAgent: (projectId: number, agentId: number, rev: number) =>
    httpClient.post<AgentConfigOut>(`/projects/${projectId}/agents/${agentId}/rollback/${rev}`).then((r) => r.data),
  debugAgent: (
    projectId: number,
    agentId: number,
    body: { message: string; model_id?: number | null; load_skill_slugs?: string[] },
  ) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/agents/${agentId}/debug`, body, { timeout: 90_000 })
      .then((r) => r.data),

  listSkills: (projectId: number) =>
    httpClient.get<AgentSkillOut[]>(`/projects/${projectId}/skills`).then((r) => r.data),
  createSkill: (projectId: number, body: AgentSkillPayload & { slug: string }) =>
    httpClient.post<AgentSkillOut>(`/projects/${projectId}/skills`, body).then((r) => r.data),
  updateSkill: (projectId: number, skillId: number, body: Partial<AgentSkillPayload>) =>
    httpClient.patch<AgentSkillOut>(`/projects/${projectId}/skills/${skillId}`, body).then((r) => r.data),
  importLocalSkills: (projectId: number) =>
    httpClient.post<AgentSkillOut[]>(`/projects/${projectId}/skills/import-local`).then((r) => r.data),
  listSkillRevisions: (projectId: number, skillId: number) =>
    httpClient.get<ConfigRevisionOut[]>(`/projects/${projectId}/skills/${skillId}/revisions`).then((r) => r.data),
  rollbackSkill: (projectId: number, skillId: number, rev: number) =>
    httpClient.post<AgentSkillOut>(`/projects/${projectId}/skills/${skillId}/rollback/${rev}`).then((r) => r.data),

  listTools: (projectId: number) =>
    httpClient.get<PlatformToolItem[]>(`/projects/${projectId}/tools`).then((r) => r.data),
  debugTool: (projectId: number, toolName: string, args: Record<string, unknown>) =>
    httpClient
      .post<{ tool_name: string; has_side_effects: boolean; result: unknown }>(
        `/projects/${projectId}/tools/${encodeURIComponent(toolName)}/debug`,
        { args },
      )
      .then((r) => r.data),
  listToolLogs: (projectId: number, limit = 50) =>
    httpClient
      .get<ToolExecutionLogOut[]>(`/projects/${projectId}/tool-logs`, { params: { limit } })
      .then((r) => r.data),

  listMcpServers: (projectId: number) =>
    httpClient.get<McpServerOut[]>(`/projects/${projectId}/mcp-servers`).then((r) => r.data),
  createMcpServer: (projectId: number, body: Schemas['McpServerCreate']) =>
    httpClient.post<McpServerOut>(`/projects/${projectId}/mcp-servers`, body).then((r) => r.data),
  updateMcpServer: (projectId: number, serverId: number, body: McpServerUpdatePayload) =>
    httpClient.patch<McpServerOut>(`/projects/${projectId}/mcp-servers/${serverId}`, body).then((r) => r.data),
  discoverMcp: (projectId: number, serverId: number) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/mcp-servers/${serverId}/discover`)
      .then((r) => r.data),
  toggleMcpTool: (projectId: number, serverId: number, toolName: string, enabled: boolean) =>
    httpClient
      .post<McpServerOut>(`/projects/${projectId}/mcp-servers/${serverId}/tools/toggle`, {
        tool_name: toolName,
        enabled,
      })
      .then((r) => r.data),
};
