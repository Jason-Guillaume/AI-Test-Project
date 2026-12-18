/**
 * 知识中心（Knowledge Center）API 客户端。
 * 严格对齐 OpenAPI 生成类型，覆盖概览、目录、阅读投影、原文分页、证据解析、摘要与 SuperAgent 交接。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';
import type { KnowledgeBaseOut, KnowledgeModelOptionOut } from '@/domains/knowledge/api/knowledgeApi';
import type {
  AgentHandoffPreviewRequest,
  AgentHandoffPreviewResponse,
  CatalogPageOut,
  ChunkPageOut,
  DocumentContentPageOut,
  DocumentDetailOut,
  EvidenceResolveOut,
  KnowledgeOverviewOut,
  KnowledgeSummaryOut,
  RelatedAssetsResponse,
  SectionDetailOut,
  SectionPageOut,
  SummaryJobContinueRequest,
  SummaryJobCreateRequest,
  SummaryJobOut,
  SummaryJobPreviewOut,
  SummaryJobPreviewRequest,
  SummaryListOut,
  SummaryReviewRequest,
  VersionCompareOut,
  VersionPageOut,
} from '@/domains/knowledge/api/knowledgeCenterTypes';

export type * from '@/domains/knowledge/api/knowledgeCenterTypes';

export interface CatalogQueryParams {
  knowledge_base_id?: number;
  q?: string;
  category?: string;
  source_type?: string;
  parse_status?: string;
  summary_status?: string;
  review_status?: string;
  page?: number;
  page_size?: number;
}

export const knowledgeCenterApi = {
  getOverview: (projectId: number, baseId?: number) =>
    httpClient
      .get<KnowledgeOverviewOut>(`/projects/${projectId}/knowledge/overview`, {
        params: baseId ? { knowledge_base_id: baseId } : undefined,
      })
      .then((r) => r.data),

  listCatalog: (projectId: number, params: CatalogQueryParams = {}) =>
    httpClient
      .get<CatalogPageOut>(`/projects/${projectId}/knowledge/catalog`, { params })
      .then((r) => r.data),

  getDocumentDetail: (projectId: number, documentId: number, version?: number) =>
    httpClient
      .get<DocumentDetailOut>(`/projects/${projectId}/knowledge/documents/${documentId}`, {
        params: version ? { version } : undefined,
      })
      .then((r) => r.data),

  listSections: (
    projectId: number,
    documentId: number,
    params: { version?: number; parent_section_id?: number | null; page?: number; page_size?: number } = {},
  ) =>
    httpClient
      .get<SectionPageOut>(`/projects/${projectId}/knowledge/documents/${documentId}/sections`, { params })
      .then((r) => r.data),

  getDocumentContent: (
    projectId: number,
    documentId: number,
    params: { version?: number; section_id?: number; page?: number; page_size?: number; max_bytes?: number; cursor?: string } = {},
  ) =>
    httpClient
      .get<DocumentContentPageOut>(`/projects/${projectId}/knowledge/documents/${documentId}/content`, { params })
      .then((r) => r.data),

  getSectionDetail: (projectId: number, documentId: number, sectionId: number) =>
    httpClient
      .get<SectionDetailOut>(`/projects/${projectId}/knowledge/documents/${documentId}/sections/${sectionId}`)
      .then((r) => r.data),

  getChunkPage: (
    projectId: number,
    documentId: number,
    params: { page?: number; page_size?: number } = {},
  ) =>
    httpClient
      .get<ChunkPageOut>(`/projects/${projectId}/knowledge/documents/${documentId}/chunk-page`, { params })
      .then((r) => r.data),

  getVersionPage: (
    projectId: number,
    documentId: number,
    params: { page?: number; page_size?: number } = {},
  ) =>
    httpClient
      .get<VersionPageOut>(`/projects/${projectId}/knowledge/documents/${documentId}/version-page`, { params })
      .then((r) => r.data),

  compareVersions: (
    projectId: number,
    documentId: number,
    params: { from_version: number; to_version: number; max_lines?: number },
  ) =>
    httpClient
      .get<VersionCompareOut>(`/projects/${projectId}/knowledge/documents/${documentId}/compare`, { params })
      .then((r) => r.data),

  resolveEvidence: (
    projectId: number,
    params: {
      document_id: number;
      document_version: number;
      section_id: number;
      block_id: string;
      start_offset?: number | null;
      end_offset?: number | null;
      excerpt_hash?: string | null;
    },
  ) =>
    httpClient
      .get<EvidenceResolveOut>(`/projects/${projectId}/knowledge/evidence/resolve`, { params })
      .then((r) => r.data),

  listSummaries: (
    projectId: number,
    params: {
      scope_type?: string;
      document_id?: number;
      section_id?: number;
      knowledge_base_id?: number;
      page?: number;
      page_size?: number;
    } = {},
  ) =>
    httpClient
      .get<SummaryListOut>(`/projects/${projectId}/knowledge/summaries`, { params })
      .then((r) => r.data),

  previewSummaryJob: (projectId: number, body: Partial<SummaryJobPreviewRequest> & { scope_type: SummaryJobPreviewRequest['scope_type'] }) =>
    httpClient
      .post<SummaryJobPreviewOut>(`/projects/${projectId}/knowledge/summary-jobs/preview`, {
        max_batch_documents: 20,
        ...body,
      })
      .then((r) => r.data),

  createSummaryJob: (projectId: number, body: Partial<SummaryJobCreateRequest> & { scope_type: SummaryJobCreateRequest['scope_type'] }) =>
    httpClient
      .post<SummaryJobOut>(`/projects/${projectId}/knowledge/summary-jobs`, {
        max_batch_documents: 20,
        force_regenerate: false,
        allow_extractive_fallback: true,
        ...body,
      })
      .then((r) => r.data),

  getSummaryJob: (projectId: number, jobId: number) =>
    httpClient
      .get<SummaryJobOut>(`/projects/${projectId}/knowledge/summary-jobs/${jobId}`)
      .then((r) => r.data),

  cancelSummaryJob: (projectId: number, jobId: number) =>
    httpClient
      .post<SummaryJobOut>(`/projects/${projectId}/knowledge/summary-jobs/${jobId}/cancel`)
      .then((r) => r.data),

  retrySummaryJob: (projectId: number, jobId: number) =>
    httpClient
      .post<SummaryJobOut>(`/projects/${projectId}/knowledge/summary-jobs/${jobId}/retry`)
      .then((r) => r.data),

  continueSummaryJob: (projectId: number, jobId: number, body: Partial<SummaryJobContinueRequest> = {}) =>
    httpClient
      .post<SummaryJobOut>(`/projects/${projectId}/knowledge/summary-jobs/${jobId}/continue`, body)
      .then((r) => r.data),

  reviewSummary: (projectId: number, summaryId: number, body: SummaryReviewRequest) =>
    httpClient
      .post<KnowledgeSummaryOut>(`/projects/${projectId}/knowledge/summaries/${summaryId}/review`, body)
      .then((r) => r.data),

  listRelatedAssets: (projectId: number, documentId: number) =>
    httpClient
      .get<RelatedAssetsResponse>(`/projects/${projectId}/knowledge/documents/${documentId}/related-assets`)
      .then((r) => r.data),

  previewHandoff: (projectId: number, body: Partial<AgentHandoffPreviewRequest> & { action_key: AgentHandoffPreviewRequest['action_key'] }) =>
    httpClient
      .post<AgentHandoffPreviewResponse>(`/projects/${projectId}/knowledge/handoff/preview`, {
        user_note: '',
        ...body,
      })
      .then((r) => r.data),

  listChatModels: (projectId: number) =>
    httpClient
      .get<KnowledgeModelOptionOut[]>(`/projects/${projectId}/knowledge/models`, {
        params: { model_kind: 'chat' },
      })
      .then((r) => r.data),

  patchBaseWithSummary: (projectId: number, kbId: number, body: Schemas['KnowledgeBaseUpdate']) =>
    httpClient
      .patch<KnowledgeBaseOut>(`/projects/${projectId}/knowledge/bases/${kbId}`, body)
      .then((r) => r.data),
};
