/**
 * Mock 服务管理页面：支持路由规则配置、Monaco JSON 响应体编辑、启停切换与实时命中日志追踪。
 */
import { PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, InputNumber, Modal, Select, Switch, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { mockingApi } from '@/domains/mocking/api/mockingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';
import { formatDateTime, safeJsonParse } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function MockServicePage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const [modalOpen, setModalOpen] = useState(false);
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

  const createMutation = useMutation({
    mutationFn: (v: {
      name: string;
      method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
      path_pattern: string;
      response_status: number;
      delay_ms: number;
    }) => {
      const parsed = safeJsonParse(responseBody || '{}');
      return mockingApi.createRule(projectId!, {
        name: v.name,
        method: v.method,
        path_pattern: v.path_pattern,
        response_status: v.response_status,
        delay_ms: v.delay_ms ?? 0,
        response_body: parsed.ok ? parsed.data : responseBody,
        enabled: true,
      });
    },
    onSuccess: () => {
      message.success('Mock 规则已创建');
      setModalOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.rules(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const toggleMutation = useMutation({
    mutationFn: (ruleId: number) => mockingApi.toggleRule(projectId!, ruleId),
    onSuccess: () => {
      message.success('规则状态已切换');
      void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.rules(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState onGoProjects={() => navigate('/workspace/projects')} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="Mock 服务"
        subtitle="配置路径匹配规则、状态码、模拟延迟与 JSON 响应体，并查看实时调用命中日志"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setModalOpen(true)}>
            新建 Mock 规则
          </Button>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'rules',
              label: `Mock 规则 (${rulesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={rulesQuery.isFetching}
                  dataSource={rulesQuery.data ?? []}
                  columns={[
                    { title: '规则名称', dataIndex: 'name' },
                    { title: '方法', dataIndex: 'method', width: 80, render: (v: string) => <MethodTag method={v} /> },
                    { title: '路径模式', dataIndex: 'path_pattern' },
                    { title: '状态码', dataIndex: 'response_status', width: 85, render: (v: number) => <Tag>{v}</Tag> },
                    { title: '延迟 (ms)', dataIndex: 'delay_ms', width: 90 },
                    {
                      title: '启用状态',
                      dataIndex: 'enabled',
                      width: 90,
                      render: (v: boolean, r) => (
                        <Switch checked={v} size="small" onChange={() => toggleMutation.mutate(r.id)} />
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'logs',
              label: `命中日志 (${logsQuery.data?.length ?? 0})`,
              children: (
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
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建 Mock 规则"
        open={modalOpen}
        width={640}
        onCancel={() => setModalOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnClose
      >
        <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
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
    </div>
  );
}
