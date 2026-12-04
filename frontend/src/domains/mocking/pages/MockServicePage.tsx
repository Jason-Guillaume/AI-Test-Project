/**
 * Mock 服务管理页面：支持路由规则配置、Monaco JSON 响应体编辑、启停切换、规则干跑试跑与命中日志追踪。
 */
import { CopyOutlined, DeleteOutlined, EditOutlined, PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Descriptions, Form, Input, InputNumber, Modal, Popconfirm, Select, Space, Switch, Table, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { mockingApi } from '@/domains/mocking/api/mockingApi';
import { MockRuleDryRunDrawer } from '@/domains/mocking/components/MockRuleDryRunDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { formatDateTime, safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function MockServicePage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const [selectedRule, setSelectedRule] = useState<number>();
  const [modalOpen, setModalOpen] = useState(false);
  const [editingRuleId, setEditingRuleId] = useState<number | null>(null);
  const [dryRunOpen, setDryRunOpen] = useState(false);
  const [responseBody, setResponseBody] = useState('{\n  "code": 0,\n  "data": {"mocked": true}\n}');
  const [form] = Form.useForm();

  const rulesQuery = useQuery({
    queryKey: queryKeys.mocking.rules(projectId ?? 0),
    queryFn: () => mockingApi.listRules(projectId!),
    enabled: Boolean(projectId),
  });

  const logsQuery = useQuery({
    queryKey: queryKeys.mocking.logs(projectId ?? 0),
    queryFn: () => mockingApi.listLogs(projectId!),
    enabled: Boolean(projectId),
  });

  const saveMutation = useMutation({
    mutationFn: (v: {
      name: string;
      method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
      path_pattern: string;
      response_status: number;
      delay_ms: number;
    }) => {
      const parsed = safeJsonParse(responseBody || '{}');
      const payload = {
        name: v.name,
        method: v.method,
        path_pattern: v.path_pattern,
        response_status: v.response_status,
        delay_ms: v.delay_ms ?? 0,
        response_body: parsed.ok ? parsed.data : responseBody,
      };
      return editingRuleId
        ? mockingApi.updateRule(projectId!, editingRuleId, payload)
        : mockingApi.createRule(projectId!, { ...payload, enabled: true });
    },
    onSuccess: (rule) => {
      setSelectedRule(rule.id);
      message.success(editingRuleId ? 'Mock 规则已更新' : 'Mock 规则已创建');
      setModalOpen(false);
      setEditingRuleId(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.rules(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const deleteMutation = useMutation({
    mutationFn: (ruleId: number) => mockingApi.deleteRule(projectId!, ruleId),
    onSuccess: () => {
      message.success('Mock 规则已删除');
      setSelectedRule(undefined);
      void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.rules(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const clearLogsMutation = useMutation({
    mutationFn: () => mockingApi.clearLogs(projectId!),
    onSuccess: () => {
      message.success('命中日志已清空');
      void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.logs(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const toggleMutation = useMutation({
    mutationFn: ({ ruleId, enabled }: { ruleId: number; enabled: boolean }) =>
      mockingApi.toggleRule(projectId!, ruleId, enabled),
    onSuccess: () => {
      message.success('规则状态已切换');
      void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.rules(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const rules = useMemo(() => rulesQuery.data ?? [], [rulesQuery.data]);
  const activeRule = useMemo(
    () => rules.find((item) => item.id === selectedRule) ?? rules[0] ?? null,
    [rules, selectedRule],
  );

  useRegisterPageContext(
    {
      resource_type: 'mock_rule',
      resource_ids: rules.map((r) => r.id),
      selected_resource_ids: activeRule ? [activeRule.id] : [],
      allowed_actions: ['read', 'create', 'test'],
      context_reference: activeRule ? `${activeRule.method} ${activeRule.path_pattern}` : '',
      summary: activeRule ? `Mock 规则：${activeRule.name} (${activeRule.method} ${activeRule.path_pattern})` : 'Mock 服务工作区',
    },
    [rules, activeRule],
  );

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="Mock 服务"
        subtitle="配置路径匹配规则、状态码、模拟延迟与 JSON 响应体，支持干跑试跑与实时调用命中日志"
        extra={
          <Space>
            <Button icon={<PlayCircleOutlined />} disabled={!activeRule} onClick={() => setDryRunOpen(true)}>
              规则试跑
            </Button>
            <Button
              type="primary"
              icon={<PlusOutlined />}
              onClick={() => {
                setEditingRuleId(null);
                form.resetFields();
                setResponseBody('{\n  "code": 0,\n  "data": {"mocked": true}\n}');
                setModalOpen(true);
              }}
            >
              新建 Mock 规则
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'rules',
              label: `Mock 规则 (${rules.length})`,
              children: rulesQuery.isError ? <ErrorState error={rulesQuery.error} onRetry={rulesQuery.refetch} /> : rulesQuery.isPending ? (
                <LoadingState />
              ) : activeRule ? (
                <SplitWorkspace sizes={[26, 36, 38]} minimums={[20, 29, 28]} label="调整 Mock 规则工作区宽度">
                  <Card size="small" title="规则目录">
                    <div className="atp-session-list">
                      {rules.map((rule) => (
                        <Button key={rule.id} type={rule.id === activeRule.id ? 'primary' : 'text'} onClick={() => setSelectedRule(rule.id)}>
                          {rule.name}
                        </Button>
                      ))}
                    </div>
                  </Card>
                  <Card
                    size="small"
                    title="匹配规则"
                    extra={
                      <Space size={2}>
                        <Button
                          size="small"
                          type="link"
                          icon={<EditOutlined />}
                          onClick={() => {
                            setEditingRuleId(activeRule.id);
                            form.setFieldsValue(activeRule);
                            setResponseBody(safeJsonStringify(activeRule.response_body));
                            setModalOpen(true);
                          }}
                        >
                          编辑
                        </Button>
                        <Button
                          size="small"
                          type="link"
                          icon={<CopyOutlined />}
                          onClick={() => {
                            setEditingRuleId(null);
                            form.setFieldsValue({ ...activeRule, name: `${activeRule.name}-副本`, path_pattern: `${activeRule.path_pattern}-copy` });
                            setResponseBody(safeJsonStringify(activeRule.response_body));
                            setModalOpen(true);
                          }}
                        >
                          克隆
                        </Button>
                        <Popconfirm title="确认删除此 Mock 规则？" onConfirm={() => deleteMutation.mutate(activeRule.id)}>
                          <Button size="small" type="link" danger icon={<DeleteOutlined />} loading={deleteMutation.isPending}>
                            删除
                          </Button>
                        </Popconfirm>
                      </Space>
                    }
                  >
                    <Descriptions size="small" column={1}>
                      <Descriptions.Item label="名称">{activeRule.name}</Descriptions.Item>
                      <Descriptions.Item label="方法"><MethodTag method={activeRule.method} /></Descriptions.Item>
                      <Descriptions.Item label="路径">{activeRule.path_pattern}</Descriptions.Item>
                      <Descriptions.Item label="延迟">{activeRule.delay_ms} ms</Descriptions.Item>
                      <Descriptions.Item label="启用">
                        <Switch
                          checked={activeRule.enabled}
                          size="small"
                          aria-label="启用 Mock 规则"
                          loading={toggleMutation.isPending}
                          onChange={(checked) => toggleMutation.mutate({ ruleId: activeRule.id, enabled: checked })}
                        />
                      </Descriptions.Item>
                    </Descriptions>
                  </Card>
                  <Card size="small" title="响应预览" extra={<Tag>{activeRule.response_status}</Tag>}>
                    <Space direction="vertical" className="atp-full-width">
                      <CodeEditor title="响应体" readOnly value={safeJsonStringify(activeRule.response_body)} height={180} />
                    </Space>
                  </Card>
                </SplitWorkspace>
              ) : <EmptyState description="暂无 Mock 规则，可新建路径匹配规则" />,
            },
            {
              key: 'logs',
              label: `命中日志 (${logsQuery.data?.length ?? 0})`,
              children: logsQuery.isError ? <ErrorState error={logsQuery.error} onRetry={logsQuery.refetch} /> : (
                <Space direction="vertical" style={{ width: '100%' }} size={8}>
                  <Popconfirm title="确认清空项目全部 Mock 命中日志？" onConfirm={() => clearLogsMutation.mutate()}>
                    <Button size="small" danger loading={clearLogsMutation.isPending}>清空命中日志</Button>
                  </Popconfirm>
                  <Table
                    size="small"
                    rowKey="id"
                    loading={logsQuery.isFetching}
                    dataSource={logsQuery.data ?? []}
                    columns={[
                      { title: '方法', dataIndex: 'method', width: 80, render: (v: string) => <MethodTag method={v} /> },
                      { title: '请求路径', dataIndex: 'path' },
                      { title: '响应状态', dataIndex: 'response_status', width: 90, render: (v: number) => <Tag>{v}</Tag> },
                      { title: '命中时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    ]}
                  />
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title={editingRuleId ? '编辑 Mock 规则' : '新建 Mock 规则'}
        open={modalOpen}
        width={640}
        onCancel={() => { setModalOpen(false); setEditingRuleId(null); }}
        onOk={() => form.submit()}
        confirmLoading={saveMutation.isPending}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={(v) => saveMutation.mutate(v)}>
          <Form.Item name="name" label="规则名称" rules={[{ required: true, message: '请输入规则名称' }]}>
            <Input placeholder="例如：支付回调成功 Mock" />
          </Form.Item>
          <Form.Item name="method" label="HTTP 方法" initialValue="GET">
            <Select options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }))} />
          </Form.Item>
          <Form.Item name="path_pattern" label="路径模式" rules={[{ required: true, message: '请输入路径' }]}>
            <Input placeholder="/mock/v1/payments/callback" />
          </Form.Item>
          <Form.Item name="response_status" label="响应状态码" initialValue={200}>
            <InputNumber min={100} max={599} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item name="delay_ms" label="模拟延迟 (ms)" initialValue={0}>
            <InputNumber min={0} max={10000} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item label="响应体 (JSON)">
            <CodeEditor language="json" height={180} value={responseBody} onChange={setResponseBody} />
          </Form.Item>
        </Form>
      </Modal>

      <MockRuleDryRunDrawer
        projectId={projectId}
        rule={dryRunOpen ? activeRule : null}
        onClose={() => setDryRunOpen(false)}
      />
    </div>
  );
}
