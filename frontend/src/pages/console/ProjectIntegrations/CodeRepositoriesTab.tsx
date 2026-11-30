/**
 * 项目集成 → 代码仓库页签（支持通用 Git HTTP 用户名/密码与云效 Codeup OpenAPI）。
 *
 * 功能范围：仓库绑定、连通访问测试、真实分支分页查询与默认分支选择；
 * 凭据隔离：此处保存的 Git 密码或 Codeup 令牌加密存储，用于本平台仓库查询与后续代码拉取。
 */
import {
  Alert,
  App,
  Button,
  Checkbox,
  Descriptions,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { automationApi } from '@/features/automation/api/automation';
import type { CodeBranch, CodeRepository, CodeRepositoryProvider } from '@/features/automation/contracts';
import { getErrorMessage } from '@/shared/api/client';
import { DetailDrawer } from '@/shared/ui/DetailDrawer';
import { ResourceTable } from '@/shared/ui/ResourceTable';
import { sequenceColumn } from '@/shared/lib/sequence';
import { repoProviderLabel, shortSha } from '@/pages/console/AutomationCenter/shared';

interface RepoFormValues {
  name: string;
  provider: CodeRepositoryProvider;
  api_base_url?: string;
  organization_id?: string;
  repository_id?: string;
  repository_url?: string;
  auth_username?: string;
  default_branch?: string;
  access_token?: string;
  clear_credentials?: boolean;
  enabled?: boolean;
}

/** 渲染代码仓库连通状态标签。 */
function renderRepoStatus(row: CodeRepository) {
  if (row.connection_status === 'connected') {
    return <Tag color="success">可访问</Tag>;
  }
  if (row.connection_status === 'error') {
    return (
      <Tooltip title={row.last_error || '访问失败'}>
        <Tag color="error">访问失败</Tag>
      </Tooltip>
    );
  }
  return <Tag color="default">未检测</Tag>;
}

/** 校验 HTTP/HTTPS 地址格式，禁止在 URL 中内嵌凭据、查询参数或片段。 */
async function validateHttpUrl(_rule: unknown, value?: string) {
  if (!value || !value.trim()) return;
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
}

/** 代码仓库管理页签组件。 */
export function CodeRepositoriesTab({ projectId }: { projectId: number | null }) {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [formKey, setFormKey] = useState(0);
  const [editing, setEditing] = useState<CodeRepository | null>(null);
  const [inspectRow, setInspectRow] = useState<CodeRepository | null>(null);
  const [testingId, setTestingId] = useState<number | null>(null);
  const [branchSearch, setBranchSearch] = useState('');
  const [branchPage, setBranchPage] = useState(1);
  const [form] = Form.useForm<RepoFormValues>();
  const watchedProvider = Form.useWatch('provider', form) || (editing?.provider === 'CODEUP' ? 'CODEUP' : 'GIT_HTTP');
  const watchedClearCredentials = Form.useWatch('clear_credentials', form) || false;

  const listQuery = useQuery({
    queryKey: ['automation-code-repositories', projectId],
    queryFn: () => automationApi.listRepositories(projectId!),
    enabled: projectId != null,
  });

  // 编辑已连通的仓库时，懒加载远端真实分支供选择默认分支。
  const editBranchesQuery = useQuery({
    queryKey: ['automation-code-repository-branches', editing?.id, 'all'],
    queryFn: () => automationApi.listBranches(editing!.id, { page: 1, per_page: 50, fetch_all: true }),
    enabled: open && editing != null && editing.enabled,
    retry: false,
  });

  // 详情抽屉内分页查询远端真实分支。
  const inspectBranchesQuery = useQuery({
    queryKey: ['automation-code-repository-branches', inspectRow?.id, branchPage, branchSearch],
    queryFn: () =>
      automationApi.listBranches(inspectRow!.id, {
        page: branchPage,
        per_page: 20,
        search: branchSearch.trim() || undefined,
      }),
    enabled: inspectRow != null && inspectRow.enabled,
    retry: false,
  });

  const save = useMutation({
    mutationFn: (values: RepoFormValues) => {
      const provider: CodeRepositoryProvider = editing
        ? (editing.provider === 'GIT_HTTP' ? 'GIT_HTTP' : 'CODEUP')
        : values.provider;
      const payload: Record<string, unknown> = {
        name: values.name,
        repository_url: values.repository_url || '',
        default_branch: values.default_branch || '',
        enabled: values.enabled,
      };
      if (provider === 'GIT_HTTP') {
        if (values.clear_credentials) {
          payload.clear_credentials = true;
        } else {
          payload.auth_username = values.auth_username || '';
          if (values.access_token) payload.access_token = values.access_token;
        }
      } else {
        payload.api_base_url = values.api_base_url || 'https://openapi-rdc.aliyuncs.com';
        payload.organization_id = values.organization_id || '';
        payload.repository_id = values.repository_id || '';
        if (values.access_token) payload.access_token = values.access_token;
      }
      if (!editing) {
        payload.provider = provider;
        return automationApi.createRepository(projectId!, payload);
      }
      return automationApi.updateRepository(editing.id, payload);
    },
    onSuccess: (saved) => {
      message.success(editing ? '代码仓库已更新' : '代码仓库已绑定，建议点击「测试连接」验证访问并识别默认分支');
      setOpen(false);
      if (inspectRow && inspectRow.id === saved.id) setInspectRow(saved);
      queryClient.invalidateQueries({ queryKey: ['automation-code-repositories'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '保存失败')),
  });

  const toggleEnabled = useMutation({
    mutationFn: (row: CodeRepository) =>
      automationApi.updateRepository(row.id, { enabled: !row.enabled }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['automation-code-repositories'] }),
    onError: (error) => message.error(getErrorMessage(error, '状态更新失败')),
  });

  const setDefaultBranch = useMutation({
    mutationFn: ({ id, branch }: { id: number; branch: string }) =>
      automationApi.updateRepository(id, { default_branch: branch }),
    onSuccess: (updated) => {
      message.success(`已将默认分支设为 ${updated.default_branch}`);
      if (inspectRow && inspectRow.id === updated.id) setInspectRow(updated);
      queryClient.invalidateQueries({ queryKey: ['automation-code-repositories'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '设置默认分支失败')),
  });

  const test = useMutation({
    mutationFn: (row: CodeRepository) => {
      setTestingId(row.id);
      return automationApi.testRepository(row.id);
    },
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['automation-code-repositories'] });
      if (result.needs_default_branch_selection) {
        message.warning(result.message);
      } else {
        message.success(result.message);
      }
    },
    onError: (error) => {
      queryClient.invalidateQueries({ queryKey: ['automation-code-repositories'] });
      message.error(getErrorMessage(error, '只读访问测试失败'));
    },
    onSettled: () => setTestingId(null),
  });

  /** 打开绑定代码仓库弹窗，默认选中通用 Git（HTTP 用户名/密码）。 */
  const openCreate = () => {
    setEditing(null);
    setFormKey((k) => k + 1);
    setOpen(true);
    setTimeout(() => {
      form.setFieldsValue({
        provider: 'GIT_HTTP',
        api_base_url: 'https://openapi-rdc.aliyuncs.com',
        clear_credentials: false,
        enabled: true,
      });
    }, 0);
  };

  /** 打开编辑弹窗，仅回填非敏感配置，密码/令牌留空表示沿用原密文。 */
  const openEdit = (row: CodeRepository) => {
    setEditing(row);
    setFormKey((k) => k + 1);
    setOpen(true);
    setTimeout(() => {
      form.setFieldsValue({
        name: row.name,
        provider: row.provider === 'GIT_HTTP' ? 'GIT_HTTP' : 'CODEUP',
        api_base_url: row.api_base_url || 'https://openapi-rdc.aliyuncs.com',
        organization_id: row.organization_id,
        repository_id: row.repository_id,
        repository_url: row.repository_url,
        auth_username: row.auth_username || '',
        default_branch: row.default_branch,
        clear_credentials: false,
        enabled: row.enabled,
      });
    }, 0);
  };

  /** 打开仓库详情与真实分支抽屉。 */
  const openInspect = (row: CodeRepository) => {
    setInspectRow(row);
    setBranchSearch('');
    setBranchPage(1);
  };

  const editBranchOptions = (editBranchesQuery.data?.items || []).map((branch) => ({
    value: branch.name,
    label: branch.default_branch
      ? `${branch.name}（远端默认 · ${branch.commit_short_sha}）`
      : `${branch.name}（${branch.commit_short_sha}）`,
  }));

  return (
    <>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="项目代码仓库接入（支持通用 Git HTTP 用户名/密码 与 云效 Codeup OpenAPI）"
        description="使用通用 Git（HTTP）模式仅需填写仓库地址与用户名/密码（公开仓库可留空），无需组织 ID、仓库标识或创建个人访问令牌；测试连接后自动识别默认分支并实时查询远端真实分支，可直接用于自动化项目与后续代码拉取。"
      />
      <Space style={{ marginBottom: 16 }}>
        <Button type="primary" disabled={projectId == null} onClick={openCreate}>
          绑定代码仓库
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
          sequenceColumn<CodeRepository>({ page: 1, pageSize: 100 }),
          { title: '仓库名称', dataIndex: 'name' },
          {
            title: '代码平台',
            render: (_v, row: CodeRepository) => (
              <Tag color="cyan">{repoProviderLabel(row.provider)}</Tag>
            ),
          },
          {
            title: '默认分支',
            render: (_v, row: CodeRepository) =>
              row.default_branch ? (
                <Space size={4}>
                  <Tag color="blue">{row.default_branch}</Tag>
                  {row.remote_default_branch && row.remote_default_branch === row.default_branch && (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      远端默认
                    </Typography.Text>
                  )}
                </Space>
              ) : (
                <Tag color="warning">待选择</Tag>
              ),
          },
          {
            title: '连接状态',
            render: (_v, row: CodeRepository) => renderRepoStatus(row),
          },
          {
            title: '最近检测',
            dataIndex: 'last_checked_at',
            render: (value: string | null) => (value ? new Date(value).toLocaleString() : '-'),
          },
          {
            title: '启用',
            render: (_v, row: CodeRepository) => (
              <Switch
                checked={row.enabled}
                size="small"
                loading={toggleEnabled.isPending}
                onChange={() => toggleEnabled.mutate(row)}
              />
            ),
          },
          {
            title: '操作',
            render: (_v, row: CodeRepository) => (
              <Space>
                <Button
                  size="small"
                  loading={testingId === row.id}
                  onClick={() => test.mutate(row)}
                >
                  测试连接
                </Button>
                <Button size="small" onClick={() => openInspect(row)}>
                  分支与详情
                </Button>
                <Button size="small" onClick={() => openEdit(row)}>
                  编辑
                </Button>
                <Button
                  size="small"
                  danger
                  onClick={() =>
                    modal.confirm({
                      title: '将该代码仓库移入回收站？',
                      content: '若仍有自动化项目绑定该仓库，删除将被拒绝；历史执行与报告不受影响。',
                      onOk: async () => {
                        await automationApi.deleteRepository(row.id);
                        queryClient.invalidateQueries({ queryKey: ['automation-code-repositories'] });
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
        title={editing ? '编辑代码仓库' : '绑定代码仓库'}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={save.isPending}
        width={620}
        destroyOnHidden
      >
        <Form<RepoFormValues>
          key={formKey}
          form={form}
          layout="vertical"
          onFinish={(values) => save.mutate(values)}
        >
          <Form.Item name="name" label="仓库名称" rules={[{ required: true, message: '请填写仓库名称' }]}>
            <Input placeholder="例如：核心接口自动化仓库" />
          </Form.Item>
          <Form.Item name="provider" label="代码平台 / 接入方式" rules={[{ required: true }]}>
            <Select
              disabled={editing != null}
              options={[
                { value: 'GIT_HTTP', label: '通用 Git（HTTP 用户名/密码，推荐）' },
                { value: 'CODEUP', label: '阿里云云效 Codeup（OpenAPI 令牌）' },
              ]}
            />
          </Form.Item>

          {watchedProvider === 'GIT_HTTP' ? (
            <>
              <Form.Item
                name="repository_url"
                label="Git 仓库地址（HTTP/HTTPS）"
                rules={[
                  { required: true, message: '请填写 Git 仓库地址' },
                  { validator: validateHttpUrl },
                ]}
                extra="支持 Codeup / GitLab / GitHub / 内网 Git 克隆地址；账号密码请在下方独立填写，勿拼入 URL。"
              >
                <Input placeholder="https://codeup.aliyun.com/org/group/repo.git" />
              </Form.Item>
              {editing?.token_configured && (
                <Form.Item name="clear_credentials" valuePropName="checked">
                  <Checkbox>清除已保存的用户名和密码（改为公开仓库匿名访问）</Checkbox>
                </Form.Item>
              )}
              {!watchedClearCredentials && (
                <>
                  <Form.Item
                    name="auth_username"
                    label="Git 用户名"
                    extra="私有仓库填写 Git HTTP 登录用户名；公开仓库可将用户名和密码均留空。"
                  >
                    <Input placeholder="例如：your-git-username" autoComplete="off" />
                  </Form.Item>
                  <Form.Item
                    name="access_token"
                    label="Git 密码"
                    extra="密码在服务端加密保存，仅通过子进程环境变量传递，不写入 URL 或日志。"
                  >
                    <Input.Password
                      placeholder={
                        editing?.token_configured
                          ? '已加密保存；留空表示沿用原密码'
                          : '输入 Git HTTP 拉取密码（公开仓库可留空）'
                      }
                      autoComplete="new-password"
                    />
                  </Form.Item>
                </>
              )}
            </>
          ) : (
            <>
              <Form.Item
                name="api_base_url"
                label="Codeup OpenAPI 地址"
                rules={[
                  { required: true, message: '请填写 Codeup OpenAPI 地址' },
                  { validator: validateHttpUrl },
                ]}
                extra="默认使用中心版 https://openapi-rdc.aliyuncs.com。"
              >
                <Input placeholder="https://openapi-rdc.aliyuncs.com" />
              </Form.Item>
              <Form.Item
                name="organization_id"
                label="云效组织 ID（organizationId）"
                rules={[{ required: true, message: '请填写云效企业组织 ID' }]}
              >
                <Input placeholder="云效组织管理后台中的企业标识" />
              </Form.Item>
              <Form.Item
                name="repository_id"
                label="仓库标识（repositoryId 或命名空间路径）"
                rules={[{ required: true, message: '请填写 Codeup 仓库 ID 或路径' }]}
              >
                <Input placeholder="例如：1234567 或 org-group/qa-auto-tests" />
              </Form.Item>
              <Form.Item
                name="repository_url"
                label="代码仓库地址（可选，测试连接时自动回填）"
              >
                <Input placeholder="https://codeup.aliyun.com/org/qa-auto-tests.git" />
              </Form.Item>
              <Form.Item
                name="access_token"
                label="Codeup 只读个人访问令牌"
                rules={!editing ? [{ required: true, message: '请填写 Codeup 只读访问令牌' }] : []}
                extra="仅需代码库只读权限；加密保存，与 Jenkins 凭据完全隔离。"
              >
                <Input.Password
                  placeholder={
                    editing?.token_configured
                      ? '已加密保存；留空表示沿用原令牌'
                      : '输入云效个人访问令牌（x-yunxiao-token）'
                  }
                  autoComplete="new-password"
                />
              </Form.Item>
            </>
          )}

          <Form.Item
            name="default_branch"
            label="默认分支"
            extra="新建时可留空，测试连接将优先采用远端默认分支；无法自动识别时请在分支列表中选择。"
          >
            {editing && editBranchOptions.length > 0 ? (
              <Select
                showSearch
                allowClear
                placeholder="从远端真实分支选择默认分支"
                optionFilterProp="label"
                loading={editBranchesQuery.isFetching}
                options={editBranchOptions}
              />
            ) : (
              <Input placeholder="留空则在测试连接时优先采用远端默认分支" />
            )}
          </Form.Item>
          <Form.Item name="enabled" label="启用仓库" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      <DetailDrawer
        title={inspectRow ? `${inspectRow.name} · 仓库详情与分支` : '仓库详情与分支'}
        open={inspectRow != null}
        onClose={() => setInspectRow(null)}
        width={760}
        dirty={false}
        extra={inspectRow ? renderRepoStatus(inspectRow) : null}
      >
        {inspectRow && (
          <Space direction="vertical" style={{ width: '100%' }} size={16}>
            <Descriptions column={2} size="small" bordered>
              <Descriptions.Item label="代码平台">
                {repoProviderLabel(inspectRow.provider)}
              </Descriptions.Item>
              <Descriptions.Item label="凭据状态">
                {inspectRow.token_configured ? (
                  <Tag color="green">
                    已加密保存{inspectRow.auth_username ? `（${inspectRow.auth_username}）` : ''}
                  </Tag>
                ) : inspectRow.provider === 'GIT_HTTP' ? (
                  <Tag>匿名（公开仓库）</Tag>
                ) : (
                  <Tag>未配置</Tag>
                )}
              </Descriptions.Item>
              {inspectRow.provider !== 'GIT_HTTP' && (
                <>
                  <Descriptions.Item label="OpenAPI 地址" span={2}>
                    <Typography.Text copyable>{inspectRow.api_base_url}</Typography.Text>
                  </Descriptions.Item>
                  <Descriptions.Item label="组织 ID">{inspectRow.organization_id || '-'}</Descriptions.Item>
                  <Descriptions.Item label="仓库标识">{inspectRow.repository_id || '-'}</Descriptions.Item>
                </>
              )}
              <Descriptions.Item label="仓库地址" span={2}>
                {inspectRow.repository_url ? (
                  <Typography.Text copyable>{inspectRow.repository_url}</Typography.Text>
                ) : (
                  '-'
                )}
              </Descriptions.Item>
              <Descriptions.Item label="当前默认分支">
                {inspectRow.default_branch ? (
                  <Tag color="blue">{inspectRow.default_branch}</Tag>
                ) : (
                  <Tag color="warning">未选定，请从下方分支选择</Tag>
                )}
              </Descriptions.Item>
              <Descriptions.Item label="远端默认分支">
                {inspectRow.remote_default_branch || '未识别'}
              </Descriptions.Item>
            </Descriptions>

            {inspectRow.last_error && (
              <Alert type="error" showIcon message="最近诊断信息" description={inspectRow.last_error} />
            )}

            <div>
              <Space style={{ marginBottom: 12, width: '100%', justifyContent: 'space-between' }} wrap>
                <Typography.Text strong>远端真实分支（实时查询）</Typography.Text>
                <Space>
                  <Input.Search
                    allowClear
                    placeholder="按分支名搜索"
                    style={{ width: 220 }}
                    value={branchSearch}
                    onChange={(event) => {
                      setBranchSearch(event.target.value);
                      setBranchPage(1);
                    }}
                  />
                  <Button
                    size="small"
                    loading={inspectBranchesQuery.isFetching}
                    onClick={() => void inspectBranchesQuery.refetch()}
                  >
                    刷新
                  </Button>
                </Space>
              </Space>

              {inspectBranchesQuery.isError && (
                <Alert
                  type="error"
                  showIcon
                  style={{ marginBottom: 12 }}
                  message="读取远端分支失败"
                  description={getErrorMessage(inspectBranchesQuery.error, '请检查仓库地址或账号凭据')}
                />
              )}

              <Table<CodeBranch>
                rowKey={(branch) => branch.name}
                size="small"
                loading={inspectBranchesQuery.isFetching}
                dataSource={inspectBranchesQuery.data?.items || []}
                pagination={{
                  current: branchPage,
                  pageSize: 20,
                  total: inspectBranchesQuery.data?.total ?? (inspectBranchesQuery.data?.items.length || 0),
                  onChange: (next) => setBranchPage(next),
                  showSizeChanger: false,
                }}
                columns={[
                  {
                    title: '分支名称',
                    dataIndex: 'name',
                    render: (name: string, branch: CodeBranch) => (
                      <Space size={4} wrap>
                        <Typography.Text strong={name === inspectRow.default_branch}>
                          {name}
                        </Typography.Text>
                        {name === inspectRow.default_branch && <Tag color="blue">默认</Tag>}
                        {branch.protected && <Tag color="gold">保护</Tag>}
                      </Space>
                    ),
                  },
                  {
                    title: '最新提交',
                    render: (_v, branch: CodeBranch) => (
                      <Tooltip title={branch.commit_sha}>
                        <Typography.Text code>{shortSha(branch.commit_sha) || '-'}</Typography.Text>
                      </Tooltip>
                    ),
                  },
                  {
                    title: '提交说明',
                    dataIndex: 'commit_title',
                    ellipsis: true,
                    render: (title: string) => title || '-',
                  },
                  {
                    title: '操作',
                    width: 110,
                    render: (_v, branch: CodeBranch) => (
                      <Button
                        size="small"
                        type="link"
                        disabled={branch.name === inspectRow.default_branch}
                        loading={setDefaultBranch.isPending}
                        onClick={() =>
                          setDefaultBranch.mutate({ id: inspectRow.id, branch: branch.name })
                        }
                      >
                        {branch.name === inspectRow.default_branch ? '当前默认' : '设为默认'}
                      </Button>
                    ),
                  },
                ]}
              />
            </div>
          </Space>
        )}
      </DetailDrawer>
    </>
  );
}
