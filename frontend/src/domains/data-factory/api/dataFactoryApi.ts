/**
 * 数据工厂领域 API：实时数据生成调用、数据模板管理与数据池批量生成/清理。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { DataPoolOut, DataTemplateOut, Schemas } from '@/shared/api/types';

export const dataFactoryApi = {
  invoke: (projectId: number, tool_name: string, payload: Record<string, unknown>) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/data-factory/invoke`, { tool_name, payload })
      .then((r) => r.data),
  listTemplates: (projectId: number) =>
    httpClient.get<DataTemplateOut[]>(`/projects/${projectId}/data-templates`).then((r) => r.data),
  createTemplate: (projectId: number, body: Schemas['DataTemplateCreate']) =>
    httpClient.post<DataTemplateOut>(`/projects/${projectId}/data-templates`, body).then((r) => r.data),
  listPools: (projectId: number) =>
    httpClient.get<DataPoolOut[]>(`/projects/${projectId}/data-pools`).then((r) => r.data),
  generatePool: (projectId: number, body: Schemas['DataPoolGenerateRequest']) =>
    httpClient.post<DataPoolOut>(`/projects/${projectId}/data-pools/generate`, body).then((r) => r.data),
  cleanupPool: (projectId: number, poolId: number) =>
    httpClient.post(`/projects/${projectId}/data-pools/${poolId}/cleanup`).then((r) => r.data),
};
