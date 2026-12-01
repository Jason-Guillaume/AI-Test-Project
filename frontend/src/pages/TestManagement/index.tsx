/**
 * 测试管理页面：测试用例（含评审）、测试套件、测试计划与可复用业务场景执行。
 */
import { PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import {
  ModalForm,
  ProFormSelect,
  ProFormText,
  ProTable,
  type ActionType,
  type ProColumns,
} from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Space, Table, Tabs, Tag } from 'antd';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import { testMgmtApi, type ScenarioItem, type TestCaseItem, type TestPlanItem, type TestSuiteItem } from '@/api/testing';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function TestManagementPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [projectId, setProjectId] = useState<number | null>(null);

  const suitesQuery = useQuery({
    queryKey: ['suites', projectId],
    queryFn: () => testMgmtApi.listSuites(projectId!),
    enabled: projectId !== null,
  });
  const plansQuery = useQuery({
    queryKey: ['plans', projectId],
    queryFn: () => testMgmtApi.listPlans(projectId!),
    enabled: projectId !== null,
  });
  const scenariosQuery = useQuery({
    queryKey: ['scenarios', projectId],
    queryFn: () => testMgmtApi.listScenarios(projectId!),
    enabled: projectId !== null,
  });

  const caseCols: ProColumns<TestCaseItem>[] = [
    { title: '用例标题', dataIndex: 'title' },
    { title: '类型', dataIndex: 'case_type', width: 90, search: false, render: (v) => <Tag>{v}</Tag> },
    { title: '优先级', dataIndex: 'priority', width: 80, search: false, render: (v) => <Tag color="blue">{v}</Tag> },
    {
      title: '评审状态',
      dataIndex: 'review_status',
      width: 110,
      search: false,
      render: (v) => <Tag color={v === 'approved' ? 'green' : v === 'rejected' ? 'red' : 'default'}>{v}</Tag>,
    },
    { title: '版本', dataIndex: 'version', width: 70, search: false, render: (v) => `v${v}` },
    {
      title: '操作',
      valueType: 'option',
      width: 120,
      render: (_, row) => [
        <a
          key="approve"
          onClick={async () => {
            if (!projectId) return;
            await testMgmtApi.reviewCase(projectId, row.id, 'approved');
            message.success('已评审通过');
            void actionRef.current?.reload();
          }}
        >
          评审通过
        </a>,
      ],
    },
  ];

  return (
    <PageShell
      title="测试管理"
      subTitle="测试用例、测试套件、测试计划与多步骤业务场景统一执行"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={(id) => { setProjectId(id); void actionRef.current?.reload(); }} />]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <Tabs
          items={[
            {
              key: 'cases',
              label: '测试用例',
              children: (
                <ProTable<TestCaseItem>
                  key={projectId}
                  rowKey="id"
                  actionRef={actionRef}
                  columns={caseCols}
                  request={async (params) => {
                    const res = await testMgmtApi.listCases(projectId, {
                      page: params.current || 1,
                      page_size: params.pageSize || 20,
                      keyword: params.title as string | undefined,
                    });
                    return { data: res.items, total: res.total, success: true };
                  }}
                  toolBarRender={() => [
                    <ModalForm
                      key="create-case"
                      title="新建测试用例"
                      trigger={<Button type="primary" icon={<PlusOutlined />}>新建用例</Button>}
                      modalProps={{ destroyOnClose: true }}
                      onFinish={async (v) => {
                        try {
                          await testMgmtApi.createCase(projectId, {
                            title: v.title as string,
                            case_type: v.case_type as string,
                            priority: v.priority as string,
                            suite_id: v.suite_id ? Number(v.suite_id) : undefined,
                          });
                          message.success('用例创建成功');
                          void actionRef.current?.reload();
                          return true;
                        } catch (err) {
                          message.error(getErrorMessage(err));
                          return false;
                        }
                      }}
                    >
                      <ProFormText name="title" label="用例标题" rules={[{ required: true }]} />
                      <ProFormSelect
                        name="case_type"
                        label="用例类型"
                        initialValue="manual"
                        options={[
                          { label: '手工用例', value: 'manual' },
                          { label: 'API 用例', value: 'api' },
                          { label: 'Web UI 用例', value: 'web' },
                          { label: '业务场景引用', value: 'scenario' },
                        ]}
                      />
                      <ProFormSelect
                        name="priority"
                        label="优先级"
                        initialValue="P2"
                        options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ label: p, value: p }))}
                      />
                      <ProFormSelect
                        name="suite_id"
                        label="所属套件"
                        options={(suitesQuery.data || []).map((s) => ({ label: s.name, value: s.id }))}
                      />
                    </ModalForm>,
                  ]}
                />
              ),
            },
            {
              key: 'suites',
              label: '测试套件',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="新建测试套件"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新建套件</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await testMgmtApi.createSuite(projectId, { name: v.name as string, execution_mode: v.execution_mode as string });
                      message.success('套件创建成功');
                      void suitesQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="套件名称" rules={[{ required: true }]} />
                    <ProFormSelect
                      name="execution_mode"
                      label="执行模式"
                      initialValue="serial"
                      options={[{ label: '串行', value: 'serial' }, { label: '并行', value: 'parallel' }]}
                    />
                  </ModalForm>
                  <Table<TestSuiteItem>
                    rowKey="id"
                    dataSource={suitesQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '套件名称', dataIndex: 'name' },
                      { title: '模式', dataIndex: 'execution_mode', render: (v: string) => <Tag>{v}</Tag> },
                      {
                        title: '操作',
                        width: 120,
                        render: (_, s) => (
                          <a
                            onClick={async () => {
                              const run = await testMgmtApi.executeSuite(projectId, s.id);
                              message.success(`套件执行完成：通过 ${run.passed_count}/${run.total_count}`);
                            }}
                          >
                            <PlayCircleOutlined /> 执行
                          </a>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'plans',
              label: '测试计划',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="新建测试计划"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新建计划</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await testMgmtApi.createPlan(projectId, {
                        name: v.name as string,
                        version_name: (v.version_name as string) || '',
                        suite_ids: (v.suite_ids as number[]) || [],
                      });
                      message.success('测试计划创建成功');
                      void plansQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="计划名称" rules={[{ required: true }]} />
                    <ProFormText name="version_name" label="目标版本" placeholder="v2.0.0" />
                    <ProFormSelect
                      name="suite_ids"
                      label="关联套件"
                      mode="multiple"
                      options={(suitesQuery.data || []).map((s) => ({ label: s.name, value: s.id }))}
                    />
                  </ModalForm>
                  <Table<TestPlanItem>
                    rowKey="id"
                    dataSource={plansQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '计划名称', dataIndex: 'name' },
                      { title: '版本', dataIndex: 'version_name' },
                      { title: '状态', dataIndex: 'status', render: (v: string) => <Tag color="blue">{v}</Tag> },
                      {
                        title: '操作',
                        width: 120,
                        render: (_, p) => (
                          <a
                            onClick={async () => {
                              const run = await testMgmtApi.executePlan(projectId, p.id);
                              message.success(`计划执行完成：通过 ${run.passed_count}/${run.total_count}，已生成报告`);
                            }}
                          >
                            <PlayCircleOutlined /> 执行计划
                          </a>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'scenarios',
              label: '业务场景',
              children: (
                <Table<ScenarioItem>
                  rowKey="id"
                  dataSource={scenariosQuery.data || []}
                  pagination={false}
                  columns={[
                    { title: '场景名称', dataIndex: 'name' },
                    { title: '步骤数', render: (_, r) => r.steps?.length || 0 },
                    { title: '版本', dataIndex: 'version', render: (v: number) => `v${v}` },
                    {
                      title: '操作',
                      width: 120,
                      render: (_, sc) => (
                        <a
                          onClick={async () => {
                            const run = await testMgmtApi.executeScenario(projectId, sc.id);
                            message.success(`场景执行状态：${run.status}`);
                          }}
                        >
                          <PlayCircleOutlined /> 运行场景
                        </a>
                      ),
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      )}
    </PageShell>
  );
}
