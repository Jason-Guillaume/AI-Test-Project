/**
 * 自动化中心页面：统一接入 Jenkins/Dagu/云效/本地项目、Git HTTP 仓库与流水线触发。
 */
import { PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { ModalForm, ProFormSelect, ProFormText } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { automationApi } from '@/api/p2p3';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function AutomationPage() {
  const { message } = App.useApp();
  const [projectId, setProjectId] = useState<number | null>(null);

  const connsQuery = useQuery({ queryKey: ['ci-conns', projectId], queryFn: () => automationApi.listConnections(projectId!), enabled: projectId !== null });
  const reposQuery = useQuery({ queryKey: ['git-repos', projectId], queryFn: () => automationApi.listRepos(projectId!), enabled: projectId !== null });
  const pipesQuery = useQuery({ queryKey: ['pipelines', projectId], queryFn: () => automationApi.listPipelines(projectId!), enabled: projectId !== null });
  const jobsQuery = useQuery({ queryKey: ['jobs', projectId], queryFn: () => automationApi.listJobs(projectId!), enabled: projectId !== null });

  return (
    <PageShell
      title="自动化中心"
      subTitle="统一 CI/CD 流水线接入（Jenkins / Dagu / 云效 / 本地）与 Git HTTP 仓库管理"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={setProjectId} />]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <Tabs
          items={[
            {
              key: 'pipelines',
              label: '流水线',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="新建自动化流水线"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新建流水线</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await automationApi.createPipeline(projectId, {
                        name: v.name as string,
                        connection_id: v.connection_id ? Number(v.connection_id) : undefined,
                        repository_id: v.repository_id ? Number(v.repository_id) : undefined,
                      });
                      message.success('流水线已创建');
                      void pipesQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="流水线名称" rules={[{ required: true }]} />
                    <ProFormSelect
                      name="connection_id"
                      label="CI 连接"
                      options={(connsQuery.data || []).map((c: { id: number; name: string; provider: string }) => ({ label: `${c.name} (${c.provider})`, value: c.id }))}
                    />
                    <ProFormSelect
                      name="repository_id"
                      label="Git 仓库"
                      options={(reposQuery.data || []).map((r: { id: number; name: string }) => ({ label: r.name, value: r.id }))}
                    />
                  </ModalForm>
                  <Table
                    rowKey="id"
                    dataSource={pipesQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '流水线名称', dataIndex: 'name' },
                      { title: '外部标识', dataIndex: 'external_pipeline_id' },
                      {
                        title: '操作',
                        width: 120,
                        render: (_, p: { id: number }) => (
                          <a
                            onClick={async () => {
                              const run = await automationApi.triggerPipeline(projectId, p.id);
                              message.success(`流水线已执行：${run.status}`);
                              void jobsQuery.refetch();
                            }}
                          >
                            <PlayCircleOutlined /> 触发执行
                          </a>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'connections',
              label: 'CI 服务连接',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="新建 CI 服务连接"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新建连接</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await automationApi.createConnection(projectId, {
                        name: v.name as string,
                        provider: v.provider as string,
                        base_url: (v.base_url as string) || '',
                      });
                      message.success('连接已保存');
                      void connsQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="连接名称" rules={[{ required: true }]} />
                    <ProFormSelect
                      name="provider"
                      label="服务类型"
                      initialValue="jenkins"
                      options={[
                        { label: 'Jenkins', value: 'jenkins' },
                        { label: 'Dagu', value: 'dagu' },
                        { label: '云效流水线', value: 'yunxiao' },
                        { label: '本地自动化', value: 'local' },
                      ]}
                    />
                    <ProFormText name="base_url" label="服务地址" placeholder="https://ci.example.com" />
                  </ModalForm>
                  <Table
                    rowKey="id"
                    dataSource={connsQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '名称', dataIndex: 'name' },
                      { title: '类型', dataIndex: 'provider', render: (v: string) => <Tag color="blue">{v}</Tag> },
                      { title: '服务地址', dataIndex: 'base_url' },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'repos',
              label: 'Git 仓库',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="接入 Git HTTP 仓库"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>接入仓库</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await automationApi.createRepo(projectId, {
                        name: v.name as string,
                        repo_url: v.repo_url as string,
                        default_branch: (v.default_branch as string) || 'main',
                      });
                      message.success('仓库已接入');
                      void reposQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="仓库名称" rules={[{ required: true }]} />
                    <ProFormText name="repo_url" label="HTTP 仓库地址" rules={[{ required: true }]} />
                    <ProFormText name="default_branch" label="默认分支" initialValue="main" />
                  </ModalForm>
                  <Table
                    rowKey="id"
                    dataSource={reposQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '仓库名称', dataIndex: 'name' },
                      { title: 'URL', dataIndex: 'repo_url' },
                      { title: '默认分支', dataIndex: 'default_branch', render: (v: string) => <Tag>{v}</Tag> },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'jobs',
              label: '统一任务记录 (Jobs)',
              children: (
                <Table
                  rowKey="id"
                  dataSource={jobsQuery.data?.items || []}
                  pagination={false}
                  columns={[
                    { title: '任务 ID', dataIndex: 'id', width: 90 },
                    { title: '类型', dataIndex: 'job_type', render: (v: string) => <Tag>{v}</Tag> },
                    { title: '状态', dataIndex: 'status', render: (v: string) => <Tag color={v === 'succeeded' ? 'green' : v === 'failed' ? 'red' : 'blue'}>{v}</Tag> },
                    { title: '进度', dataIndex: 'progress', render: (v: number) => `${v}%` },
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
