/**
 * 全平台统一 TanStack Query Key 工厂。
 * 所有页面与组件必须通过本工厂构造查询键，确保跨模块写入与项目切换时精准失效缓存。
 */
export const queryKeys = {
  auth: {
    me: ['auth', 'me'] as const,
  },
  dashboard: {
    projectSummary: (projectId: number) => ['project', projectId, 'overview-summary'] as const,
  },
  organizations: {
    all: ['organizations'] as const,
    list: (params?: Record<string, unknown>) => ['organizations', 'list', params ?? {}] as const,
    members: (orgId: number) => ['organizations', orgId, 'members'] as const,
  },
  projects: {
    all: ['projects'] as const,
    list: (params?: Record<string, unknown>) => ['projects', 'list', params ?? {}] as const,
    detail: (projectId: number) => ['projects', projectId] as const,
    members: (projectId: number) => ['projects', projectId, 'members'] as const,
    environments: (projectId: number) => ['projects', projectId, 'environments'] as const,
    credentials: (projectId: number) => ['projects', projectId, 'credentials'] as const,
    targets: (projectId: number) => ['projects', projectId, 'targets'] as const,
  },
  apiTesting: {
    collections: (projectId: number) => ['project', projectId, 'api-collections'] as const,
    collectionTree: (projectId: number) => ['project', projectId, 'api-collections-tree'] as const,
    uncategorizedCount: (projectId: number) => ['project', projectId, 'apis', 'uncategorized-count'] as const,
    apis: (projectId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'apis', params ?? {}] as const,
    debugHistories: (projectId: number) => ['project', projectId, 'api-debug-histories'] as const,
  },
  testManagement: {
    cases: (projectId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'test-cases', params ?? {}] as const,
    suites: (projectId: number) => ['project', projectId, 'test-suites'] as const,
    runs: (projectId: number) => ['project', projectId, 'test-runs'] as const,
    runResults: (projectId: number, runId: number) =>
      ['project', projectId, 'test-runs', runId, 'results'] as const,
  },
  scenarios: {
    list: (projectId: number) => ['project', projectId, 'scenarios'] as const,
  },
  pipelines: {
    list: (projectId: number) => ['project', projectId, 'pipelines'] as const,
    repos: (projectId: number) => ['project', projectId, 'git-repositories'] as const,
    jobs: (projectId: number) => ['project', projectId, 'jobs'] as const,
    artifacts: (projectId: number) => ['project', projectId, 'artifacts'] as const,
  },
  dataFactory: {
    pools: (projectId: number) => ['project', projectId, 'data-pools'] as const,
    templates: (projectId: number) => ['project', projectId, 'data-templates'] as const,
  },
  mocking: {
    rules: (projectId: number) => ['project', projectId, 'mock-rules'] as const,
    logs: (projectId: number) => ['project', projectId, 'mock-logs'] as const,
  },
  webTesting: {
    assets: (projectId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'web-assets', params ?? {}] as const,
    assetRuns: (projectId: number, assetId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'web-assets', assetId, 'runs', params ?? {}] as const,
    assetLinks: (projectId: number, assetId: number) =>
      ['project', projectId, 'web-assets', assetId, 'links'] as const,
    assetReferences: (projectId: number, assetId: number) =>
      ['project', projectId, 'web-assets', assetId, 'references'] as const,
    runs: (projectId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'web-testing-runs', params ?? {}] as const,
    pages: (projectId: number) => ['project', projectId, 'web-pages'] as const,
    authProfiles: (projectId: number) => ['project', projectId, 'web-auth-profiles'] as const,
  },
  securityTesting: {
    scans: (projectId: number) => ['project', projectId, 'security-scans'] as const,
    findings: (projectId: number) => ['project', projectId, 'security-findings'] as const,
  },
  defects: {
    list: (projectId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'defects', params ?? {}] as const,
    comments: (projectId: number, defectId: number) =>
      ['project', projectId, 'defects', defectId, 'comments'] as const,
    shares: (projectId: number) => ['project', projectId, 'defect-shares'] as const,
    publicShare: (token: string) => ['public', 'defect-share', token] as const,
  },
  reports: {
    list: (projectId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'reports', params ?? {}] as const,
    trend: (projectId: number) => ['project', projectId, 'reports-trend'] as const,
    publicReport: (token: string) => ['public', 'report', token] as const,
  },
  knowledge: {
    documents: (projectId: number) => ['project', projectId, 'knowledge-documents'] as const,
    search: (projectId: number, query: string) =>
      ['project', projectId, 'knowledge-search', query] as const,
  },
  knowledgeCenter: {
    all: (projectId: number) => ['project', projectId, 'knowledge-center'] as const,
    overview: (projectId: number, baseId?: number | null) =>
      ['project', projectId, 'knowledge-center', 'overview', baseId ?? 'all'] as const,
    catalog: (projectId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'knowledge-center', 'catalog', params ?? {}] as const,
    documentDetail: (projectId: number, documentId: number, version?: number) =>
      ['project', projectId, 'knowledge-center', 'document', documentId, version ?? 'current'] as const,
    sections: (projectId: number, documentId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'knowledge-center', 'sections', documentId, params ?? {}] as const,
    sectionDetail: (projectId: number, documentId: number, sectionId: number) =>
      ['project', projectId, 'knowledge-center', 'section', documentId, sectionId] as const,
    content: (projectId: number, documentId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'knowledge-center', 'content', documentId, params ?? {}] as const,
    chunkPage: (projectId: number, documentId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'knowledge-center', 'chunk-page', documentId, params ?? {}] as const,
    versionPage: (projectId: number, documentId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'knowledge-center', 'version-page', documentId, params ?? {}] as const,
    compare: (projectId: number, documentId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'knowledge-center', 'compare', documentId, params ?? {}] as const,
    evidence: (projectId: number, params: Record<string, unknown>) =>
      ['project', projectId, 'knowledge-center', 'evidence', params] as const,
    summaries: (projectId: number, params?: Record<string, unknown>) =>
      ['project', projectId, 'knowledge-center', 'summaries', params ?? {}] as const,
    summaryJob: (projectId: number, jobId: number) =>
      ['project', projectId, 'knowledge-center', 'summary-job', jobId] as const,
    relatedAssets: (projectId: number, documentId: number) =>
      ['project', projectId, 'knowledge-center', 'related-assets', documentId] as const,
  },
  agentWorkbench: {
    sessions: (projectId: number) => ['project', projectId, 'agent-sessions'] as const,
    messages: (projectId: number, sessionId: number) =>
      ['project', projectId, 'agent-sessions', sessionId, 'messages'] as const,
    approvals: (projectId: number) => ['project', projectId, 'agent-approvals'] as const,
  },
  admin: {
    users: (params?: Record<string, unknown>) => ['admin', 'users', params ?? {}] as const,
    apiTokens: ['admin', 'api-tokens'] as const,
    models: (orgId: number) => ['admin', 'models', orgId] as const,
    agents: (projectId: number) => ['admin', 'agents', projectId] as const,
    skills: (projectId: number) => ['admin', 'skills', projectId] as const,
    tools: (projectId: number) => ['admin', 'tools', projectId] as const,
    mcpServers: (projectId: number) => ['admin', 'mcp-servers', projectId] as const,
  },
};
