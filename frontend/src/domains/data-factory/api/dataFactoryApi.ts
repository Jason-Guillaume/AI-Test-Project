/**
 * 数据工厂领域 API：实时数据生成、数据模板 CRUD/克隆/预览、数据池生成/导入/导出/清理与操作历史。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { DataPoolOut, DataTemplateOut, Schemas } from '@/shared/api/types';

export type DataTemplatePreviewOut = Schemas['DataTemplatePreviewOut'];
export type DataHistoryOut = Schemas['DataHistoryOut'];
export type DataAssetBindingOut = Schemas['DataAssetBindingOut'];
export type DataAssetBindingCreate = Schemas['DataAssetBindingCreate'];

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
  updateTemplate: (projectId: number, templateId: number, body: Schemas['DataTemplateUpdate']) =>
    httpClient.patch<DataTemplateOut>(`/projects/${projectId}/data-templates/${templateId}`, body).then((r) => r.data),
  cloneTemplate: (projectId: number, templateId: number, body?: Schemas['DataTemplateCloneRequest'] | null) =>
    httpClient.post<DataTemplateOut>(`/projects/${projectId}/data-templates/${templateId}/clone`, body ?? null).then((r) => r.data),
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
  importPool: (projectId: number, body: Schemas['DataPoolImportRequest']) =>
    httpClient.post<DataPoolOut>(`/projects/${projectId}/data-pools/import`, body).then((r) => r.data),
  cleanupPool: (projectId: number, poolId: number) =>
    httpClient.post<DataPoolOut>(`/projects/${projectId}/data-pools/${poolId}/cleanup`).then((r) => r.data),
  exportPool: (projectId: number, poolId: number, format: 'json' | 'csv' | 'excel' = 'json') =>
    httpClient
      .get<Blob>(`/projects/${projectId}/data-pools/${poolId}/export`, { params: { format }, responseType: 'blob' })
      .then((r) => r.data),
  listHistory: (projectId: number) =>
    httpClient.get<DataHistoryOut[]>(`/projects/${projectId}/data-factory/history`).then((r) => r.data),
  listBindings: (
    projectId: number,
    params?: { asset_kind?: 'template' | 'pool'; asset_id?: number; target_type?: 'test_case' | 'business_scenario'; target_id?: number },
  ) =>
    httpClient
      .get<DataAssetBindingOut[]>(`/projects/${projectId}/data-factory/bindings`, { params })
      .then((r) => r.data),
  createBinding: (projectId: number, body: DataAssetBindingCreate) =>
    httpClient.post<DataAssetBindingOut>(`/projects/${projectId}/data-factory/bindings`, body).then((r) => r.data),
  deleteBinding: (projectId: number, bindingId: number) =>
    httpClient.delete<{ deleted: number }>(`/projects/${projectId}/data-factory/bindings/${bindingId}`).then((r) => r.data),
};
