/**
 * 用例库：目录树/执行集 + 服务端分页用例列表、跨页批量操作、共用新建/编辑抽屉、无计划直接运行与手工登记、多格式导入导出与 AI 草稿。
 */
import {
  ApiOutlined, DownloadOutlined, FolderAddOutlined, LinkOutlined, PlusOutlined, RobotOutlined, UploadOutlined,
} from '@ant-design/icons';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Space, Switch } from 'antd';
import { useEffect, useState } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { ApiAutoBindPreviewModal } from '@/domains/api-testing/components/ApiAutoBindPreviewModal';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { CaseLibrarySidebar } from '@/domains/test-management/components/CaseLibrarySidebar';
import { CaseRunDrawer } from '@/domains/test-management/components/CaseRunDrawer';
import { CaseRunPreviewModal } from '@/domains/test-management/components/CaseRunPreviewModal';
import { TestAssetCreateModal, type TestAssetCreateMode } from '@/domains/test-management/components/TestAssetCreateModal';
import { TestCaseDetailDrawer, type CaseCreateDefaults } from '@/domains/test-management/components/TestCaseDetailDrawer';
import { TestCaseExportModal } from '@/domains/test-management/components/TestCaseExportModal';
import { TestCaseImportModal } from '@/domains/test-management/components/TestCaseImportModal';
import { TestCaseTablePanel } from '@/domains/test-management/components/TestCaseTablePanel';
import { queryKeys } from '@/shared/api/queryKeys';
import type { TestCaseOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { usePageContext, useRegisterPageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function TestAssetsPage() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const routeNotice = (location.state as { notice?: string } | null)?.notice ?? null;
  const { projectId } = useWorkspace();
  const [createDefaults, setCreateDefaults] = useState<CaseCreateDefaults | null>(null);
  const [runSelection, setRunSelection] = useState<{ case_ids?: number[]; execution_set_id?: number; title: string } | null>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const { setPanelOpen } = usePageContext();

  const [selectedSuiteId, setSelectedSuiteId] = useState<number | undefined>(undefined);
  const [includeDescendants, setIncludeDescendants] = useState(true);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [sortBy, setSortBy] = useState('external_id');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('asc');
  const [keyword, setKeyword] = useState('');
  const [reviewFilter, setReviewFilter] = useState<string | undefined>(undefined);
  const [priorityFilter, setPriorityFilter] = useState<string | undefined>(undefined);
  const [caseTypeFilter, setCaseTypeFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [editingCase, setEditingCase] = useState<TestCaseOut | null>(null);
  const [createModal, setCreateModal] = useState<TestAssetCreateMode>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [autoBindOpen, setAutoBindOpen] = useState(false);

  // 来自需求/测试点页的“新建用例”或端到端追溯深链（?case_id=）
  useEffect(() => {
    const cid = Number(searchParams.get('case_id'));
    if (projectId && Number.isFinite(cid) && cid > 0) {
      void testManagementApi.getCase(projectId, cid).then((tc) => {
        setEditingCase(tc);
        setSearchParams({}, { replace: true });
      }).catch(() => undefined);
      return;
    }
    if (searchParams.get('create') !== '1') return;
    const num = (k: string) => (searchParams.get(k) ? Number(searchParams.get(k)) : undefined);
    setCreateDefaults({ requirement_id: num('requirement_id'), test_point_id: num('test_point_id'), title: searchParams.get('title') ?? undefined });
    setSearchParams({}, { replace: true });
  }, [projectId, searchParams, setSearchParams]);

  // 切换项目时清空跨页选中并重置分页
  useEffect(() => {
    setSelectedSuiteId(undefined);
    setSelectedIds([]);
    setPage(1);
    setRunId(null);
    setRunSelection(null);
  }, [projectId]);

  useRegisterPageContext(
    {
      resource_type: 'test_case',
      resource_ids: editingCase ? [editingCase.id] : [],
      selected_resource_ids: selectedIds,
      resource_revision: editingCase?.version ?? null,
      allowed_actions: ['read', 'propose_draft'],
      summary: selectedIds.length > 0 ? `已选中 ${selectedIds.length} 条测试用例` : '测试用例目录与列表',
    },
    [editingCase?.id, editingCase?.version, selectedIds],
  );

  const suitesQuery = useQuery({
    queryKey: queryKeys.testManagement.suites(projectId ?? 0),
    queryFn: () => testManagementApi.listSuites(projectId!),
    enabled: Boolean(projectId),
  });

  const suiteTreeQuery = useQuery({
    queryKey: ['project', projectId ?? 0, 'test-suites-tree'],
    queryFn: () => testManagementApi.listSuitesTree(projectId!),
    enabled: Boolean(projectId),
  });

  // 全项目总用例数：独立于当前目录与筛选条件，确保左侧「全部用例 (N)」不随点击子目录变动
  const totalCasesQuery = useQuery({
    queryKey: ['project', projectId ?? 0, 'test-cases', 'total'],
    queryFn: () => testManagementApi.listCases(projectId!, { page: 1, page_size: 1 }),
    enabled: Boolean(projectId),
  });

  const casesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId ?? 0, {
      page, pageSize, sortBy, sortOrder, suite_id: selectedSuiteId, include_descendants: includeDescendants,
      keyword, review_status: reviewFilter, priority: priorityFilter, case_type: caseTypeFilter,
    }),
    queryFn: () =>
      testManagementApi.listCases(projectId!, {
        page, page_size: pageSize, suite_id: selectedSuiteId, include_descendants: includeDescendants,
        keyword: keyword || undefined, review_status: reviewFilter, priority: priorityFilter,
        case_type: caseTypeFilter, sort_by: sortBy, sort_order: sortOrder,
      }),
    enabled: Boolean(projectId),
    placeholderData: keepPreviousData,
  });

  const aiAnalyzeUrl =
    selectedIds.length > 0
      ? `/workspace/ai/workbench?context_type=test_case&context_ids=${selectedIds.join(',')}&recursive=0`
      : `/workspace/ai/workbench?context_type=test_case&recursive=${includeDescendants ? 1 : 0}`;

  // 仅当真实数据就绪且删减导致当前页超出总页数时才回退，避免翻页加载中误弹回第 1 页
  useEffect(() => {
    if (casesQuery.data === undefined || casesQuery.isPlaceholderData) return;
    const maxPage = Math.max(1, Math.ceil(casesQuery.data.total / pageSize));
    if (page > maxPage) setPage(maxPage);
  }, [casesQuery.data, casesQuery.isPlaceholderData, page, pageSize]);

  if (!projectId) return <ProjectRequiredState />;
  if (casesQuery.isPending && !casesQuery.data) return <LoadingState tip="正在加载测试资产..." />;
  if (casesQuery.isError && !casesQuery.data) return <ErrorState error={casesQuery.error} onRetry={casesQuery.refetch} />;

  const pageData = casesQuery.data ?? { items: [], total: 0 };
  const hasFilter = Boolean(selectedSuiteId || keyword || reviewFilter || priorityFilter || caseTypeFilter);
  const totalAllCases = totalCasesQuery.data?.total ?? (hasFilter ? 0 : pageData.total);
  const bindScopeLabel = selectedIds.length > 0 ? `已选 ${selectedIds.length} 条用例` : selectedSuiteId ? '当前目录用例' : '全项目用例';

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="测试用例库"
        subtitle="目录归类用例，执行集复用选择；可直接运行所选用例或执行集并登记手工结果，无需测试计划。"
        extra={
          <Space size={8} wrap>
            {selectedSuiteId ? (
              <Space size={4}>
                <span className="atp-muted">含子目录</span>
                <Switch size="small" checked={includeDescendants} onChange={(checked) => { setIncludeDescendants(checked); setPage(1); }} />
              </Space>
            ) : null}
            <Button icon={<LinkOutlined />} onClick={() => navigate('/workspace/requirements')}>需求与测试点</Button>
            <Button icon={<FolderAddOutlined />} onClick={() => setCreateModal('suite')}>新建目录</Button>
            <Button icon={<RobotOutlined />} onClick={() => setPanelOpen(true)}>
              AI 协作{selectedIds.length > 0 ? ` (${selectedIds.length})` : ''}
            </Button>
            <Button icon={<RobotOutlined />} onClick={() => navigate(aiAnalyzeUrl)}>
              用 AI 分析{selectedIds.length > 0 ? ` (${selectedIds.length})` : ''}
            </Button>
            <Button onClick={() => setCreateModal('ai')}>AI 生成草稿</Button>
            <Button icon={<ApiOutlined />} onClick={() => setAutoBindOpen(true)}>自动匹配接口</Button>
            <Button icon={<UploadOutlined />} onClick={() => setImportOpen(true)}>导入用例</Button>
            <Button icon={<DownloadOutlined />} onClick={() => setExportOpen(true)}>导出用例</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateDefaults({ suite_id: selectedSuiteId })}>新建用例</Button>
          </Space>
        }
      />

      {routeNotice ? <Alert type="info" showIcon closable message={routeNotice} /> : null}
      <SplitWorkspace sizes={[23, 77]} minimums={[16, 55]} label="调整测试资产目录宽度">
        <CaseLibrarySidebar
          projectId={projectId}
          tree={suiteTreeQuery.data ?? []}
          treeVersion={suiteTreeQuery.dataUpdatedAt}
          suites={suitesQuery.data ?? []}
          totalCases={totalAllCases}
          selectedSuiteId={selectedSuiteId}
          selectedCaseIds={selectedIds}
          onSelectSuite={(sid) => { setSelectedSuiteId(sid); setPage(1); }}
          onRunSet={(set) => setRunSelection({ execution_set_id: set.id, title: `运行执行集：${set.name}` })}
        />

        <TestCaseTablePanel
          projectId={projectId}
          items={pageData.items}
          total={pageData.total}
          page={page}
          pageSize={pageSize}
          sortBy={sortBy}
          sortOrder={sortOrder}
          loading={casesQuery.isFetching}
          suites={suitesQuery.data ?? []}
          reviewFilter={reviewFilter}
          priorityFilter={priorityFilter}
          caseTypeFilter={caseTypeFilter}
          selectedIds={selectedIds}
          onPageChange={(nextPage, nextSize) => { setPage(nextSize !== pageSize ? 1 : nextPage); setPageSize(nextSize); }}
          onSortChange={(nextSortBy, nextSortOrder) => { setSortBy(nextSortBy); setSortOrder(nextSortOrder); setPage(1); }}
          onKeywordChange={(val) => { setKeyword(val); setPage(1); }}
          onReviewFilterChange={(val) => { setReviewFilter(val); setPage(1); }}
          onPriorityFilterChange={(val) => { setPriorityFilter(val); setPage(1); }}
          onCaseTypeFilterChange={(val) => { setCaseTypeFilter(val); setPage(1); }}
          onSelectedIdsChange={setSelectedIds}
          onEditCase={setEditingCase}
          onRunSelected={() => setRunSelection({ case_ids: selectedIds, title: `运行所选 ${selectedIds.length} 条用例` })}
        />
      </SplitWorkspace>

      <TestAssetCreateModal projectId={projectId} selectedSuiteId={selectedSuiteId} mode={createModal} onClose={() => setCreateModal(null)} />
      <TestCaseDetailDrawer
        projectId={projectId} testCase={editingCase} createDefaults={createDefaults} suites={suitesQuery.data ?? []}
        onClose={() => { setEditingCase(null); setCreateDefaults(null); }} onOpenRun={setRunId}
      />
      <CaseRunPreviewModal projectId={projectId} selection={runSelection} title={runSelection?.title} onClose={() => setRunSelection(null)} onStarted={setRunId} />
      <CaseRunDrawer projectId={projectId} runId={runId} onClose={() => setRunId(null)} onRunChange={setRunId} />
      <TestCaseImportModal projectId={projectId} open={importOpen} suites={suitesQuery.data ?? []} defaultSuiteId={selectedSuiteId} onClose={() => setImportOpen(false)} />
      <TestCaseExportModal
        projectId={projectId} open={exportOpen} selectedIds={selectedIds} selectedSuiteId={selectedSuiteId}
        includeDescendants={includeDescendants} keyword={keyword} reviewFilter={reviewFilter}
        priorityFilter={priorityFilter} caseTypeFilter={caseTypeFilter} onClose={() => setExportOpen(false)}
      />
      <ApiAutoBindPreviewModal
        projectId={projectId}
        open={autoBindOpen}
        scope={{
          case_ids: selectedIds.length > 0 ? selectedIds : undefined,
          suite_id: selectedIds.length === 0 ? selectedSuiteId : undefined,
          include_descendants: includeDescendants,
          titleLabel: bindScopeLabel,
        }}
        onClose={() => setAutoBindOpen(false)}
        onApplied={() => void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] })}
      />
    </div>
  );
}
