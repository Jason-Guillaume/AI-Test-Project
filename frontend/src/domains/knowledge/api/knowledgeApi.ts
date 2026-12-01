/**
 * RAG 知识库领域 API：知识文档列表/创建、切片与混合检索调试。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { KnowledgeDocumentOut, Schemas } from '@/shared/api/types';

export interface KnowledgeSearchHit {
  chunk_id?: number;
  document_id?: number;
  title?: string;
  content?: string;
  chunk_text?: string;
  score?: number;
  vector_score?: number;
  keyword_score?: number;
  rank?: number;
  source?: string;
  source_ref?: string;
  document_version?: number;
}

export const knowledgeApi = {
  listDocuments: (projectId: number, baseId?: number) =>
    httpClient.get<KnowledgeDocumentOut[]>(`/projects/${projectId}/knowledge/documents`, { params: { knowledge_base_id: baseId } }).then((r) => r.data),
  listBases: (projectId: number) =>
    httpClient.get<Schemas['KnowledgeBaseOut'][]>(`/projects/${projectId}/knowledge/bases`).then((r) => r.data),
  listVersions: (projectId: number, documentId: number) =>
    httpClient.get<Schemas['KnowledgeDocVersionOut'][]>(`/projects/${projectId}/knowledge/documents/${documentId}/versions`).then((r) => r.data),
  uploadDocument: (projectId: number, file: File, baseId?: number) => {
    const body = new FormData();
    body.append('file', file);
    body.append('async_index', 'true');
    if (baseId) body.append('knowledge_base_id', String(baseId));
    return httpClient.post<KnowledgeDocumentOut>(`/projects/${projectId}/knowledge/documents/upload`, body).then((r) => r.data);
  },
  createDocument: (projectId: number, body: { title: string; content: string; source_type?: string; knowledge_base_id?: number }) =>
    httpClient.post<KnowledgeDocumentOut>(`/projects/${projectId}/knowledge/documents`, body).then((r) => r.data),
  search: (projectId: number, q: string, top_k = 5, baseId?: number, rerank?: boolean) =>
    httpClient
      .get<KnowledgeSearchHit[] | { hits?: KnowledgeSearchHit[]; items?: KnowledgeSearchHit[] }>(
        `/projects/${projectId}/knowledge/search`,
        { params: { q, top_k, knowledge_base_id: baseId, rerank } },
      )
      .then((r) => {
        if (Array.isArray(r.data)) return r.data;
        return r.data.hits ?? r.data.items ?? [];
      }),
};
