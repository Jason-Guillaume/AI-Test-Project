/**
 * 项目授权出站目标标签页：管理允许测试与安全扫描的授权主机与端口白名单。
 */
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Form, Input, InputNumber, Popconfirm, Select, Space, Switch, Table, Tag } from 'antd';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { AuthorizedTargetOut } from '@/shared/api/types';

interface TargetFormValues {
  scheme: 'http' | 'https';
  host: string;
  port: number;
  allow_active_scan?: boolean;
  note?: string;
}

interface ProjectTargetsTabProps {
  projectId: number;
  items: AuthorizedTargetOut[];
}

export function ProjectTargetsTab({ projectId, items }: ProjectTargetsTabProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm<TargetFormValues>();

  const createTarget = useMutation({
    mutationFn: (v: TargetFormValues) =>
      projectsApi.createTarget(projectId, {
        ...v,
        allow_active_scan: Boolean(v.allow_active_scan),
        note: v.note ?? '',
      }),
    onSuccess: () => {
      message.success('授权目标已添加');
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.targets(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={14}>
      <Form form={form} layout="inline" onFinish={(v) => createTarget.mutate(v)}>
        <Form.Item name="scheme" initialValue="http">
          <Select style={{ width: 85 }} options={[{ value: 'http' }, { value: 'https' }]} />
        </Form.Item>
        <Form.Item name="host" rules={[{ required: true, message: '主机名' }]}>
          <Input placeholder="example.com 或 127.0.0.1" style={{ width: 180 }} />
        </Form.Item>
        <Form.Item name="port" initialValue={80}>
          <InputNumber min={1} max={65535} style={{ width: 80 }} />
        </Form.Item>
        <Form.Item name="allow_active_scan" valuePropName="checked">
          <Switch checkedChildren="主动扫描" unCheckedChildren="仅被动" />
        </Form.Item>
        <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={createTarget.isPending}>
          添加
        </Button>
      </Form>
      <Table
        scroll={{ x: 700 }}
        size="small"
        rowKey="id"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '目标地址', render: (_, r) => `${r.scheme}://${r.host}:${r.port}` },
          {
            title: '主动扫描',
            dataIndex: 'allow_active_scan',
            width: 90,
            render: (v: boolean) => (v ? <Tag color="orange">允许</Tag> : <Tag>禁止</Tag>),
          },
          {
            title: '操作',
            width: 70,
            render: (_, r) => (
              <Popconfirm
                title="确认移除该授权目标？"
                onConfirm={() =>
                  void projectsApi
                    .deleteTarget(projectId, r.id)
                    .then(() => {
                      message.success('已删除');
                      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.targets(projectId) });
                    })
                    .catch((e) => message.error(getErrorMessage(e)))
                }
              >
                <Button type="text" danger size="small" icon={<DeleteOutlined />} />
              </Popconfirm>
            ),
          },
        ]}
      />
    </Space>
  );
}
