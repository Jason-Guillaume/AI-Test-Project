/**
 * RAG 知识库领域 API：知识文档列表/创建、切片与混合检索调试。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { KnowledgeDocumentOut } from '@/shared/api/types';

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
}

export const knowledgeApi = {
  listDocuments: (projectId: number) =>
    httpClient.get<KnowledgeDocumentOut[]>(`/projects/${projectId}/knowledge/documents`).then((r) => r.data),
  createDocument: (projectId: number, body: { title: string; content: string; source_type?: string }) =>
    httpClient.post<KnowledgeDocumentOut>(`/projects/${projectId}/knowledge/documents`, body).then((r) => r.data),
  search: (projectId: number, q: string, top_k = 5) =>
    httpClient
      .get<KnowledgeSearchHit[] | { hits?: KnowledgeSearchHit[]; items?: KnowledgeSearchHit[] }>(
        `/projects/${projectId}/knowledge/search`,
        { params: { q, top_k } },
      )
      .then((r) => {
        if (Array.isArray(r.data)) return r.data;
        return r.data.hits ?? r.data.items ?? [];
      }),
};
