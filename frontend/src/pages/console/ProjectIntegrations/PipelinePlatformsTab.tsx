/**
 * 项目集成 → 流水线平台页签。
 *
 * 使用面向业务的文案（「添加流水线平台」「测试连接」），列表聚焦平台名称、类型、连接状态与执行能力；
 * MCP 服务地址、认证方式、已发现工具与诊断详情收进详情抽屉。
 * 明确区分「可以连接」与「有权触发构建」，测试连接只执行握手与能力发现，绝不触发构建。
 */
import {
  Alert,
  App,
  Button,
  Descriptions,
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
import { getErrorMessage } from '@/shared/api/client';
import { DetailDrawer } from '@/shared/ui/DetailDrawer';
import { ResourceTable } from '@/shared/ui/ResourceTable';
import { sequenceColumn } from '@/shared/lib/sequence';
import { providerLabel } from '@/pages/console/AutomationCenter/shared';

interface PlatformFormValues {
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
  basic: '用户名 + API Token（Basic）',
  bearer: 'Bearer Token',
  none: '匿名（无需认证）',
};

/** 渲染「连接状态」标签：仅表示握手与连通结果，不代表有权触发构建。 */
function renderConnectionStatus(row: AutomationIntegration) {
  if (row.provider_type !== 'MCP' || row.connection_status === 'archived') {
    return <Tag>已归档</Tag>;
  }
  if (row.connection_status === 'connected') {
    return <Tag color="success">可以连接</Tag>;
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

/** 渲染「执行能力」标签：明确区分「可以连接」与「有权触发构建」。 */
function renderExecutionCapability(row: AutomationIntegration) {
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
        <Tag color="blue">有权触发构建</Tag>
        {optional?.console_log && <Tag>日志</Tag>}
        {optional?.stop_build && <Tag>取消</Tag>}
      </Space>
    );
  }
  const missing = row.capabilities?.missing_required_tools || [];
  return (
    <Tooltip
      title={
        missing.length
          ? `仅可连接，缺少触发/跟踪构建能力或权限：${missing.join('、')}`
          : '仅可连接，无权触发构建'
      }
    >
      <Tag color="warning">无权触发构建（缺 {missing.length || 1} 项）</Tag>
    </Tooltip>
  );
}

/** 流水线平台管理页签组件。 */
export function PipelinePlatformsTab({ projectId }: { projectId: number | null }) {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [formKey, setFormKey] = useState(0);
  const [editing, setEditing] = useState<AutomationIntegration | null>(null);
  const [inspectRow, setInspectRow] = useState<AutomationIntegration | null>(null);
  const [testingId, setTestingId] = useState<number | null>(null);
  const [form] = Form.useForm<PlatformFormValues>();
  const authType = Form.useWatch('mcp_auth_type', form) || 'basic';

  const listQuery = useQuery({
    queryKey: ['automation-integrations', projectId],
    queryFn: () => automationApi.listIntegrations(projectId!),
    enabled: projectId != null,
  });

  const save = useMutation({
    mutationFn: (values: PlatformFormValues) => {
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
        return automationApi.createIntegration(projectId!, payload);
      }
      return automationApi.updateIntegration(editing.id, payload);
    },
    onSuccess: (saved) => {
      message.success(editing ? '流水线平台已更新' : '流水线平台已添加');
      setOpen(false);
      if (inspectRow && inspectRow.id === saved.id) setInspectRow(saved);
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

  /** 打开添加流水线平台弹窗，默认面向 Jenkins。 */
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

  /** 打开编辑弹窗，仅回填非敏感字段，凭据留空表示沿用原密文。 */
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
    <>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="项目级流水线平台接入（Jenkins 及后续公司平台）"
        description="同一项目可配置多个流水线平台连接，项目成员手动触发测试走项目执行权限，仅需在此配置一次（无需在管理后台「Agent MCP 工具」重复登记）。测试连接只执行握手与能力发现，不会触发构建；Jenkins 拉取代码所用凭据仍由 Jenkins 自身管理。"
      />
      <Space style={{ marginBottom: 16 }}>
        <Button type="primary" disabled={projectId == null} onClick={openCreate}>
          添加流水线平台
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
          { title: '平台名称', dataIndex: 'name' },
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
            title: '连接状态',
            render: (_v, row: AutomationIntegration) => renderConnectionStatus(row),
          },
          {
            title: '执行能力',
            render: (_v, row: AutomationIntegration) => renderExecutionCapability(row),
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
                <Button size="small" onClick={() => setInspectRow(row)}>
                  详情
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
                      title: '将该流水线平台移入回收站？',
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
        title={editing ? '编辑流水线平台' : '添加流水线平台'}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={save.isPending}
        width={620}
        destroyOnHidden
      >
        <Form<PlatformFormValues>
          key={formKey}
          form={form}
          layout="vertical"
          onFinish={(values) => save.mutate(values)}
        >
          <Form.Item name="name" label="平台名称" rules={[{ required: true, message: '请填写平台名称' }]}>
            <Input placeholder="例如：个人 Jenkins 执行节点" />
          </Form.Item>
          <Form.Item name="mcp_server_profile" label="平台类型" rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'jenkins', label: 'Jenkins（Jenkins MCP Server 插件）' },
                { value: 'custom', label: '兼容流水线平台（自定义工具映射）' },
              ]}
            />
          </Form.Item>
          <Form.Item
            name="mcp_endpoint"
            label="服务接入地址（MCP Streamable HTTP）"
            extra="请先在项目出站白名单中放行目标主机与端口；Jenkins 默认路径通常为 /mcp-server/mcp。"
            rules={[
              { required: true, message: '请填写服务接入地址' },
              {
                validator: async (_rule, value: string) => {
                  if (!value) return;
                  try {
                    const parsed = new URL(value.trim());
                    if (
                      !['http:', 'https:'].includes(parsed.protocol) ||
                      parsed.username ||
                      parsed.password ||
                      parsed.search ||
                      parsed.hash
                    ) {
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
                { value: 'basic', label: '用户名 + API Token（Jenkins 推荐）' },
                { value: 'bearer', label: 'Bearer Token' },
                { value: 'none', label: '匿名（无需认证）' },
              ]}
            />
          </Form.Item>
          {authType === 'basic' && (
            <Form.Item
              name="mcp_username"
              label="用户名"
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
              extra="仅用于平台调用流水线服务，加密保存；Jenkins 拉代码凭据由 Jenkins 自身管理。"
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
            label="高级：自定义工具映射 JSON（可选）"
            extra="Jenkins 留空即可自动匹配；后续接入公司平台时可覆盖 list_jobs / get_job / trigger_build / get_queue_item / get_build / get_build_log / stop_build。"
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

      <DetailDrawer
        title={inspectRow ? `${inspectRow.name} · 连接与诊断详情` : '连接与诊断详情'}
        open={inspectRow != null}
        onClose={() => setInspectRow(null)}
        width={720}
        dirty={false}
        extra={
          inspectRow ? (
            <Space>
              {renderConnectionStatus(inspectRow)}
              {renderExecutionCapability(inspectRow)}
            </Space>
          ) : null
        }
      >
        {inspectRow && (
          <Space direction="vertical" style={{ width: '100%' }} size={16}>
            <Descriptions column={2} size="small" bordered>
              <Descriptions.Item label="平台类型">
                {providerLabel(inspectRow.provider_type, inspectRow.mcp_server_profile)}
              </Descriptions.Item>
              <Descriptions.Item label="默认超时">
                {inspectRow.default_timeout_seconds} 秒
              </Descriptions.Item>
              <Descriptions.Item label="MCP 地址" span={2}>
                {inspectRow.mcp_endpoint ? (
                  <Typography.Text copyable>{inspectRow.mcp_endpoint}</Typography.Text>
                ) : (
                  '-'
                )}
              </Descriptions.Item>
              <Descriptions.Item label="认证方式">
                {inspectRow.provider_type === 'MCP'
                  ? AUTH_TYPE_LABEL[inspectRow.mcp_auth_type] || inspectRow.mcp_auth_type
                  : '已归档'}
              </Descriptions.Item>
              <Descriptions.Item label="凭据状态">
                {inspectRow.provider_type !== 'MCP' ? (
                  '-'
                ) : inspectRow.mcp_auth_type === 'none' ? (
                  '无需凭据'
                ) : inspectRow.secret_configured ? (
                  <Tag color="green">
                    已加密保存{inspectRow.mcp_username ? `（${inspectRow.mcp_username}）` : ''}
                  </Tag>
                ) : (
                  <Tag color="warning">未配置</Tag>
                )}
              </Descriptions.Item>
              <Descriptions.Item label="服务端信息">
                {inspectRow.capabilities?.server_name
                  ? `${inspectRow.capabilities.server_name}${inspectRow.capabilities.server_version ? ` v${inspectRow.capabilities.server_version}` : ''}`
                  : '-'}
              </Descriptions.Item>
              <Descriptions.Item label="最近检测">
                {inspectRow.last_checked_at
                  ? new Date(inspectRow.last_checked_at).toLocaleString()
                  : '未检测'}
              </Descriptions.Item>
            </Descriptions>

            {inspectRow.last_error && (
              <Alert type="warning" showIcon message="诊断信息" description={inspectRow.last_error} />
            )}

            {(inspectRow.capabilities?.missing_required_tools || []).length > 0 && (
              <Alert
                type="error"
                showIcon
                message="可以连接，但缺少触发/跟踪构建所需能力或权限"
                description={(inspectRow.capabilities.missing_required_tools || []).join('；')}
              />
            )}

            <div>
              <Typography.Text strong>
                已发现能力工具（{inspectRow.discovered_tools.length}）：
              </Typography.Text>
              <div style={{ marginTop: 8 }}>
                {inspectRow.discovered_tools.length === 0 ? (
                  <Typography.Text type="secondary">
                    暂无发现记录，请先点击「测试连接」。测试连接仅做握手与能力发现，不会触发构建。
                  </Typography.Text>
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
      </DetailDrawer>
    </>
  );
}
