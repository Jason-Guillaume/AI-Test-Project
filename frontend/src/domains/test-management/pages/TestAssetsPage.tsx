/**
 * 测试资产管理页面：左侧套件树形目录 + 右侧测试用例列表、批量操作、Excel 导入导出与 AI 草稿生成闭环。
 */
import {
  DownloadOutlined,
  FolderAddOutlined,
  PlusOutlined,
  RobotOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Space, Tabs, Tree, Upload } from 'antd';
import { useMemo, useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import {
  TestAssetCreateModal,
  type TestAssetCreateMode,
} from '@/domains/test-management/components/TestAssetCreateModal';
import { TestRequirementsPanel } from '../components/TestRequirementsPanel';
import { TestCaseDetailDrawer } from '@/domains/test-management/components/TestCaseDetailDrawer';
import { TestCaseTablePanel } from '@/domains/test-management/components/TestCaseTablePanel';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { TestCaseOut } from '@/shared/api/types';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { usePageContext, useRegisterPageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function TestAssetsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const { setPanelOpen } = usePageContext();

  const [selectedSuiteId, setSelectedSuiteId] = useState<number | undefined>(undefined);
  const [keyword, setKeyword] = useState('');
  const [reviewFilter, setReviewFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [editingCase, setEditingCase] = useState<TestCaseOut | null>(null);
  const [createModal, setCreateModal] = useState<TestAssetCreateMode>(null);

  useRegisterPageContext(
    {
      resource_type: 'test_case',
      resource_ids: editingCase ? [editingCase.id] : [],
      selected_resource_ids: selectedIds,
      resource_revision: editingCase?.version ?? null,
      allowed_actions: ['read', 'propose_draft'],
      summary: selectedIds.length > 0
        ? `已选中 ${selectedIds.length} 条测试用例（可发起缺口分析与纠偏）`
        : '测试用例目录与列表',
    },
    [editingCase?.id, editingCase?.version, selectedIds],
  );

  const suitesQuery = useQuery({
    queryKey: queryKeys.testManagement.suites(projectId ?? 0),
    queryFn: () => testManagementApi.listSuites(projectId!),
    enabled: Boolean(projectId),
  });

  const casesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId ?? 0, {
      suite_id: selectedSuiteId,
      keyword,
      review_status: reviewFilter,
    }),
    queryFn: () =>
      testManagementApi.listCases(projectId!, {
        page: 1,
        page_size: 100,
        suite_id: selectedSuiteId,
        keyword: keyword || undefined,
        review_status: reviewFilter,
      }),
    enabled: Boolean(projectId),
  });

  const treeData = useMemo(() => {
    const suites = suitesQuery.data ?? [];
    return [
      {
        title: '全部测试资产',
        key: 'all',
        children: suites.map((s) => ({
          title: `${s.name} (${s.execution_mode})`,
          key: String(s.id),
        })),
      },
    ];
  }, [suitesQuery.data]);

  if (!projectId) return <ProjectRequiredState />;
  if (casesQuery.isPending) return <LoadingState tip="正在加载测试资产..." />;
  if (casesQuery.isError) return <ErrorState error={casesQuery.error} onRetry={casesQuery.refetch} />;

  const handleExport = async () => {
    try {
      const blob = await testManagementApi.exportCasesExcel(projectId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `test-cases-project-${projectId}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      message.error(getErrorMessage(e, '导出失败'));
    }
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="测试资产"
        subtitle="浏览套件和用例，编辑测试步骤并跟进审核状态。"
        extra={
          <Space size={8} wrap>
            <Button icon={<FolderAddOutlined />} onClick={() => setCreateModal('suite')}>
              新建套件
            </Button>
            <Button icon={<RobotOutlined />} onClick={() => setPanelOpen(true)}>
              AI 协作{selectedIds.length > 0 ? ` (${selectedIds.length})` : ''}
            </Button>
            <Button onClick={() => setCreateModal('ai')}>
              AI 生成草稿
            </Button>
            <Upload
              showUploadList={false}
              accept=".xlsx,.xls"
              beforeUpload={(file) => {
                void testManagementApi
                  .importCasesExcel(projectId, file)
                  .then(() => {
                    message.success('Excel 导入成功');
                    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
                  })
                  .catch((e) => message.error(getErrorMessage(e, '导入失败')));
                return false;
              }}
            >
              <Button icon={<UploadOutlined />}>导入 Excel</Button>
            </Upload>
            <Button icon={<DownloadOutlined />} onClick={() => void handleExport()}>
              导出 Excel
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateModal('case')}>
              新建用例
            </Button>
          </Space>
        }
      />

      <Tabs
        items={[
          { key: 'cases', label: '测试用例', children: (
              <SplitWorkspace sizes={[23, 77]} minimums={[16, 55]} label="调整测试资产目录宽度">
                <Card size="small" title="测试套件目录">
                  <Tree
                    defaultExpandAll
                    selectedKeys={[selectedSuiteId ? String(selectedSuiteId) : 'all']}
                    treeData={treeData}
                    onSelect={(keys) => {
                      const key = String(keys[0] ?? 'all');
                      setSelectedSuiteId(key === 'all' ? undefined : Number(key));
                    }}
                  />
                </Card>

                <TestCaseTablePanel
                  projectId={projectId}
                  items={casesQuery.data.items}
                  loading={casesQuery.isFetching}
                  reviewFilter={reviewFilter}
                  selectedIds={selectedIds}
                  onKeywordChange={setKeyword}
                  onReviewFilterChange={setReviewFilter}
                  onSelectedIdsChange={setSelectedIds}
                  onEditCase={setEditingCase}
                />
              </SplitWorkspace>
          ) },
          { key: 'requirements', label: '测试需求与测试点', children: <TestRequirementsPanel projectId={projectId} /> },
        ]}
      />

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
    </div>
  );
}
