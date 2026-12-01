/**
 * 项目详情抽屉：授权出站目标白名单管理标签页。
 */
import { ModalForm, ProFormDigit, ProFormSelect, ProFormSwitch, ProFormText } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Popconfirm, Space, Table, Tag } from 'antd';
import { getErrorMessage } from '@/api/client';
import { projectsApi, type AuthorizedTargetOut } from '@/api/endpoints';

interface Props {
  projectId: number;
}

export function ProjectTargetsTab({ projectId }: Props) {
  const { message } = App.useApp();
  const targetsQuery = useQuery({
    queryKey: ['project', projectId, 'targets'],
    queryFn: () => projectsApi.listTargets(projectId),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      <ModalForm
        title="添加授权出站目标"
        trigger={
          <Button size="small" type="primary">
            添加目标
          </Button>
        }
        modalProps={{ destroyOnClose: true }}
        onFinish={async (v) => {
          try {
            await projectsApi.createTarget(projectId, {
              scheme: (v.scheme as 'http' | 'https') || 'https',
              host: v.host as string,
              port: Number(v.port || 443),
              allow_active_scan: Boolean(v.allow_active_scan),
              note: (v.note as string) || '',
            });
            message.success('授权目标已添加');
            void targetsQuery.refetch();
            return true;
          } catch (err) {
            message.error(getErrorMessage(err));
            return false;
          }
        }}
      >
        <ProFormSelect
          name="scheme"
          label="协议"
          initialValue="https"
          options={[
            { label: 'https', value: 'https' },
            { label: 'http', value: 'http' },
          ]}
        />
        <ProFormText name="host" label="主机域名" rules={[{ required: true }]} />
        <ProFormDigit name="port" label="端口" initialValue={443} fieldProps={{ precision: 0 }} />
        <ProFormSwitch name="allow_active_scan" label="允许授权主动安全扫描" />
        <ProFormText name="note" label="备注" />
      </ModalForm>
      <Table<AuthorizedTargetOut>
        rowKey="id"
        size="small"
        pagination={false}
        loading={targetsQuery.isLoading}
        dataSource={targetsQuery.data || []}
        columns={[
          { title: '目标', render: (_, t) => `${t.scheme}://${t.host}:${t.port}` },
          {
            title: '主动扫描',
            dataIndex: 'allow_active_scan',
            render: (v: boolean) => (v ? <Tag color="orange">已授权</Tag> : <Tag>仅被动/接口</Tag>),
          },
          { title: '备注', dataIndex: 'note' },
          {
            title: '操作',
            width: 80,
            render: (_, t) => (
              <Popconfirm
                title="移除该目标？"
                onConfirm={async () => {
                  try {
                    await projectsApi.deleteTarget(projectId, t.id);
                    message.success('已移除');
                    void targetsQuery.refetch();
                  } catch (err) {
                    message.error(getErrorMessage(err));
                  }
                }}
              >
                <a style={{ color: '#ff4d4f' }}>移除</a>
              </Popconfirm>
            ),
          },
        ]}
      />
    </Space>
  );
}
