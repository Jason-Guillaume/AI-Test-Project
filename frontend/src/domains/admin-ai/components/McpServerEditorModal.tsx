/**
 * MCP Server 注册与编辑弹窗（支持传输协议、端点 URL、认证凭据、超时、白名单与 Stdio 策略）。
 */
import { useQuery } from '@tanstack/react-query';
import { Col, Form, Input, InputNumber, Modal, Row, Select, Switch } from 'antd';
import { useEffect } from 'react';
import { adminAiApi } from '../api/adminAiApi';
import { queryKeys } from '@/shared/api/queryKeys';
import type { McpServerOut, Schemas } from '@/shared/api/types';

interface McpFormValues {
  name: string;
  transport: 'stdio' | 'streamable_http' | 'sse';
  endpoint_url: string;
  command: string;
  args_json: string[];
  env_keys_json: string[];
  credential_id?: number | null;
  allowed_tools: string[];
  required_role: 'viewer' | 'tester' | 'owner';
  allow_command_execution: boolean;
  timeout_seconds: number;
  enabled: boolean;
}

export function McpServerEditorModal({
  open,
  projectId,
  editingServer,
  loading,
  onCancel,
  onCreate,
  onUpdate,
}: {
  open: boolean;
  projectId: number;
  editingServer: McpServerOut | null;
  loading: boolean;
  onCancel: () => void;
  onCreate: (payload: Schemas['McpServerCreate']) => void;
  onUpdate: (serverId: number, payload: Schemas['McpServerUpdate']) => void;
}) {
  const [form] = Form.useForm<McpFormValues>();
  const transport = Form.useWatch('transport', form) ?? 'streamable_http';

  const credentialsQuery = useQuery({
    queryKey: queryKeys.projects.credentials(projectId),
    queryFn: () => adminAiApi.listProjectCredentials(projectId),
    enabled: Boolean(open && projectId),
  });

  useEffect(() => {
    if (!open) return;
    if (editingServer) {
      form.setFieldsValue({
        name: editingServer.name,
        transport: (editingServer.transport as McpFormValues['transport']) || 'streamable_http',
        endpoint_url: editingServer.endpoint_url ?? '',
        command: editingServer.command ?? '',
        args_json: editingServer.args_json ?? [],
        env_keys_json: editingServer.env_keys_json ?? [],
        credential_id: editingServer.credential_id ?? undefined,
        allowed_tools: editingServer.allowed_tools ?? [],
        required_role: (editingServer.required_role as McpFormValues['required_role']) || 'tester',
        allow_command_execution: Boolean(editingServer.allow_command_execution),
        timeout_seconds: editingServer.timeout_seconds ?? 30,
        enabled: editingServer.enabled,
      });
    } else {
      form.resetFields();
      form.setFieldsValue({
        transport: 'streamable_http',
        endpoint_url: '',
        command: '',
        args_json: [],
        env_keys_json: [],
        allowed_tools: [],
        required_role: 'tester',
        allow_command_execution: false,
        timeout_seconds: 30,
        enabled: true,
      });
    }
  }, [open, editingServer, form]);

  const handleFinish = (v: McpFormValues) => {
    if (editingServer) {
      onUpdate(editingServer.id, {
        name: v.name.trim(),
        transport: v.transport,
        endpoint_url: v.endpoint_url?.trim() ?? '',
        command: v.command?.trim() ?? '',
        args_json: v.args_json ?? [],
        env_keys_json: v.env_keys_json ?? [],
        credential_id: v.credential_id ?? null,
        allowed_tools: v.allowed_tools ?? [],
        required_role: v.required_role,
        allow_command_execution: Boolean(v.allow_command_execution),
        timeout_seconds: v.timeout_seconds,
        enabled: Boolean(v.enabled),
      });
    } else {
      onCreate({
        name: v.name.trim(),
        transport: v.transport,
        endpoint_url: v.endpoint_url?.trim() ?? '',
        command: v.command?.trim() ?? '',
        args_json: v.args_json ?? [],
        env_keys_json: v.env_keys_json ?? [],
        credential_id: v.credential_id ?? null,
        allowed_tools: v.allowed_tools ?? [],
        disabled_tools: [],
        required_role: v.required_role,
        allow_command_execution: Boolean(v.allow_command_execution),
        timeout_seconds: v.timeout_seconds,
        enabled: Boolean(v.enabled),
      });
    }
  };

  return (
    <Modal
      title={editingServer ? `编辑 MCP Server · ${editingServer.name}` : '注册 MCP Server'}
      open={open}
      width={680}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={handleFinish}>
        <Row gutter={12}>
          <Col span={14}>
            <Form.Item name="name" label="服务名称" rules={[{ required: true, message: '请输入名称' }]}>
              <Input placeholder="例如：internal-test-mcp" />
            </Form.Item>
          </Col>
          <Col span={10}>
            <Form.Item name="transport" label="传输协议">
              <Select
                options={[
                  { value: 'streamable_http', label: 'Streamable HTTP' },
                  { value: 'sse', label: 'SSE' },
                  { value: 'stdio', label: 'Stdio (受控白名单)' },
                ]}
              />
            </Form.Item>
          </Col>
        </Row>

        {transport !== 'stdio' ? (
          <>
            <Form.Item name="endpoint_url" label="服务地址 (HTTP / SSE Endpoint)">
              <Input placeholder="http://127.0.0.1:9000/mcp" />
            </Form.Item>
            <Form.Item
              name="credential_id"
              label="认证凭据（自动注入 Authorization 请求头）"
              extra="后端解密项目凭据后在服务端注入 Bearer 请求头，前端不保存明文密钥。"
            >
              <Select
                allowClear
                placeholder="可选：选择项目加密凭据"
                loading={credentialsQuery.isFetching}
                options={(credentialsQuery.data ?? []).map((c) => ({
                  value: c.id,
                  label: `${c.name} (${c.kind})`,
                }))}
              />
            </Form.Item>
          </>
        ) : (
          <>
            <Row gutter={12}>
              <Col span={14}>
                <Form.Item name="command" label="受控本地命令 (仅 stdio 白名单)">
                  <Input placeholder="例如：uvx / npx" />
                </Form.Item>
              </Col>
              <Col span={10}>
                <Form.Item name="allow_command_execution" label="允许执行受控命令" valuePropName="checked">
                  <Switch />
                </Form.Item>
              </Col>
            </Row>
            <Row gutter={12}>
              <Col span={12}>
                <Form.Item name="args_json" label="命令参数 (args)">
                  <Select mode="tags" placeholder="输入参数后回车" />
                </Form.Item>
              </Col>
              <Col span={12}>
                <Form.Item name="env_keys_json" label="透传环境变量键名 (env_keys)">
                  <Select mode="tags" placeholder="输入安全环境变量名" />
                </Form.Item>
              </Col>
            </Row>
          </>
        )}

        <Row gutter={12}>
          <Col span={8}>
            <Form.Item name="required_role" label="最低调用角色">
              <Select
                options={[
                  { value: 'viewer', label: '只读成员 (viewer)' },
                  { value: 'tester', label: '测试工程师 (tester)' },
                  { value: 'owner', label: '项目维护者 (owner)' },
                ]}
              />
            </Form.Item>
          </Col>
          <Col span={8}>
            <Form.Item name="timeout_seconds" label="请求超时 (秒)">
              <InputNumber min={3} max={300} precision={0} className="atp-full-width" />
            </Form.Item>
          </Col>
          <Col span={8}>
            <Form.Item name="enabled" label="启用服务" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Col>
        </Row>

        <Form.Item name="allowed_tools" label="工具白名单（留空表示允许全部已发现且未禁用的工具）">
          <Select mode="tags" placeholder="输入允许暴露的工具名称后回车" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
