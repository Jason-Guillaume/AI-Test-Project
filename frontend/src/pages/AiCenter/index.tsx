/**
 * AI 治理中心：LLM 模型中心、Skill 仓库、MCP 管理、知识库检索与 AI 用例生成审核闭环。
 */
import { PlusOutlined } from '@ant-design/icons';
import { ModalForm, ProFormSelect, ProFormSwitch, ProFormText, ProFormTextArea } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Card, Input, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { organizationsApi } from '@/api/endpoints';
import { aiWorkspaceApi } from '@/api/aiWorkspace';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function AiCenterPage() {
  const { message } = App.useApp();
  const [projectId, setProjectId] = useState<number | null>(null);
  const [reqText, setReqText] = useState('');
  const [drafts, setDrafts] = useState<Array<Record<string, unknown>>>([]);

  const orgsQuery = useQuery({ queryKey: ['orgs-ai'], queryFn: () => organizationsApi.list({ page: 1, page_size: 20 }) });
  const orgId = orgsQuery.data?.items?.[0]?.id ?? null;

  const modelsQuery = useQuery({ queryKey: ['llm-models', orgId], queryFn: () => aiWorkspaceApi.listModels(orgId!), enabled: orgId !== null });
  const skillsQuery = useQuery({ queryKey: ['skills', projectId], queryFn: () => aiWorkspaceApi.listSkills(projectId!), enabled: projectId !== null });
  const mcpQuery = useQuery({ queryKey: ['mcp', projectId], queryFn: () => aiWorkspaceApi.listMcpServers(projectId!), enabled: projectId !== null });
  const docsQuery = useQuery({ queryKey: ['kb-docs', projectId], queryFn: () => aiWorkspaceApi.listKnowledgeDocs(projectId!), enabled: projectId !== null });

  return (
    <PageShell
      title="AI 治理与模型中心"
      subTitle="统一管理 LLM 模型、文件化 Skill、MCP Server、项目知识库与 AI 用例生成审核入库"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={setProjectId} />]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <Tabs
          items={[
            {
              key: 'models',
              label: 'LLM 模型中心',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  {orgId ? (
                    <ModalForm
                      title="新增 LLM 模型配置"
                      trigger={<Button type="primary" icon={<PlusOutlined />}>新增模型</Button>}
                      modalProps={{ destroyOnClose: true }}
                      onFinish={async (v) => {
                        await aiWorkspaceApi.createModel(orgId, v);
                        message.success('模型配置已保存（API Key 已 Fernet 加密）');
                        void modelsQuery.refetch();
                        return true;
                      }}
                    >
                      <ProFormText name="name" label="配置名称" rules={[{ required: true }]} />
                      <ProFormSelect
                        name="provider"
                        label="供应商"
                        initialValue="openai_compatible"
                        options={[
                          { label: 'OpenAI Compatible', value: 'openai_compatible' },
                          { label: 'Anthropic Compatible', value: 'anthropic' },
                          { label: '国内模型供应商', value: 'domestic' },
                          { label: '测试替身 (test_double)', value: 'test_double' },
                        ]}
                      />
                      <ProFormText name="base_url" label="Base URL" />
                      <ProFormText name="model_id" label="Model ID" rules={[{ required: true }]} />
                      <ProFormText.Password name="api_key" label="API Key" />
                      <ProFormSwitch name="supports_tool_calling" label="支持 Tool Calling" initialValue={true} />
                    </ModalForm>
                  ) : null}
                  <Table
                    rowKey="id"
                    dataSource={modelsQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '名称', dataIndex: 'name' },
                      { title: '供应商', dataIndex: 'provider', render: (v: string) => <Tag>{v}</Tag> },
                      { title: 'Model ID', dataIndex: 'model_id' },
                      { title: 'API Key', dataIndex: 'masked_api_key' },
                      { title: 'Tool Calling', dataIndex: 'supports_tool_calling', render: (v: boolean) => (v ? <Tag color="green">支持</Tag> : <Tag color="red">不支持</Tag>) },
                      {
                        title: '连通性',
                        render: (_, m: { id: number }) => (
                          <a
                            onClick={async () => {
                              if (!orgId) return;
                              const res = await aiWorkspaceApi.testModel(orgId, m.id);
                              if (res.ok) message.success(res.detail);
                              else message.error(res.detail);
                            }}
                          >
                            测试连接
                          </a>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'skills',
              label: 'Skill 仓库',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <Button
                    type="primary"
                    onClick={async () => {
                      await aiWorkspaceApi.importLocalSkills(projectId);
                      message.success('已从 skills/*/SKILL.md 导入（不自动执行脚本）');
                      void skillsQuery.refetch();
                    }}
                  >
                    导入本地文件化 Skills
                  </Button>
                  <Table
                    rowKey="id"
                    dataSource={skillsQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: 'Slug', dataIndex: 'slug', render: (v: string) => <Tag color="purple">{v}</Tag> },
                      { title: '名称', dataIndex: 'name' },
                      { title: '版本', dataIndex: 'version' },
                      { title: '来源', dataIndex: 'source' },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'mcp',
              label: 'MCP Server',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="新增 MCP Server"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新增 MCP</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await aiWorkspaceApi.createMcpServer(projectId, v);
                      message.success('MCP Server 已配置');
                      void mcpQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="名称" rules={[{ required: true }]} />
                    <ProFormSelect name="transport" label="传输协议" initialValue="streamable_http" options={[{ label: 'Streamable HTTP', value: 'streamable_http' }, { label: 'SSE 兼容', value: 'sse' }, { label: 'stdio', value: 'stdio' }]} />
                    <ProFormText name="endpoint_url" label="Endpoint URL" />
                  </ModalForm>
                  <Table
                    rowKey="id"
                    dataSource={mcpQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '名称', dataIndex: 'name' },
                      { title: '协议', dataIndex: 'transport', render: (v: string) => <Tag>{v}</Tag> },
                      { title: '端点', dataIndex: 'endpoint_url' },
                      { title: '已发现工具数', render: (_, s: { discovered_tools: unknown[] }) => s.discovered_tools?.length || 0 },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'knowledge',
              label: '项目知识库',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="上传知识文档"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新增文档</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await aiWorkspaceApi.createKnowledgeDoc(projectId, { title: v.title as string, content: v.content as string });
                      message.success('文档已分块入库');
                      void docsQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="title" label="文档标题" rules={[{ required: true }]} />
                    <ProFormTextArea name="content" label="正文内容" rules={[{ required: true }]} fieldProps={{ rows: 6 }} />
                  </ModalForm>
                  <Table
                    rowKey="id"
                    dataSource={docsQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '标题', dataIndex: 'title' },
                      { title: '类型', dataIndex: 'source_type' },
                      { title: '分块数', dataIndex: 'chunk_count' },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'casegen',
              label: 'AI 用例生成审核闭环',
              children: (
                <Card size="small">
                  <Space direction="vertical" style={{ width: '100%' }}>
                    <Input.TextArea
                      rows={3}
                      placeholder="输入需求描述或接口说明，先生成测试点与草稿，经人工审核后再正式入库"
                      value={reqText}
                      onChange={(e) => setReqText(e.target.value)}
                    />
                    <Space>
                      <Button
                        type="primary"
                        onClick={async () => {
                          if (!reqText.trim()) return;
                          const res = await aiWorkspaceApi.draftCases(projectId, reqText.trim());
                          setDrafts(res.draft_cases || []);
                          message.success(`已生成 ${res.draft_cases?.length || 0} 条待审核草稿（尚未入库）`);
                        }}
                      >
                        生成测试点与用例草稿
                      </Button>
                      <Button
                        disabled={drafts.length === 0}
                        onClick={async () => {
                          const committed = await aiWorkspaceApi.commitCases(projectId, drafts);
                          message.success(`人工审核确认，已正式入库 ${committed.length} 条用例`);
                          setDrafts([]);
                        }}
                      >
                        人工审核通过并正式入库 ({drafts.length})
                      </Button>
                    </Space>
                    <Table
                      rowKey="title"
                      size="small"
                      pagination={false}
                      dataSource={drafts}
                      columns={[
                        { title: '草稿标题', dataIndex: 'title' },
                        { title: '类型', dataIndex: 'case_type' },
                        { title: '优先级', dataIndex: 'priority' },
                        { title: '维度', dataIndex: 'preconditions' },
                      ]}
                    />
                  </Space>
                </Card>
              ),
            },
          ]}
        />
      )}
    </PageShell>
  );
}
