/**
 * 流水线 MCP 接入页面（唯一接入管理入口）。
 *
 * 支持在当前业务项目下管理多个 MCP 连接（首期面向 Jenkins MCP Server，同时保留自定义 MCP
 * 模板与工具映射扩展能力）。页面分别展示「连接成功」与「可执行流水线」，连接测试仅做握手与
 * 只读工具发现，绝不触发构建。明文凭据只在提交时上传，编辑留空沿用原加密值。
 */
import {
  Alert,
  App,
  Button,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { automationApi } from '@/features/automation/api/automation';
import type {
  AutomationIntegration,
  McpAuthType,
  McpServerProfile,
} from '@/features/automation/contracts';
import { useConsoleScope } from '@/app/providers/ConsoleScopeProvider';
import { getErrorMessage } from '@/shared/api/client';
import { PageContainer } from '@/shared/ui/PageState';
import { ResourceTable } from '@/shared/ui/ResourceTable';
import { sequenceColumn } from '@/shared/lib/sequence';
import { ProjectRequired, providerLabel } from '@/pages/console/AutomationCenter/shared';

interface IntegrationFormValues {
  name: string;
  mcp_server_profile: McpServerProfile;
  mcp_endpoint: string;
  mcp_auth_type: McpAuthType;
  mcp_username?: string;
  mcp_secret?: string;
  mcp_tool_mapping_text?: string;
  default_timeout_seconds?: number;
  enabled?: boolean;
}

const AUTH_TYPE_LABEL: Record<string, string> = {
  basic: '用户名 + API Token',
  bearer: 'Bearer Token',
  none: '匿名',
};

/** 渲染「连接状态」标签。 */
function renderConnectionStatus(row: AutomationIntegration) {
  if (row.provider_type !== 'MCP' || row.connection_status === 'archived') {
    return <Tag>已归档</Tag>;
  }
  if (row.connection_status === 'connected') {
    return <Tag color="success">连接成功</Tag>;
  }
  if (row.connection_status === 'error') {
    return (
      <Tooltip title={row.last_error || '连接失败'}>
        <Tag color="error">连接失败</Tag>
      </Tooltip>
    );
  }
  return <Tag color="default">未检测</Tag>;
}

/** 渲染「可执行流水线」状态与缺失工具明细。 */
function renderExecutableStatus(row: AutomationIntegration) {
  if (row.provider_type !== 'MCP') {
    return <Typography.Text type="secondary">已停用</Typography.Text>;
  }
  if (row.connection_status !== 'connected') {
    return <Typography.Text type="secondary">待检测</Typography.Text>;
  }
  if (row.executable_ready) {
    const optional = row.capabilities?.optional_capabilities;
    return (
      <Space size={4} wrap>
        <Tag color="blue">可执行流水线</Tag>
        {optional?.console_log && <Tag>日志</Tag>}
        {optional?.stop_build && <Tag>取消</Tag>}
      </Space>
    );
  }
  const missing = row.capabilities?.missing_required_tools || [];
  return (
    <Tooltip title={missing.length ? `缺少必需工具：${missing.join('、')}` : '缺少流水线执行必需工具'}>
      <Tag color="warning">不可执行（缺 {missing.length || 1} 项）</Tag>
    </Tooltip>
  );
}

/** 流水线 MCP 接入管理页。 */
export function ConsoleAutomationIntegrationPage() {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const { currentProjectId } = useConsoleScope();
  const [open, setOpen] = useState(false);
  const [formKey, setFormKey] = useState(0);
  const [editing, setEditing] = useState<AutomationIntegration | null>(null);
  const [inspectRow, setInspectRow] = useState<AutomationIntegration | null>(null);
  const [testingId, setTestingId] = useState<number | null>(null);
  const [form] = Form.useForm<IntegrationFormValues>();
  const authType = Form.useWatch('mcp_auth_type', form) || 'basic';

  const listQuery = useQuery({
    queryKey: ['automation-integrations', currentProjectId],
    queryFn: () => automationApi.listIntegrations(currentProjectId!),
    enabled: currentProjectId != null,
  });

  const save = useMutation({
    mutationFn: (values: IntegrationFormValues) => {
      let toolMapping: Record<string, unknown> | undefined;
      if (values.mcp_tool_mapping_text && values.mcp_tool_mapping_text.trim()) {
        try {
          const parsed = JSON.parse(values.mcp_tool_mapping_text);
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
            throw new Error('工具映射必须是 JSON 对象');
          }
          toolMapping = parsed as Record<string, unknown>;
        } catch (err) {
          throw new Error(err instanceof Error ? err.message : '工具映射 JSON 格式不正确');
        }
      } else if (editing) {
        toolMapping = {};
      }
      const payload: Record<string, unknown> = {
        name: values.name,
        mcp_server_profile: values.mcp_server_profile,
        mcp_endpoint: values.mcp_endpoint,
        mcp_auth_type: values.mcp_auth_type,
        mcp_username: values.mcp_auth_type === 'basic' ? values.mcp_username : undefined,
        mcp_secret: values.mcp_secret || undefined,
        mcp_tool_mapping: toolMapping,
        default_timeout_seconds: values.default_timeout_seconds,
        enabled: values.enabled,
      };
      if (!payload.mcp_secret) delete payload.mcp_secret;
      if (!editing) {
        payload.provider_type = 'MCP';
        return automationApi.createIntegration(currentProjectId!, payload);
      }
      return automationApi.updateIntegration(editing.id, payload);
    },
    onSuccess: () => {
      message.success(editing ? 'MCP 连接已更新' : 'MCP 连接已创建');
      setOpen(false);
      queryClient.invalidateQueries({ queryKey: ['automation-integrations'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '保存失败')),
  });

  const toggleEnabled = useMutation({
    mutationFn: (row: AutomationIntegration) =>
      automationApi.updateIntegration(row.id, { enabled: !row.enabled }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['automation-integrations'] }),
    onError: (error) => message.error(getErrorMessage(error, '状态更新失败')),
  });

  const test = useMutation({
    mutationFn: (row: AutomationIntegration) => {
      setTestingId(row.id);
      return automationApi.testConnection(row.id);
    },
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['automation-integrations'] });
      if (result.executable_ready) {
        message.success(
          result.service_version
            ? `${result.message}（服务版本 ${result.service_version}）`
            : result.message,
        );
      } else {
        message.warning(result.message);
      }
    },
    onError: (error) => {
      queryClient.invalidateQueries({ queryKey: ['automation-integrations'] });
      message.error(getErrorMessage(error, '连接测试失败'));
    },
    onSettled: () => setTestingId(null),
  });

  /** 打开新建连接弹窗，默认选择 Jenkins MCP 模板与用户名 + API Token 认证。 */
  const openCreate = () => {
    setEditing(null);
    setFormKey((k) => k + 1);
    setOpen(true);
    setTimeout(() => {
      form.setFieldsValue({
        mcp_server_profile: 'jenkins',
        mcp_auth_type: 'basic',
        default_timeout_seconds: 3600,
        enabled: true,
      });
    }, 0);
  };

  /** 打开编辑弹窗，仅回填非敏感配置，凭据留空表示沿用原加密值。 */
  const openEdit = (row: AutomationIntegration) => {
    if (row.provider_type !== 'MCP') return;
    setEditing(row);
    setFormKey((k) => k + 1);
    setOpen(true);
    setTimeout(() => {
      form.setFieldsValue({
        name: row.name,
        mcp_server_profile: row.mcp_server_profile || 'jenkins',
        mcp_endpoint: row.mcp_endpoint || '',
        mcp_auth_type: row.mcp_auth_type || 'basic',
        mcp_username: row.mcp_username || undefined,
        mcp_tool_mapping_text:
          row.mcp_tool_mapping && Object.keys(row.mcp_tool_mapping).length > 0
            ? JSON.stringify(row.mcp_tool_mapping, null, 2)
            : '',
        default_timeout_seconds: row.default_timeout_seconds,
        enabled: row.enabled,
      });
    }, 0);
  };

  return (
    <PageContainer>
      <ProjectRequired projectId={currentProjectId} />
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="同一项目可配置多个流水线 MCP 连接（如个人 Jenkins 与后续公司平台）。请先在项目出站白名单中添加目标主机，再执行连接测试。连接测试仅做握手与工具发现，不会触发构建。"
      />
      <Space style={{ marginBottom: 16 }}>
        <Button type="primary" disabled={currentProjectId == null} onClick={openCreate}>
          新建流水线 MCP 连接
        </Button>
      </Space>
      <ResourceTable
        rowKey={(row) => row.id}
        loading={listQuery.isFetching}
        dataSource={listQuery.data?.items || []}
        total={listQuery.data?.total || 0}
        pagination={{ page: 1, page_size: 100 }}
        onPaginationChange={() => undefined}
        columns={[
          sequenceColumn<AutomationIntegration>({ page: 1, pageSize: 100 }),
          { title: '连接名称', dataIndex: 'name' },
          {
            title: '类型',
            render: (_v, row: AutomationIntegration) =>
              row.provider_type === 'MCP' ? (
                <Tag color="geekblue">{providerLabel(row.provider_type, row.mcp_server_profile)}</Tag>
              ) : (
                <Tag>{providerLabel(row.provider_type)}</Tag>
              ),
          },
          {
            title: 'MCP 地址',
            dataIndex: 'mcp_endpoint',
            ellipsis: true,
            render: (value: string | null) => value || '-',
          },
          {
            title: '认证方式',
            render: (_v, row: AutomationIntegration) =>
              row.provider_type !== 'MCP' ? (
                '-'
              ) : (
                <Space size={4}>
                  <span>{AUTH_TYPE_LABEL[row.mcp_auth_type] || row.mcp_auth_type}</span>
                  {row.mcp_auth_type !== 'none' &&
                    (row.secret_configured ? <Tag color="green">已配置</Tag> : <Tag>未配置</Tag>)}
                </Space>
              ),
          },
          {
            title: '连接状态',
            render: (_v, row: AutomationIntegration) => renderConnectionStatus(row),
          },
          {
            title: '可执行流水线',
            render: (_v, row: AutomationIntegration) => renderExecutableStatus(row),
          },
          {
            title: '最近检测',
            dataIndex: 'last_checked_at',
            render: (value: string | null) => (value ? new Date(value).toLocaleString() : '-'),
          },
          {
            title: '启用',
            render: (_v, row: AutomationIntegration) => (
              <Switch
                checked={row.enabled}
                size="small"
                disabled={row.provider_type !== 'MCP'}
                loading={toggleEnabled.isPending}
                onChange={() => toggleEnabled.mutate(row)}
              />
            ),
          },
          {
            title: '操作',
            render: (_v, row: AutomationIntegration) => (
              <Space>
                <Button
                  size="small"
                  disabled={row.provider_type !== 'MCP'}
                  loading={testingId === row.id}
                  onClick={() => test.mutate(row)}
                >
                  测试连接
                </Button>
                <Button
                  size="small"
                  disabled={row.provider_type !== 'MCP'}
                  onClick={() => setInspectRow(row)}
                >
                  能力详情
                </Button>
                <Button
                  size="small"
                  disabled={row.provider_type !== 'MCP'}
                  onClick={() => openEdit(row)}
                >
                  编辑
                </Button>
                <Button
                  size="small"
                  danger
                  onClick={() =>
                    modal.confirm({
                      title: '将该连接移入回收站？',
                      content: '仍被自动化项目引用时会拒绝删除，历史执行与报告不受影响。',
                      onOk: async () => {
                        await automationApi.deleteIntegration(row.id);
                        queryClient.invalidateQueries({ queryKey: ['automation-integrations'] });
                      },
                    })
                  }
                >
                  删除
                </Button>
              </Space>
            ),
          },
        ]}
      />

      <Modal
        title={editing ? '编辑流水线 MCP 连接' : '新建流水线 MCP 连接'}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={save.isPending}
        width={620}
        destroyOnHidden
      >
        <Form<IntegrationFormValues>
          key={formKey}
          form={form}
          layout="vertical"
          onFinish={(values) => save.mutate(values)}
        >
          <Form.Item name="name" label="连接名称" rules={[{ required: true, message: '请填写连接名称' }]}>
            <Input placeholder="例如：个人 Jenkins MCP" />
          </Form.Item>
          <Form.Item name="mcp_server_profile" label="平台模板" rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'jenkins', label: 'Jenkins MCP（标准 Jenkins MCP Server 插件）' },
                { value: 'custom', label: '自定义 MCP（兼容其他或公司流水线平台）' },
              ]}
            />
          </Form.Item>
          <Form.Item
            name="mcp_endpoint"
            label="MCP Streamable HTTP 地址"
            rules={[
              { required: true, message: '请填写 MCP 地址' },
              {
                validator: async (_rule, value: string) => {
                  if (!value) return;
                  try {
                    const parsed = new URL(value.trim());
                    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash) {
                      throw new Error('invalid');
                    }
                  } catch {
                    throw new Error('请输入有效的 HTTP/HTTPS 地址，且不能包含账号密码、查询参数或片段');
                  }
                },
              },
            ]}
          >
            <Input placeholder="https://jenkins.example.com/mcp-server/mcp" />
          </Form.Item>
          <Form.Item name="mcp_auth_type" label="认证方式" rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'basic', label: '用户名 + API Token（Basic，Jenkins 推荐）' },
                { value: 'bearer', label: 'Bearer Token' },
                { value: 'none', label: '匿名（无需认证）' },
              ]}
            />
          </Form.Item>
          {authType === 'basic' && (
            <Form.Item
              name="mcp_username"
              label="Jenkins 用户名"
              rules={[{ required: true, message: '请填写用户名' }]}
            >
              <Input placeholder="Jenkins 登录用户名" autoComplete="off" />
            </Form.Item>
          )}
          {authType !== 'none' && (
            <Form.Item
              name="mcp_secret"
              label={authType === 'basic' ? 'API Token' : 'Bearer Token'}
              rules={!editing ? [{ required: true, message: '请填写凭据令牌' }] : []}
            >
              <Input.Password
                placeholder={
                  editing?.secret_configured ? '已加密保存；留空表示沿用原凭据' : '输入访问令牌（加密保存）'
                }
                autoComplete="new-password"
              />
            </Form.Item>
          )}
          <Form.Item
            name="mcp_tool_mapping_text"
            label="自定义工具映射 JSON（可选，扩展其他平台时填写）"
            extra="留空自动按 Jenkins MCP 默认工具匹配；可覆盖 list_jobs / trigger_build / get_queue_item / get_build / get_build_log / stop_build。"
          >
            <Input.TextArea
              rows={3}
              placeholder='例如：{"trigger_build": {"tool": "triggerBuild", "params": {"job": "jobFullName"}}}'
            />
          </Form.Item>
          <Form.Item name="default_timeout_seconds" label="默认超时（秒，60-10800）">
            <InputNumber min={60} max={10800} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="enabled" label="启用连接" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={inspectRow ? `能力与工具详情：${inspectRow.name}` : '能力与工具详情'}
        open={inspectRow != null}
        onCancel={() => setInspectRow(null)}
        footer={null}
        width={680}
        destroyOnHidden
      >
        {inspectRow && (
          <Space direction="vertical" style={{ width: '100%' }} size={12}>
            <Space>
              <span>连接状态：</span>
              {renderConnectionStatus(inspectRow)}
              <span>可执行状态：</span>
              {renderExecutableStatus(inspectRow)}
            </Space>
            {inspectRow.last_error && (
              <Alert type="warning" showIcon message={inspectRow.last_error} />
            )}
            {(inspectRow.capabilities?.missing_required_tools || []).length > 0 && (
              <Alert
                type="error"
                showIcon
                message="缺少流水线执行必需工具"
                description={(inspectRow.capabilities.missing_required_tools || []).join('；')}
              />
            )}
            <div>
              <Typography.Text strong>已发现工具（{inspectRow.discovered_tools.length}）：</Typography.Text>
              <div style={{ marginTop: 8 }}>
                {inspectRow.discovered_tools.length === 0 ? (
                  <Typography.Text type="secondary">暂无发现记录，请先点击「测试连接」。</Typography.Text>
                ) : (
                  <Space wrap>
                    {inspectRow.discovered_tools.map((tool) => (
                      <Tooltip key={tool.name} title={tool.description || '无描述'}>
                        <Tag>{tool.name}</Tag>
                      </Tooltip>
                    ))}
                  </Space>
                )}
              </div>
            </div>
          </Space>
        )}
      </Modal>
    </PageContainer>
  );
}
