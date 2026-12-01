/**
 * 系统管理后台 - AI 资产治理 API（模型、Agent、Skill、Tool、MCP）。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { AgentConfigOut, AgentSkillOut, McpServerOut, ModelConfigOut, Schemas } from '@/shared/api/types';

export interface PlatformToolItem {
  name: string;
  description?: string;
  risk_level?: string;
  category?: string;
  parameters?: Record<string, unknown>;
  schema?: Record<string, unknown>;
  requires_approval?: boolean;
  source?: string;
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

  listSkills: (projectId: number) =>
    httpClient.get<AgentSkillOut[]>(`/projects/${projectId}/skills`).then((r) => r.data),
  importLocalSkills: (projectId: number) =>
    httpClient.post<Record<string, unknown>>(`/projects/${projectId}/skills/import-local`).then((r) => r.data),

  listTools: (projectId: number) =>
    httpClient.get<PlatformToolItem[]>(`/projects/${projectId}/tools`).then((r) => r.data),

  listMcpServers: (projectId: number) =>
    httpClient.get<McpServerOut[]>(`/projects/${projectId}/mcp-servers`).then((r) => r.data),
  createMcpServer: (projectId: number, body: Schemas['McpServerCreate']) =>
    httpClient.post<McpServerOut>(`/projects/${projectId}/mcp-servers`, body).then((r) => r.data),
  discoverMcp: (projectId: number, serverId: number) =>
    httpClient.post<Record<string, unknown>>(`/projects/${projectId}/mcp-servers/${serverId}/discover`).then((r) => r.data),
};
