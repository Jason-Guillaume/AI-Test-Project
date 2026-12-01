/**
 * 项目详情抽屉：加密凭据管理标签页（落库 Fernet 加密，界面仅展示脱敏摘要）。
 */
import { ModalForm, ProFormSelect, ProFormText, ProFormTextArea } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Popconfirm, Space, Table, Tag } from 'antd';
import { getErrorMessage } from '@/api/client';
import { projectsApi, type CredentialOut } from '@/api/endpoints';

interface Props {
  projectId: number;
}

export function ProjectCredentialsTab({ projectId }: Props) {
  const { message } = App.useApp();
  const credsQuery = useQuery({
    queryKey: ['project', projectId, 'credentials'],
    queryFn: () => projectsApi.listCredentials(projectId),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      <ModalForm
        title="新建加密凭据（落库 Fernet 加密，永不回显明文）"
        trigger={
          <Button size="small" type="primary">
            新建凭据
          </Button>
        }
        modalProps={{ destroyOnClose: true }}
        onFinish={async (v) => {
          try {
            await projectsApi.createCredential(projectId, {
              name: v.name as string,
              kind: (v.kind as 'api_key') || 'api_key',
              secret_value: v.secret_value as string,
              description: (v.description as string) || '',
            });
            message.success('凭据已加密保存');
            void credsQuery.refetch();
            return true;
          } catch (err) {
            message.error(getErrorMessage(err));
            return false;
          }
        }}
      >
        <ProFormText name="name" label="凭据名称" rules={[{ required: true }]} />
        <ProFormSelect
          name="kind"
          label="凭据类型"
          initialValue="api_key"
          options={[
            { label: 'API Key', value: 'api_key' },
            { label: 'Bearer Token', value: 'bearer_token' },
            { label: 'Basic Auth', value: 'basic_auth' },
            { label: 'Webhook Secret', value: 'webhook_secret' },
            { label: '其他', value: 'other' },
          ]}
        />
        <ProFormText.Password name="secret_value" label="密文内容" rules={[{ required: true }]} />
        <ProFormTextArea name="description" label="用途说明" />
      </ModalForm>
      <Table<CredentialOut>
        rowKey="id"
        size="small"
        pagination={false}
        loading={credsQuery.isLoading}
        dataSource={credsQuery.data || []}
        columns={[
          { title: '名称', dataIndex: 'name' },
          { title: '类型', dataIndex: 'kind', render: (v: string) => <Tag>{v}</Tag> },
          { title: '脱敏摘要', dataIndex: 'masked_value' },
          {
            title: '操作',
            width: 80,
            render: (_, c) => (
              <Popconfirm
                title="删除该凭据？"
                onConfirm={async () => {
                  try {
                    await projectsApi.deleteCredential(projectId, c.id);
                    message.success('凭据已删除');
                    void credsQuery.refetch();
                  } catch (err) {
                    message.error(getErrorMessage(err));
                  }
                }}
              >
                <a style={{ color: '#ff4d4f' }}>删除</a>
              </Popconfirm>
            ),
          },
        ]}
      />
    </Space>
  );
}
