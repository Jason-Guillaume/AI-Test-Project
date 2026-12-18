/**
 * RAG 知识库领域 API：知识库配置、授权模型诊断、分块预览、代际安全重建、文档切片与 POST 混合检索诊断。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { KnowledgeDocumentOut, Schemas } from '@/shared/api/types';

export type KnowledgeBaseOut = Schemas['KnowledgeBaseOut'];
export type KnowledgeBaseHealthOut = Schemas['KnowledgeBaseHealthOut'];
export type KnowledgeModelOptionOut = Schemas['KnowledgeModelOptionOut'];
export type KnowledgeChunkOut = Schemas['KnowledgeChunkOut'];
export type ChunkPreviewRequest = Schemas['ChunkPreviewRequest'];
export type ChunkPreviewResponse = Schemas['ChunkPreviewResponse'];
export type RebuildPreviewOut = Schemas['RebuildPreviewOut'];
export type RebuildRequest = Schemas['RebuildRequest'];
export type RebuildStartOut = Schemas['RebuildStartOut'];
export type KnowledgeSearchRequest = Schemas['KnowledgeSearchRequest'];
export type KnowledgeSearchHit = Schemas['KnowledgeHitOut'];
export type AgentKnowledgeSearchResponse = Schemas['AgentKnowledgeSearchResponse'];

export const knowledgeApi = {
  listBases: (projectId: number) =>
    httpClient.get<KnowledgeBaseOut[]>(`/projects/${projectId}/knowledge/bases`).then((r) => r.data),
  createBase: (projectId: number, body: Schemas['KnowledgeBaseCreate']) =>
    httpClient.post<KnowledgeBaseOut>(`/projects/${projectId}/knowledge/bases`, body).then((r) => r.data),
  updateBase: (projectId: number, kbId: number, body: Schemas['KnowledgeBaseUpdate']) =>
    httpClient.patch<KnowledgeBaseOut>(`/projects/${projectId}/knowledge/bases/${kbId}`, body).then((r) => r.data),
  getBaseHealth: (projectId: number, kbId: number) =>
    httpClient.get<KnowledgeBaseHealthOut>(`/projects/${projectId}/knowledge/bases/${kbId}/health`).then((r) => r.data),
  listKnowledgeModels: (projectId: number, modelKind?: 'embedding' | 'rerank') =>
    httpClient
      .get<KnowledgeModelOptionOut[]>(`/projects/${projectId}/knowledge/models`, {
        params: modelKind ? { model_kind: modelKind } : undefined,
      })
      .then((r) => r.data),
  testKnowledgeModel: (projectId: number, modelId: number) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/knowledge/models/${modelId}/test`)
      .then((r) => r.data),
  previewChunking: (projectId: number, kbId: number, body: ChunkPreviewRequest) =>
    httpClient
      .post<ChunkPreviewResponse>(`/projects/${projectId}/knowledge/bases/${kbId}/chunk-preview`, body)
      .then((r) => r.data),
  previewRebuild: (projectId: number, kbId: number) =>
    httpClient.get<RebuildPreviewOut>(`/projects/${projectId}/knowledge/bases/${kbId}/rebuild-preview`).then((r) => r.data),
  startRebuild: (projectId: number, kbId: number, body: RebuildRequest) =>
    httpClient.post<RebuildStartOut>(`/projects/${projectId}/knowledge/bases/${kbId}/rebuild`, body).then((r) => r.data),

  listDocuments: (projectId: number, baseId?: number, includeDeleted = false) =>
    httpClient
      .get<KnowledgeDocumentOut[]>(`/projects/${projectId}/knowledge/documents`, {
        params: { knowledge_base_id: baseId, include_deleted: includeDeleted },
      })
      .then((r) => r.data),
  listVersions: (projectId: number, documentId: number) =>
    httpClient
      .get<Schemas['KnowledgeDocVersionOut'][]>(`/projects/${projectId}/knowledge/documents/${documentId}/versions`)
      .then((r) => r.data),
  listChunks: (projectId: number, documentId: number) =>
    httpClient
      .get<KnowledgeChunkOut[]>(`/projects/${projectId}/knowledge/documents/${documentId}/chunks`)
      .then((r) => r.data),
  uploadDocument: (projectId: number, file: File, baseId?: number) => {
    const body = new FormData();
    body.append('file', file);
    body.append('async_index', 'true');
    if (baseId) body.append('knowledge_base_id', String(baseId));
    return httpClient.post<KnowledgeDocumentOut>(`/projects/${projectId}/knowledge/documents/upload`, body).then((r) => r.data);
  },
  createDocument: (
    projectId: number,
    body: { title: string; content: string; source_type?: string; category?: string; knowledge_base_id?: number },
  ) => httpClient.post<KnowledgeDocumentOut>(`/projects/${projectId}/knowledge/documents`, body).then((r) => r.data),
  reparseDocument: (projectId: number, documentId: number) =>
    httpClient.post<KnowledgeDocumentOut>(`/projects/${projectId}/knowledge/documents/${documentId}/reparse`).then((r) => r.data),
  reindexDocument: (projectId: number, documentId: number) =>
    httpClient.post<KnowledgeDocumentOut>(`/projects/${projectId}/knowledge/documents/${documentId}/reindex`).then((r) => r.data),
  retryFailed: (projectId: number, baseId?: number) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/knowledge/documents/retry-failed`, null, {
        params: { knowledge_base_id: baseId },
      })
      .then((r) => r.data),
  batchDelete: (projectId: number, documentIds: number[], hardDelete = false, knowledgeBaseId?: number) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/knowledge/documents/batch-delete`, {
        document_ids: documentIds,
        knowledge_base_id: knowledgeBaseId ?? null,
        hard_delete: hardDelete,
      })
      .then((r) => r.data),
  restoreDocuments: (projectId: number, documentIds: number[], knowledgeBaseId?: number) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/knowledge/documents/restore`, {
        document_ids: documentIds,
        knowledge_base_id: knowledgeBaseId ?? null,
      })
      .then((r) => r.data),

  searchHybrid: (projectId: number, body: KnowledgeSearchRequest) =>
    httpClient.post<AgentKnowledgeSearchResponse>(`/projects/${projectId}/knowledge/search`, body).then((r) => r.data),
  search: (projectId: number, q: string, top_k = 5, baseId?: number, rerank?: boolean) =>
    httpClient
      .post<AgentKnowledgeSearchResponse>(`/projects/${projectId}/knowledge/search`, {
        query: q,
        top_k,
        knowledge_base_id: baseId ?? null,
        rerank: rerank ?? null,
      })
      .then((r) => r.data.hits),
};
