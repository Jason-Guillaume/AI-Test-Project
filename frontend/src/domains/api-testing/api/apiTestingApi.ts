/**
 * 接口测试领域 API：集合目录、接口定义 CRUD、在线调试、cURL 导出、批量导入与调试历史。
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

  listApis: (projectId: number, params: { page?: number; page_size?: number; keyword?: string; collection_id?: number }) =>
    httpClient.get<Paginated<ApiDefinitionOut>>(`/projects/${projectId}/apis`, { params }).then((r) => r.data),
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
  importApis: (projectId: number, body: Schemas['ApiImportRequest']) =>
    httpClient.post<Schemas['ApiImportResult']>(`/projects/${projectId}/apis/import`, body).then((r) => r.data),
  listDebugHistories: (projectId: number) =>
    httpClient.get<ApiDebugHistoryOut[]>(`/projects/${projectId}/api-debug-histories`).then((r) => r.data),
};
