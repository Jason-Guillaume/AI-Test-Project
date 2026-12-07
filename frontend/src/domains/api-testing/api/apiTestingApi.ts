/**
 * 接口测试领域 API：集合目录 CRUD/树、接口定义 CRUD/复制/批量移动删除、在线调试、导出与预览/确认导入。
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

export type CollectionSelection =
  | { kind: 'all' }
  | { kind: 'uncategorized' }
  | { kind: 'collection'; id: number };

export type ApiCollectionTreeItem = Schemas['ApiCollectionTreeNode'] & {
  direct_api_count?: number;
};

export function selectionToQueryParams(selection: CollectionSelection): {
  collection_id?: number;
  uncategorized?: boolean;
} {
  if (selection.kind === 'uncategorized') return { uncategorized: true };
  if (selection.kind === 'collection') return { collection_id: selection.id };
  return {};
}

export function calcTotalAllApis(treeNodes: ApiCollectionTreeItem[], uncategorizedCount: number): number {
  return treeNodes.reduce((sum, node) => sum + (node.api_count ?? 0), 0) + uncategorizedCount;
}

export function collectCollectionParentKeys(nodes: ApiCollectionTreeItem[]): string[] {
  const keys: string[] = [];
  for (const node of nodes) {
    if ((node.children?.length ?? 0) > 0) {
      keys.push(String(node.id), ...collectCollectionParentKeys(node.children ?? []));
    }
  }
  return keys;
}

export function filterCollectionTree(
  nodes: ApiCollectionTreeItem[],
  keyword: string,
): { items: ApiCollectionTreeItem[]; expandKeys: string[] } {
  const q = keyword.trim().toLowerCase();
  if (!q) return { items: nodes, expandKeys: [] };
  const items: ApiCollectionTreeItem[] = [];
  const expandKeys: string[] = [];
  for (const node of nodes) {
    const childResult = filterCollectionTree(node.children ?? [], keyword);
    if (node.name.toLowerCase().includes(q) || childResult.items.length > 0) {
      items.push({ ...node, children: childResult.items });
      if (childResult.items.length > 0) {
        expandKeys.push(String(node.id), ...childResult.expandKeys);
      }
    }
  }
  return { items, expandKeys };
}

export const apiTestingApi = {
  listCollections: (projectId: number) =>
    httpClient.get<ApiCollectionOut[]>(`/projects/${projectId}/api-collections`).then((r) => r.data),
  getCollectionTree: (projectId: number) =>
    httpClient.get<ApiCollectionTreeItem[]>(`/projects/${projectId}/api-collections/tree`).then((r) => r.data),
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
    params: {
      page?: number;
      page_size?: number;
      keyword?: string;
      collection_id?: number;
      uncategorized?: boolean;
      method?: string;
      tag?: string;
      sort_by?: string;
      sort_order?: 'asc' | 'desc';
    },
  ) => httpClient.get<Paginated<ApiDefinitionOut>>(`/projects/${projectId}/apis`, { params }).then((r) => r.data),
  getApi: (projectId: number, apiId: number) =>
    httpClient.get<ApiDefinitionOut>(`/projects/${projectId}/apis/${apiId}`).then((r) => r.data),
  createApi: (projectId: number, body: Schemas['ApiDefinitionCreate']) =>
    httpClient.post<ApiDefinitionOut>(`/projects/${projectId}/apis`, body).then((r) => r.data),
  updateApi: (projectId: number, apiId: number, body: Schemas['ApiDefinitionUpdate']) =>
    httpClient.patch<ApiDefinitionOut>(`/projects/${projectId}/apis/${apiId}`, body).then((r) => r.data),
  deleteApi: (projectId: number, apiId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/apis/${apiId}`).then(() => undefined),
  cloneApi: (projectId: number, apiId: number, targetCollectionId?: number) =>
    httpClient
      .post<ApiDefinitionOut>(`/projects/${projectId}/apis/${apiId}/clone`, undefined, {
        params: targetCollectionId !== undefined ? { target_collection_id: targetCollectionId } : undefined,
      })
      .then((r) => r.data),
  batchMoveApis: (projectId: number, body: Schemas['ApiBatchMoveRequest']) =>
    httpClient.post<Schemas['ApiBatchOutcome']>(`/projects/${projectId}/apis/batch-move`, body).then((r) => r.data),
  batchDeleteApis: (projectId: number, body: Schemas['ApiBatchDeleteRequest']) =>
    httpClient.post<Schemas['ApiBatchOutcome']>(`/projects/${projectId}/apis/batch-delete`, body).then((r) => r.data),

  debugApi: (projectId: number, apiId: number, body: Schemas['ApiDebugRequest']) =>
    httpClient.post<ApiDebugResponse>(`/projects/${projectId}/apis/${apiId}/debug`, body).then((r) => r.data),
  exportCurl: (projectId: number, apiId: number) =>
    httpClient.get<{ curl: string }>(`/projects/${projectId}/apis/${apiId}/export-curl`).then((r) => r.data),
  exportOpenapi: (projectId: number, params?: { collection_id?: number; uncategorized?: boolean; api_ids?: string }) =>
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
