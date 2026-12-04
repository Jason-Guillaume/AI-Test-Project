/**
 * 接口测试领域 API：集合目录 CRUD、接口定义 CRUD、在线调试、导出、预览/确认导入与调试历史。
 */
import { httpClient } from '@/shared/api/httpClient';
import type {
  ApiCollectionOut,
  ApiDebugHistoryOut,
  ApiDebugResponse,
  ApiDefinitionOut,
  Paginated,
  Schemas,
} from '@/shared/api/types';

export const apiTestingApi = {
  listCollections: (projectId: number) =>
    httpClient.get<ApiCollectionOut[]>(`/projects/${projectId}/api-collections`).then((r) => r.data),
  createCollection: (projectId: number, body: Schemas['ApiCollectionCreate']) =>
    httpClient.post<ApiCollectionOut>(`/projects/${projectId}/api-collections`, body).then((r) => r.data),
  updateCollection: (projectId: number, collectionId: number, body: Schemas['ApiCollectionUpdate']) =>
    httpClient
      .patch<ApiCollectionOut>(`/projects/${projectId}/api-collections/${collectionId}`, body)
      .then((r) => r.data),
  deleteCollection: (projectId: number, collectionId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/api-collections/${collectionId}`).then(() => undefined),

  listApis: (
    projectId: number,
    params: { page?: number; page_size?: number; keyword?: string; collection_id?: number; tag?: string },
  ) => httpClient.get<Paginated<ApiDefinitionOut>>(`/projects/${projectId}/apis`, { params }).then((r) => r.data),
  createApi: (projectId: number, body: Schemas['ApiDefinitionCreate']) =>
    httpClient.post<ApiDefinitionOut>(`/projects/${projectId}/apis`, body).then((r) => r.data),
  updateApi: (projectId: number, apiId: number, body: Schemas['ApiDefinitionUpdate']) =>
    httpClient.patch<ApiDefinitionOut>(`/projects/${projectId}/apis/${apiId}`, body).then((r) => r.data),
  deleteApi: (projectId: number, apiId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/apis/${apiId}`).then(() => undefined),

  debugApi: (projectId: number, apiId: number, body: Schemas['ApiDebugRequest']) =>
    httpClient.post<ApiDebugResponse>(`/projects/${projectId}/apis/${apiId}/debug`, body).then((r) => r.data),
  exportCurl: (projectId: number, apiId: number) =>
    httpClient.get<{ curl: string }>(`/projects/${projectId}/apis/${apiId}/export-curl`).then((r) => r.data),
  exportOpenapi: (projectId: number, params?: { collection_id?: number; api_ids?: string }) =>
    httpClient
      .get<Blob>(`/projects/${projectId}/apis/export`, { params, responseType: 'blob' })
      .then((r) => r.data),
  previewImportApis: (projectId: number, body: Schemas['ApiImportRequest']) =>
    httpClient
      .post<Schemas['ApiImportPreviewResult']>(`/projects/${projectId}/apis/import/preview`, body)
      .then((r) => r.data),
  importApis: (projectId: number, body: Schemas['ApiImportRequest']) =>
    httpClient.post<Schemas['ApiImportResult']>(`/projects/${projectId}/apis/import`, body).then((r) => r.data),
  listDebugHistories: (projectId: number, apiId?: number) =>
    httpClient
      .get<ApiDebugHistoryOut[]>(`/projects/${projectId}/api-debug-histories`, {
        params: apiId ? { api_id: apiId } : undefined,
      })
      .then((r) => r.data),
};
