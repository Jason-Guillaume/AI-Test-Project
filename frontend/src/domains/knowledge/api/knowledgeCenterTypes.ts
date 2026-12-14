/**
 * 知识中心（Knowledge Center）前端强类型契约别名。
 * 全部 REST DTO 直接基于 OpenAPI 生成的 Schemas 导出，严禁与后端契约漂移。
 */
import type { Schemas } from '@/shared/api/types';

export type SummaryGenerationStatus =
  | 'not_generated' | 'queued' | 'running' | 'ready' | 'partial' | 'failed' | 'cancelled' | 'stale';
export type SummaryReviewStatus = 'not_reviewed' | 'approved' | 'rejected';
export type SummaryScopeType = 'section' | 'document' | 'topic' | 'base';

export type KnowledgeOverviewOut = Schemas['KnowledgeOverviewOut'];
export type TopicCardOut = Schemas['TopicCardOut'];
export type RecentUpdateOut = Schemas['RecentUpdateOut'];
export type HealthActionItemOut = Schemas['HealthActionItemOut'];
export type SummaryStatusBriefOut = Schemas['SummaryStatusBriefOut'];

export type CatalogPageOut = Schemas['CatalogPageOut'];
export type CatalogDocumentItemOut = Schemas['CatalogDocumentItemOut'];
export type DocumentDetailOut = Schemas['DocumentDetailOut'];

export type SectionPageOut = Schemas['SectionPageOut'];
export type SectionNodeOut = Schemas['SectionNodeOut'];
export type DocumentContentPageOut = Schemas['DocumentContentPageOut'];
export type DocumentContentBlockOut = Schemas['DocumentContentBlockOut'];
export type SectionDetailOut = Schemas['SectionDetailOut'];
export type ReaderBlockOut = Schemas['ReaderBlockOut'];

export type ChunkPageOut = Schemas['ChunkPageOut'];
export type ChunkPageItemOut = Schemas['ChunkPageItemOut'];
export type VersionPageOut = Schemas['VersionPageOut'];
export type VersionPageItemOut = Schemas['VersionPageItemOut'];
export type VersionCompareOut = Schemas['VersionCompareOut'];
export type EvidenceResolveOut = Schemas['EvidenceResolveOut'];

export type SummaryListOut = Schemas['SummaryListOut'];
export type KnowledgeSummaryOut = Schemas['KnowledgeSummaryOut'];
export type SummaryJobPreviewRequest = Schemas['SummaryJobPreviewRequest'];
export type SummaryJobPreviewOut = Schemas['SummaryJobPreviewOut'];
export type SummaryJobCreateRequest = Schemas['SummaryJobCreateRequest'];
export type SummaryJobContinueRequest = Schemas['SummaryJobContinueRequest'];
export type SummaryJobOut = Schemas['SummaryJobOut'];
export type SummaryReviewRequest = Schemas['SummaryReviewRequest'];

export type RelatedAssetsResponse = Schemas['RelatedAssetsResponse'];
export type RelatedAssetItem = Schemas['RelatedAssetItem'];
export type AgentHandoffPreviewRequest = Schemas['AgentHandoffPreviewRequest'];
export type AgentHandoffPreviewResponse = Schemas['AgentHandoffPreviewResponse'];
export type HandoffActionKey = AgentHandoffPreviewRequest['action_key'];
export type HandoffContextRef = Schemas['HandoffContextRef'];

export interface EvidenceAnchor {
  evidence_id: string;
  document_id: number;
  document_version: number;
  content_hash?: string;
  projection_revision?: string;
  section_id?: number | null;
  block_id: string;
  start_offset?: number | null;
  end_offset?: number | null;
  coord_system?: string;
  page_number?: number | null;
  excerpt_hash?: string;
  excerpt?: string;
  chunk_ids?: number[];
}

export interface SummaryTestSuggestion {
  kind?: 'inference' | string;
  title: string;
  rationale?: string;
  evidence_ids?: string[];
}

export interface SummaryPayload {
  abstract?: string;
  source_facts?: string[];
  source_rules?: string[];
  source_constraints?: string[];
  terms?: Array<string | { term: string; definition?: string }>;
  stated_flows?: string[];
  test_suggestions?: SummaryTestSuggestion[];
  unknowns?: string[];
  limitations?: string[];
  coverage?: { processed?: number; total?: number; note?: string };
  is_extractive_fallback?: boolean;
  evidence_anchors?: EvidenceAnchor[];
}

export function parseSummaryPayload(raw?: Record<string, unknown> | null): SummaryPayload {
  if (!raw || typeof raw !== 'object') return {};
  return raw as unknown as SummaryPayload;
}
