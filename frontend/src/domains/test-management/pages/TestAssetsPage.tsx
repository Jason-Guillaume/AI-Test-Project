/**
 * 测试资产管理页面：真实父子层级套件树 + 服务端分页用例列表、跨页批量操作、多格式导入导出与 AI 草稿生成闭环。
 */
import {
  DownloadOutlined,
  FolderAddOutlined,
  LinkOutlined,
  PlusOutlined,
  RobotOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Space, Tree } from 'antd';
import type { DataNode } from 'antd/es/tree';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import {
  TestAssetCreateModal,
  type TestAssetCreateMode,
} from '@/domains/test-management/components/TestAssetCreateModal';
import { TestCaseDetailDrawer } from '@/domains/test-management/components/TestCaseDetailDrawer';
import { TestCaseExportModal } from '@/domains/test-management/components/TestCaseExportModal';
import { TestCaseImportModal } from '@/domains/test-management/components/TestCaseImportModal';
import { TestCaseTablePanel } from '@/domains/test-management/components/TestCaseTablePanel';
import { queryKeys } from '@/shared/api/queryKeys';
import type { Schemas, TestCaseOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { usePageContext, useRegisterPageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

function buildSuiteTreeNodes(nodes: Schemas['TestSuiteTreeNode'][]): DataNode[] {
  return nodes.map((node) => ({
    key: String(node.id),
    title: `${node.name} (${node.case_count ?? 0})`,
    children: buildSuiteTreeNodes(node.children ?? []),
  }));
}

export function TestAssetsPage() {
  const navigate = useNavigate();
  const { projectId } = useWorkspace();
  const { setPanelOpen } = usePageContext();

  const [selectedSuiteId, setSelectedSuiteId] = useState<number | undefined>(undefined);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [sortBy, setSortBy] = useState('sort_order');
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

  // 切换项目时清空跨页选中并重置分页
  useEffect(() => {
    setSelectedSuiteId(undefined);
    setSelectedIds([]);
    setPage(1);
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

  const casesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId ?? 0, {
      page,
      pageSize,
      sortBy,
      sortOrder,
      suite_id: selectedSuiteId,
      keyword,
      review_status: reviewFilter,
      priority: priorityFilter,
      case_type: caseTypeFilter,
    }),
    queryFn: () =>
      testManagementApi.listCases(projectId!, {
        page,
        page_size: pageSize,
        suite_id: selectedSuiteId,
        include_descendants: true,
        keyword: keyword || undefined,
        review_status: reviewFilter,
        priority: priorityFilter,
        case_type: caseTypeFilter,
        sort_by: sortBy,
        sort_order: sortOrder,
      }),
    enabled: Boolean(projectId),
  });

  // 删减导致当前页超出总页数时自动回退
  useEffect(() => {
    const total = casesQuery.data?.total ?? 0;
    const maxPage = Math.max(1, Math.ceil(total / pageSize));
    if (page > maxPage) setPage(maxPage);
  }, [casesQuery.data?.total, page, pageSize]);

  const treeData = useMemo<DataNode[]>(() => {
    const children = buildSuiteTreeNodes(suiteTreeQuery.data ?? []);
    return [{ title: `全部测试资产 (${casesQuery.data?.total ?? 0})`, key: 'all', children }];
  }, [suiteTreeQuery.data, casesQuery.data?.total]);

  if (!projectId) return <ProjectRequiredState />;
  if (casesQuery.isPending) return <LoadingState tip="正在加载测试资产..." />;
  if (casesQuery.isError) return <ErrorState error={casesQuery.error} onRetry={casesQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="测试资产"
        subtitle="支持嵌套套件目录、服务端分页与多维筛选、无损导入导出及版本修订审核。"
        extra={
          <Space size={8} wrap>
            <Button icon={<LinkOutlined />} onClick={() => navigate('/workspace/requirements')}>
              需求与测试点
            </Button>
            <Button icon={<FolderAddOutlined />} onClick={() => setCreateModal('suite')}>
              新建套件
            </Button>
            <Button icon={<RobotOutlined />} onClick={() => setPanelOpen(true)}>
              AI 协作{selectedIds.length > 0 ? ` (${selectedIds.length})` : ''}
            </Button>
            <Button onClick={() => setCreateModal('ai')}>AI 生成草稿</Button>
            <Button icon={<UploadOutlined />} onClick={() => setImportOpen(true)}>
              导入用例
            </Button>
            <Button icon={<DownloadOutlined />} onClick={() => setExportOpen(true)}>
              导出用例
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateModal('case')}>
              新建用例
            </Button>
          </Space>
        }
      />

      <SplitWorkspace sizes={[23, 77]} minimums={[16, 55]} label="调整测试资产目录宽度">
        <Card size="small" title="测试套件目录（层级）">
          <Tree
            defaultExpandAll
            key={suiteTreeQuery.dataUpdatedAt}
            selectedKeys={[selectedSuiteId ? String(selectedSuiteId) : 'all']}
            treeData={treeData}
            onSelect={(keys) => {
              const key = String(keys[0] ?? 'all');
              setSelectedSuiteId(key === 'all' ? undefined : Number(key));
              setPage(1);
            }}
          />
        </Card>

        <TestCaseTablePanel
          projectId={projectId}
          items={casesQuery.data.items}
          total={casesQuery.data.total}
          page={page}
          pageSize={pageSize}
          loading={casesQuery.isFetching}
          suites={suitesQuery.data ?? []}
          reviewFilter={reviewFilter}
          priorityFilter={priorityFilter}
          caseTypeFilter={caseTypeFilter}
          selectedIds={selectedIds}
          onPageChange={(nextPage, nextSize) => {
            setPage(nextSize !== pageSize ? 1 : nextPage);
            setPageSize(nextSize);
          }}
          onSortChange={(nextSortBy, nextSortOrder) => {
            setSortBy(nextSortBy);
            setSortOrder(nextSortOrder);
            setPage(1);
          }}
          onKeywordChange={(val) => {
            setKeyword(val);
            setPage(1);
          }}
          onReviewFilterChange={(val) => {
            setReviewFilter(val);
            setPage(1);
          }}
          onPriorityFilterChange={(val) => {
            setPriorityFilter(val);
            setPage(1);
          }}
          onCaseTypeFilterChange={(val) => {
            setCaseTypeFilter(val);
            setPage(1);
          }}
          onSelectedIdsChange={setSelectedIds}
          onEditCase={setEditingCase}
        />
      </SplitWorkspace>

      <TestAssetCreateModal
        projectId={projectId}
        selectedSuiteId={selectedSuiteId}
        mode={createModal}
        onClose={() => setCreateModal(null)}
      />

      <TestCaseDetailDrawer
        projectId={projectId}
        testCase={editingCase}
        suites={suitesQuery.data ?? []}
        onClose={() => setEditingCase(null)}
      />

      <TestCaseImportModal
        projectId={projectId}
        open={importOpen}
        suites={suitesQuery.data ?? []}
        defaultSuiteId={selectedSuiteId}
        onClose={() => setImportOpen(false)}
      />

      <TestCaseExportModal
        projectId={projectId}
        open={exportOpen}
        selectedIds={selectedIds}
        selectedSuiteId={selectedSuiteId}
        keyword={keyword}
        reviewFilter={reviewFilter}
        priorityFilter={priorityFilter}
        caseTypeFilter={caseTypeFilter}
        onClose={() => setExportOpen(false)}
      />
    </div>
  );
}
