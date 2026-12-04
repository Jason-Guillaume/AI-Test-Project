/**
 * 数据工厂领域 API：实时数据生成调用、数据模板管理/预览与数据池批量生成/清理。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { DataPoolOut, DataTemplateOut, Schemas } from '@/shared/api/types';

export type DataTemplatePreviewOut = Schemas['DataTemplatePreviewOut'];

export interface DataTemplatePreviewPayload {
  count?: number;
  seed?: number | null;
  mode?: 'normal' | 'boundary' | 'abnormal';
  schema_override?: Record<string, unknown> | null;
}

export const dataFactoryApi = {
  invoke: (projectId: number, tool_name: string, payload: Record<string, unknown>) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/data-factory/invoke`, { tool_name, payload })
      .then((r) => r.data),
  listTemplates: (projectId: number) =>
    httpClient.get<DataTemplateOut[]>(`/projects/${projectId}/data-templates`).then((r) => r.data),
  createTemplate: (projectId: number, body: Schemas['DataTemplateCreate']) =>
    httpClient.post<DataTemplateOut>(`/projects/${projectId}/data-templates`, body).then((r) => r.data),
  deleteTemplate: (projectId: number, templateId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/data-templates/${templateId}`).then(() => undefined),
  previewTemplate: (projectId: number, templateId: number, body: DataTemplatePreviewPayload = {}) =>
    httpClient
      .post<DataTemplatePreviewOut>(`/projects/${projectId}/data-templates/${templateId}/preview`, {
        count: body.count ?? 3,
        seed: body.seed ?? null,
        mode: body.mode ?? 'normal',
        schema_override: body.schema_override ?? null,
      })
      .then((r) => r.data),
  listPools: (projectId: number) =>
    httpClient.get<DataPoolOut[]>(`/projects/${projectId}/data-pools`).then((r) => r.data),
  generatePool: (projectId: number, body: Schemas['DataPoolGenerateRequest']) =>
    httpClient.post<DataPoolOut>(`/projects/${projectId}/data-pools/generate`, body).then((r) => r.data),
  cleanupPool: (projectId: number, poolId: number) =>
    httpClient.post(`/projects/${projectId}/data-pools/${poolId}/cleanup`).then((r) => r.data),
  exportPool: (projectId: number, poolId: number, format: 'json' | 'csv' = 'json') =>
    httpClient
      .get<Blob>(`/projects/${projectId}/data-pools/${poolId}/export`, { params: { format }, responseType: 'blob' })
      .then((r) => r.data),
};
