/**
 * 工程测试工具箱：聚合数据工厂（GeniusQA+Faker）、Mock 管理、Web UI 自动化与授权安全测试。
 */
import { PlusOutlined } from '@ant-design/icons';
import { ModalForm, ProFormDigit, ProFormSelect, ProFormText } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { toolboxApi } from '@/api/testing';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function ToolboxPage() {
  const { message } = App.useApp();
  const [projectId, setProjectId] = useState<number | null>(null);

  const poolsQuery = useQuery({ queryKey: ['data-pools', projectId], queryFn: () => toolboxApi.listPools(projectId!), enabled: projectId !== null });
  const mocksQuery = useQuery({ queryKey: ['mocks', projectId], queryFn: () => toolboxApi.listMocks(projectId!), enabled: projectId !== null });
  const webPagesQuery = useQuery({ queryKey: ['web-pages', projectId], queryFn: () => toolboxApi.listWebPages(projectId!), enabled: projectId !== null });
  const findingsQuery = useQuery({ queryKey: ['sec-findings', projectId], queryFn: () => toolboxApi.listSecurityFindings(projectId!), enabled: projectId !== null });

  return (
    <PageShell
      title="测试工程能力"
      subTitle="数据工厂、Mock 管理、Web UI 页面对象与授权安全发现"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={setProjectId} />]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <Tabs
          items={[
            {
              key: 'data-factory',
              label: '数据工厂',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="批量生成测试数据池（Faker + GeniusQA）"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>生成数据池</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await toolboxApi.generatePool(projectId, { name: v.name as string, count: Number(v.count || 5) });
                      message.success('数据池已生成');
                      void poolsQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="数据池名称" rules={[{ required: true }]} />
                    <ProFormDigit name="count" label="生成条数" initialValue={5} min={1} max={100} fieldProps={{ precision: 0 }} />
                  </ModalForm>
                  <Table<{ id: number; name: string; status: string; records_json: unknown[] }>
                    rowKey="id"
                    dataSource={poolsQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '名称', dataIndex: 'name' },
                      { title: '记录数', render: (_, r) => r.records_json?.length || 0 },
                      { title: '状态', dataIndex: 'status', render: (v: string) => <Tag color={v === 'ready' ? 'green' : 'default'}>{v}</Tag> },
                      {
                        title: '操作',
                        width: 100,
                        render: (_, r) =>
                          r.status === 'ready' ? (
                            <a
                              onClick={async () => {
                                await toolboxApi.cleanupPool(projectId, r.id);
                                message.success('数据池已清理');
                                void poolsQuery.refetch();
                              }}
                            >
                              清理
                            </a>
                          ) : (
                            '-'
                          ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'mocking',
              label: 'Mock 管理',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="新建 Mock 规则"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新建规则</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await toolboxApi.createMock(projectId, {
                        name: v.name as string,
                        method: v.method as string,
                        path_pattern: v.path_pattern as string,
                        response_status: Number(v.response_status || 200),
                        response_body: { ok: true },
                      });
                      message.success('Mock 规则已创建');
                      void mocksQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="规则名称" rules={[{ required: true }]} />
                    <ProFormSelect name="method" label="HTTP 方法" initialValue="GET" options={['GET', 'POST', 'PUT', 'DELETE'].map((m) => ({ label: m, value: m }))} />
                    <ProFormText name="path_pattern" label="匹配路径" placeholder="/pay/status" rules={[{ required: true }]} />
                    <ProFormDigit name="response_status" label="状态码" initialValue={200} fieldProps={{ precision: 0 }} />
                  </ModalForm>
                  <Table
                    rowKey="id"
                    dataSource={mocksQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '名称', dataIndex: 'name' },
                      { title: '方法', dataIndex: 'method', render: (v: string) => <Tag color="blue">{v}</Tag> },
                      { title: '路径', dataIndex: 'path_pattern' },
                      { title: '状态码', dataIndex: 'response_status' },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'web-ui',
              label: 'Web UI 定位器',
              children: (
                <Table
                  rowKey="id"
                  dataSource={webPagesQuery.data || []}
                  pagination={false}
                  columns={[
                    { title: '页面名称', dataIndex: 'name' },
                    { title: '路径', dataIndex: 'url_path' },
                    { title: '说明', dataIndex: 'description' },
                  ]}
                />
              ),
            },
            {
              key: 'security',
              label: '授权安全发现',
              children: (
                <Table
                  rowKey="id"
                  dataSource={findingsQuery.data || []}
                  pagination={false}
                  columns={[
                    { title: '告警标题', dataIndex: 'title' },
                    { title: '风险级别', dataIndex: 'risk_level', render: (v: string) => <Tag color={v === 'high' || v === 'critical' ? 'red' : 'orange'}>{v}</Tag> },
                    { title: '目标 URL', dataIndex: 'url', ellipsis: true },
                    { title: '复核状态', dataIndex: 'review_status', render: (v: string) => <Tag>{v}</Tag> },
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
