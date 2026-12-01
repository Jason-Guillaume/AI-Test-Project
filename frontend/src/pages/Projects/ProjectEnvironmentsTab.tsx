/**
 * 项目详情抽屉：测试环境管理标签页。
 */
import { ModalForm, ProFormSwitch, ProFormText } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Popconfirm, Space, Table, Tag } from 'antd';
import { getErrorMessage } from '@/api/client';
import { projectsApi, type EnvironmentOut } from '@/api/endpoints';

interface Props {
  projectId: number;
}

export function ProjectEnvironmentsTab({ projectId }: Props) {
  const { message } = App.useApp();
  const envsQuery = useQuery({
    queryKey: ['project', projectId, 'environments'],
    queryFn: () => projectsApi.listEnvironments(projectId),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      <ModalForm
        title="新建测试环境"
        trigger={
          <Button size="small" type="primary">
            新建环境
          </Button>
        }
        modalProps={{ destroyOnClose: true }}
        onFinish={async (v) => {
          try {
            await projectsApi.createEnvironment(projectId, {
              name: v.name as string,
              base_url: (v.base_url as string) || '',
              is_default: Boolean(v.is_default),
              is_production: Boolean(v.is_production),
              headers: {},
              variables: {},
            });
            message.success('环境已创建');
            void envsQuery.refetch();
            return true;
          } catch (err) {
            message.error(getErrorMessage(err));
            return false;
          }
        }}
      >
        <ProFormText name="name" label="环境名称" rules={[{ required: true }]} />
        <ProFormText name="base_url" label="基础地址 (Base URL)" placeholder="https://staging.example.com" />
        <ProFormSwitch name="is_default" label="设为默认环境" />
        <ProFormSwitch name="is_production" label="生产环境（禁止写库与主动扫描）" />
      </ModalForm>
      <Table<EnvironmentOut>
        rowKey="id"
        size="small"
        pagination={false}
        loading={envsQuery.isLoading}
        dataSource={envsQuery.data || []}
        columns={[
          { title: '名称', dataIndex: 'name' },
          { title: 'Base URL', dataIndex: 'base_url', ellipsis: true },
          {
            title: '标记',
            render: (_, e) => (
              <Space>
                {e.is_default ? <Tag color="green">默认</Tag> : null}
                {e.is_production ? <Tag color="red">生产保护</Tag> : null}
              </Space>
            ),
          },
          {
            title: '操作',
            width: 80,
            render: (_, e) => (
              <Popconfirm
                title="删除该环境？"
                onConfirm={async () => {
                  try {
                    await projectsApi.deleteEnvironment(projectId, e.id);
                    message.success('环境已删除');
                    void envsQuery.refetch();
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
