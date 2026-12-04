/**
 * 测试套件与测试计划执行页面：管理计划编排、触发执行、导入 JUnit XML 及查看运行明细结果。
 */
import { PlayCircleOutlined, PlusOutlined, UploadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Form, Input, Modal, Select, Space, Table, Tabs, Tag, Upload } from 'antd';
import { useState } from 'react';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { TestRunOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function TestPlansPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const [planModalOpen, setPlanModalOpen] = useState(false);
  const [inspectRun, setInspectRun] = useState<TestRunOut | null>(null);
  const [selectedEnvId, setSelectedEnvId] = useState<number | undefined>();
  const [runsPage, setRunsPage] = useState(1);
  const [runsPageSize, setRunsPageSize] = useState(20);
  const [form] = Form.useForm();

  const envsQuery = useQuery({
    queryKey: queryKeys.projects.environments(projectId ?? 0),
    queryFn: () => projectsApi.listEnvironments(projectId!),
    enabled: Boolean(projectId),
  });

  const suitesQuery = useQuery({
    queryKey: queryKeys.testManagement.suites(projectId ?? 0),
    queryFn: () => testManagementApi.listSuites(projectId!),
    enabled: Boolean(projectId),
  });
  const plansQuery = useQuery({
    queryKey: queryKeys.testManagement.plans(projectId ?? 0),
    queryFn: () => testManagementApi.listPlans(projectId!),
    enabled: Boolean(projectId),
  });
  const runsQuery = useQuery({
    queryKey: [...queryKeys.testManagement.runs(projectId ?? 0), runsPage, runsPageSize],
    queryFn: () => testManagementApi.listRuns(projectId!, { page: runsPage, page_size: runsPageSize }),
    enabled: Boolean(projectId),
  });
  const runResultsQuery = useQuery({
    queryKey: queryKeys.testManagement.runResults(projectId ?? 0, inspectRun?.id ?? 0),
    queryFn: () => testManagementApi.listRunResults(projectId!, inspectRun!.id),
    enabled: Boolean(projectId && inspectRun),
  });

  const createPlanMutation = useMutation({
    mutationFn: (v: { name: string; version_name?: string; suite_ids?: number[]; description?: string }) =>
      testManagementApi.createPlan(projectId!, {
        name: v.name,
        version_name: v.version_name ?? 'v1.0',
        suite_ids: v.suite_ids ?? [],
        description: v.description ?? '',
        execution_mode: 'serial',
        max_concurrency: 4,
      }),
    onSuccess: () => {
      message.success('测试计划已创建');
      setPlanModalOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.plans(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const executePlanMutation = useMutation({
    mutationFn: (planId: number) => testManagementApi.executePlan(projectId!, planId, selectedEnvId ?? null),
    onSuccess: () => {
      message.success('测试计划已触发执行');
      void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.runs(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const executeSuiteMutation = useMutation({
    mutationFn: (suiteId: number) => testManagementApi.executeSuite(projectId!, suiteId, selectedEnvId ?? null),
    onSuccess: () => {
      message.success('测试套件已触发执行');
      void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.runs(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="测试套件与计划"
        subtitle="管理版本测试计划、一键触发测试运行、导入 JUnit 结果并下钻查看每条用例的执行明细"
        extra={
          <Space wrap>
            <Select
              allowClear
              placeholder="执行环境（默认）"
              style={{ width: 170 }}
              value={selectedEnvId}
              onChange={setSelectedEnvId}
              options={(envsQuery.data ?? []).map((e) => ({ value: e.id, label: e.name }))}
            />
            <Upload
              showUploadList={false}
              accept=".xml"
              beforeUpload={(file) => {
                void testManagementApi
                  .importJunit(projectId, file)
                  .then(() => {
                    message.success('JUnit XML 导入成功');
                    void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.runs(projectId) });
                  })
                  .catch((e) => message.error(getErrorMessage(e, 'JUnit 导入失败')));
                return false;
              }}
            >
              <Button icon={<UploadOutlined />}>导入 JUnit</Button>
            </Upload>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setPlanModalOpen(true)}>
              新建测试计划
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'plans',
              label: `测试计划 (${plansQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={plansQuery.isFetching}
                  dataSource={plansQuery.data ?? []}
                  columns={[
                    { title: '计划名称', dataIndex: 'name' },
                    { title: '目标版本', dataIndex: 'version_name', width: 120, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 120,
                      render: (_, r) => (
                        <Button size="small" type="primary" ghost icon={<PlayCircleOutlined />}
                          loading={executePlanMutation.isPending} onClick={() => executePlanMutation.mutate(r.id)}>
                          执行
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'suites',
              label: `测试套件 (${suitesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={suitesQuery.isFetching}
                  dataSource={suitesQuery.data ?? []}
                  columns={[
                    { title: '套件名称', dataIndex: 'name' },
                    { title: '执行模式', dataIndex: 'execution_mode', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '最大并发', dataIndex: 'max_concurrency', width: 90 },
                    { title: '描述', dataIndex: 'description', ellipsis: true },
                    {
                      title: '操作',
                      width: 120,
                      render: (_, r) => (
                        <Button size="small" icon={<PlayCircleOutlined />}
                          loading={executeSuiteMutation.isPending} onClick={() => executeSuiteMutation.mutate(r.id)}>
                          执行套件
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'runs',
              label: `执行记录 (${runsQuery.data?.total ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={runsQuery.isFetching}
                  dataSource={runsQuery.data?.items ?? []}
                  pagination={{
                    current: runsPage,
                    pageSize: runsPageSize,
                    total: runsQuery.data?.total ?? 0,
                    showSizeChanger: true,
                    showTotal: (t) => `共 ${t} 条执行记录`,
                    onChange: (nextPage, nextSize) => {
                      setRunsPage(nextSize !== runsPageSize ? 1 : nextPage);
                      setRunsPageSize(nextSize);
                    },
                  }}
                  columns={[
                    { title: '运行名称', dataIndex: 'name' },
                    { title: '类型', dataIndex: 'run_type', width: 100, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
                    {
                      title: '通过 / 失败 / 总数',
                      width: 150,
                      render: (_, r) => `${r.passed_count} / ${r.failed_count} / ${r.total_count}`,
                    },
                    { title: '耗时', dataIndex: 'duration_ms', width: 95, render: (v: number) => formatDuration(v) },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '明细',
                      width: 90,
                      render: (_, r) => (
                        <Button size="small" type="link" onClick={() => setInspectRun(r)}>
                          查看结果
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建测试计划"
        open={planModalOpen}
        onCancel={() => setPlanModalOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createPlanMutation.isPending}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={(v) => createPlanMutation.mutate(v)}>
          <Form.Item name="name" label="计划名称" rules={[{ required: true, message: '请输入计划名称' }]}>
            <Input placeholder="例如：2.0 版本上线前冒烟计划" />
          </Form.Item>
          <Form.Item name="version_name" label="版本号" initialValue="v2.0">
            <Input />
          </Form.Item>
          <Form.Item name="suite_ids" label="关联测试套件">
            <Select
              mode="multiple"
              placeholder="选择包含的套件"
              options={(suitesQuery.data ?? []).map((s) => ({ value: s.id, label: s.name }))}
            />
          </Form.Item>
          <Form.Item name="description" label="计划说明">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        title={inspectRun ? `运行结果明细 · ${inspectRun.name}` : '运行结果明细'}
        open={Boolean(inspectRun)}
        onClose={() => setInspectRun(null)}
        width={760}
      >
        <Table
          size="small"
          rowKey="id"
          loading={runResultsQuery.isFetching}
          dataSource={runResultsQuery.data ?? []}
          pagination={false}
          columns={[
            { title: '用例标题', dataIndex: 'case_title' },
            { title: '状态', dataIndex: 'status', width: 90, render: (v: string) => <StatusTag value={v} /> },
            { title: '耗时', dataIndex: 'duration_ms', width: 90, render: (v: number) => formatDuration(v) },
            { title: '错误信息', dataIndex: 'error_message', ellipsis: true },
          ]}
        />
      </Drawer>
    </div>
  );
}
