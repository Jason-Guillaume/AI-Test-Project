/**
 * 执行记录与代码自动化资产页：
 * - 「执行历史」统一查看用例直接运行、手工运行、流水线/代码导入与历史测试计划只读运行，复用 CaseRunDrawer；
 * - 「代码自动化资产」接入 JUnit/Allure 结果导入、独立测试身份管理与改名对账。
 */
import { useQuery } from '@tanstack/react-query';
import { Card, Table, Tabs, Tag } from 'antd';
import type { TablePaginationConfig } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { AutomationTestsPanel } from '@/domains/test-management/components/AutomationTestsPanel';
import { CaseRunDrawer } from '@/domains/test-management/components/CaseRunDrawer';
import { httpClient } from '@/shared/api/httpClient';
import type { Paginated, TestRunOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const RUN_TYPE_LABEL: Record<string, string> = {
  case_run: '用例运行',
  ci_import: '代码结果导入',
  scenario: '业务场景',
  api: '接口测试',
  web: 'Web UI',
  security: '安全扫描',
  local_pipeline: '本地流水线',
  manual: '手工测试',
  plan: '历史计划（只读）',
};

export function ExecutionRecordsPage() {
  const { projectId } = useWorkspace();
  const [searchParams, setSearchParams] = useSearchParams();
  const [page, setPage] = useState(1);
  const initialTab = searchParams.get('tab') === 'automation-assets' ? 'automation-assets' : 'runs';
  const [activeTab, setActiveTab] = useState<string>(initialTab);
  const [activeRunId, setActiveRunId] = useState<number | null>(() => {
    const rid = Number(searchParams.get('run_id'));
    return Number.isFinite(rid) && rid > 0 ? rid : null;
  });

  useEffect(() => {
    const tab = searchParams.get('tab');
    if (tab === 'automation-assets' || tab === 'runs') setActiveTab(tab);
    const rid = Number(searchParams.get('run_id'));
    if (Number.isFinite(rid) && rid > 0) setActiveRunId(rid);
  }, [searchParams]);

  const prevProjectId = useRef<number | null>(projectId);
  useEffect(() => {
    if (prevProjectId.current !== null && prevProjectId.current !== projectId) {
      setPage(1);
      setActiveRunId(null);
    }
    prevProjectId.current = projectId;
  }, [projectId]);

  const runs = useQuery({
    queryKey: ['project', projectId, 'execution-records', page],
    queryFn: () => httpClient.get<Paginated<TestRunOut>>(`/projects/${projectId}/test-runs`, {
      params: { page, page_size: 20 },
    }).then((res) => res.data),
    enabled: Boolean(projectId),
  });

  const pagination: TablePaginationConfig = {
    current: page,
    pageSize: 20,
    total: runs.data?.total,
    onChange: setPage,
    showSizeChanger: false,
    showTotal: (t) => `共 ${t} 条运行记录`,
  };

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="执行记录"
        subtitle="统一查看设计优先与代码优先的所有不可变执行历史、手工结果登记与代码自动化资产。"
        extra={<Link to="/workspace/reports">查看报告</Link>}
      />
      <Card size="small">
        <Tabs
          activeKey={activeTab}
          onChange={(nextKey) => {
            setActiveTab(nextKey);
            setSearchParams(nextKey === 'runs' ? {} : { tab: nextKey }, { replace: true });
          }}
          items={[
            {
              key: 'runs',
              label: `执行历史${runs.data ? ` (${runs.data.total})` : ''}`,
              children: runs.isError ? (
                <ErrorState error={runs.error} onRetry={runs.refetch} />
              ) : (
                <Table<TestRunOut>
                  rowKey="id"
                  size="small"
                  dataSource={runs.data?.items}
                  loading={runs.isFetching}
                  pagination={pagination}
                  scroll={{ x: 820 }}
                  locale={{ emptyText: '暂无测试运行，可在用例库直接发起运行或导入代码测试结果' }}
                  columns={[
                    {
                      title: '名称',
                      render: (_, run) => (
                        <button type="button" className="atp-text-button" onClick={() => setActiveRunId(run.id)}>
                          {run.name}
                        </button>
                      ),
                    },
                    {
                      title: '来源类型',
                      width: 130,
                      render: (_, run) => (
                        <Tag color={run.plan_id ? 'default' : 'blue'}>
                          {run.plan_id ? '历史计划（只读）' : (RUN_TYPE_LABEL[run.run_type] ?? run.run_type)}
                        </Tag>
                      ),
                    },
                    { title: '状态', width: 100, render: (_, run) => <StatusTag value={run.status} /> },
                    { title: '通过 / 总数', width: 110, render: (_, run) => `${run.passed_count} / ${run.total_count}` },
                    { title: '耗时', width: 90, render: (_, run) => formatDuration(run.duration_ms) },
                    { title: '创建时间', width: 165, render: (_, run) => formatDateTime(run.created_at) },
                  ]}
                />
              ),
            },
            {
              key: 'automation-assets',
              label: '代码自动化资产',
              children: <AutomationTestsPanel projectId={projectId} onOpenRun={setActiveRunId} />,
            },
          ]}
        />
      </Card>
      <CaseRunDrawer
        projectId={projectId}
        runId={activeRunId}
        onClose={() => setActiveRunId(null)}
        onRunChange={setActiveRunId}
      />
    </div>
  );
}
