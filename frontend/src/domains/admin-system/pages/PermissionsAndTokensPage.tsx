/**
 * 系统管理后台 - 权限矩阵与 API 访问令牌管理页面。
 */
import { CopyOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Card, Form, Input, InputNumber, Modal, Popconfirm, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { formatDateTime } from '@/shared/lib/formatters';

const RBAC_MATRIX = [
  { role: '平台管理员 (is_admin)', scope: '系统管理后台 + 全部组织/项目', perms: '用户管理、组织管理、项目管理（含成员/环境/凭据/授权目标）、AI 资产治理、审计日志与系统配置' },
  { role: '项目负责人 (project owner)', scope: '被授权的活跃项目工作台', perms: '测试资产/用例/接口/场景/流水线/缺陷/报告/知识库全量测试业务读写与执行（不含项目管理后台写操作）' },
  { role: '测试成员 (project tester)', scope: '被授权的活跃项目工作台', perms: '接口/用例/场景/流水线/缺陷/知识库/Agent 工作台读写与测试执行' },
  { role: '只读成员 (project viewer)', scope: '被授权的活跃项目工作台', perms: '仅查看当前项目测试资产、执行记录、报告与缺陷状态' },
];

export function PermissionsAndTokensPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [modalOpen, setModalOpen] = useState(false);
  const [createdPlainToken, setCreatedPlainToken] = useState<string | null>(null);
  const [form] = Form.useForm();

  const tokensQuery = useQuery({
    queryKey: queryKeys.admin.apiTokens,
    queryFn: adminSystemApi.listApiTokens,
  });

  const createTokenMutation = useMutation({
    mutationFn: (v: { name: string; expires_days?: number }) =>
      adminSystemApi.createApiToken({ name: v.name, expires_days: v.expires_days ?? 90 }),
    onSuccess: (res) => {
      setCreatedPlainToken(res.plain_token);
      setModalOpen(false);
      form.resetFields();
      message.success('API 令牌已生成，请立即妥善保存明文');
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.apiTokens });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="权限与令牌"
        subtitle="查看平台 RBAC 权限隔离矩阵并管理个人/自动化集成使用的 API 访问令牌"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setModalOpen(true)}>
            签发 API 令牌
          </Button>
        }
      />

      {createdPlainToken ? (
        <Alert
          type="warning"
          showIcon
          closable
          onClose={() => setCreatedPlainToken(null)}
          message="新签发的 API 令牌仅展示一次，请立即复制保存"
          description={
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 6 }}>
              <code>{createdPlainToken}</code>
              <Button
                size="small"
                icon={<CopyOutlined />}
                onClick={() => {
                  void navigator.clipboard.writeText(createdPlainToken);
                  message.success('令牌已复制');
                }}
              >
                复制
              </Button>
            </div>
          }
        />
      ) : null}

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'tokens',
              label: `API 访问令牌 (${tokensQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={tokensQuery.isFetching}
                  dataSource={tokensQuery.data ?? []}
                  columns={[
                    { title: '令牌名称', dataIndex: 'name' },
                    { title: '前缀', dataIndex: 'token_prefix', width: 130, render: (v: string) => <Tag>{v}***</Tag> },
                    { title: '过期时间', dataIndex: 'expires_at', width: 165, render: (v: string | null) => formatDateTime(v, '永不过期') },
                    { title: '状态', width: 90, render: (_, r) => (r.revoked_at ? <Tag>已吊销</Tag> : <Tag color="success">有效</Tag>) },
                    {
                      title: '操作',
                      width: 90,
                      render: (_, r) =>
                        !r.revoked_at ? (
                          <Popconfirm
                            title="确认吊销该令牌？"
                            onConfirm={() =>
                              void adminSystemApi.revokeApiToken(r.id).then(() => {
                                message.success('令牌已吊销');
                                void queryClient.invalidateQueries({ queryKey: queryKeys.admin.apiTokens });
                              })
                            }
                          >
                            <Button size="small" type="link" danger>
                              吊销
                            </Button>
                          </Popconfirm>
                        ) : null,
                    },
                  ]}
                />
              ),
            },
            {
              key: 'rbac',
              label: 'RBAC 权限模型说明',
              children: (
                <Table
                  size="small"
                  rowKey="role"
                  pagination={false}
                  dataSource={RBAC_MATRIX}
                  columns={[
                    { title: '角色等级', dataIndex: 'role', width: 220 },
                    { title: '数据隔离范围', dataIndex: 'scope', width: 240 },
                    { title: '核心后端校验权限', dataIndex: 'perms' },
                  ]}
                />
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="签发 API 访问令牌"
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createTokenMutation.isPending}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={(v) => createTokenMutation.mutate(v)}>
          <Form.Item name="name" label="令牌用途名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：本地流水线触发令牌" />
          </Form.Item>
          <Form.Item name="expires_days" label="有效天数" initialValue={90}>
            <InputNumber min={1} max={365} style={{ width: 140 }} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
