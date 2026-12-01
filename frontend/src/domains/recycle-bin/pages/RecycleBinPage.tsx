/**
 * 项目回收站页面：集中展示当前选中项目的已归档测试用例与已软删除缺陷，并提供二次确认恢复流程。
 * 项目归档与恢复统一归属系统管理后台「项目管理」，不在工作台回收站中承担。
 */
import { UndoOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Popconfirm, Table, Tabs, Tag } from 'antd';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function RecycleBinPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const archivedCasesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId ?? 0, { include_archived: true }),
    queryFn: () => testManagementApi.listCases(projectId!, { page: 1, page_size: 100, include_archived: true }),
    enabled: Boolean(projectId),
    select: (data) => data.items.filter((c) => Boolean(c.archived_at)),
  });

  const deletedDefectsQuery = useQuery({
    queryKey: queryKeys.defects.list(projectId ?? 0, { include_deleted: true }),
    queryFn: () => defectsApi.list(projectId!, { page: 1, page_size: 100, include_deleted: true }),
    enabled: Boolean(projectId),
    select: (data) =>
      data.items.filter((d) => Boolean((d as unknown as { deleted_at?: string | null }).deleted_at)),
  });

  const restoreCase = useMutation({
    mutationFn: (caseId: number) => testManagementApi.restoreCase(projectId!, caseId),
    onSuccess: () => {
      message.success('测试用例已恢复');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const restoreDefect = useMutation({
    mutationFn: (defectId: number) => defectsApi.batchRestore(projectId!, [defectId]),
    onSuccess: () => {
      message.success('缺陷已恢复');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="回收站"
        subtitle="集中管理当前项目已归档或软删除的测试资产与缺陷，支持带二次确认的一键恢复"
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'cases',
              label: `已归档测试用例 (${archivedCasesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={archivedCasesQuery.isFetching}
                  dataSource={archivedCasesQuery.data ?? []}
                  columns={[
                    { title: '用例标题', dataIndex: 'title' },
                    { title: '优先级', dataIndex: 'priority', width: 85, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '归档时间', dataIndex: 'archived_at', width: 165, render: (v: string | null) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 110,
                      render: (_, r) => (
                        <Popconfirm title="确认恢复该测试用例到正式库？" onConfirm={() => restoreCase.mutate(r.id)}>
                          <Button size="small" type="link" icon={<UndoOutlined />}>
                            恢复
                          </Button>
                        </Popconfirm>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'defects',
              label: `已删除缺陷 (${deletedDefectsQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={deletedDefectsQuery.isFetching}
                  dataSource={deletedDefectsQuery.data ?? []}
                  columns={[
                    { title: '编号', dataIndex: 'defect_key', width: 115, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '缺陷标题', dataIndex: 'title' },
                    { title: '删除时间', dataIndex: 'deleted_at', width: 165, render: (v: string | null) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 110,
                      render: (_, r) => (
                        <Popconfirm title="确认恢复该缺陷？" onConfirm={() => restoreDefect.mutate(r.id)}>
                          <Button size="small" type="link" icon={<UndoOutlined />}>
                            恢复
                          </Button>
                        </Popconfirm>
                      ),
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      </Card>
    </div>
  );
}
