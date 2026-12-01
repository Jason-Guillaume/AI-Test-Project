/**
 * 项目配置页面：项目列表、新建/编辑、归档与进入项目级环境/凭据/目标配置抽屉。
 */
import { PlusOutlined, SettingOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { useState } from 'react';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { ProjectConfigDrawer } from '@/domains/projects/components/ProjectConfigDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ProjectOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ProjectsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { organizations, orgId, projectId, setProjectId, refreshWorkspace } = useWorkspace();
  const [keyword, setKeyword] = useState('');
  const [modalOpen, setModalOpen] = useState(false);
  const [configProject, setConfigProject] = useState<ProjectOut | null>(null);
  const [form] = Form.useForm();

  const listQuery = useQuery({
    queryKey: queryKeys.projects.list({ page: 1, page_size: 100, keyword }),
    queryFn: () => projectsApi.list({ page: 1, page_size: 100, keyword: keyword || undefined }),
  });

  const createMutation = useMutation({
    mutationFn: (v: { organization_id: number; name: string; key: string; description?: string }) =>
      projectsApi.create({ ...v, description: v.description ?? '' }),
    onSuccess: (created) => {
      message.success('项目已创建');
      setModalOpen(false);
      form.resetFields();
      setProjectId(created.id);
      void refreshWorkspace();
    },
    onError: (e) => message.error(getErrorMessage(e, '创建项目失败')),
  });

  const archiveMutation = useMutation({
    mutationFn: (id: number) => projectsApi.archive(id),
    onSuccess: () => {
      message.success('项目已移入回收站');
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.all });
      void refreshWorkspace();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (listQuery.isPending) return <LoadingState tip="正在加载项目列表..." />;
  if (listQuery.isError) return <ErrorState error={listQuery.error} onRetry={listQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="项目配置"
        subtitle="管理工作台项目及其运行环境、加密凭据、出站授权目标与成员"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setModalOpen(true)}>
            新建项目
          </Button>
        }
      />

      <Card size="small">
        <div className="atp-toolbar">
          <Input.Search
            allowClear
            placeholder="搜索项目名称或标识 Key"
            style={{ width: 280 }}
            onSearch={setKeyword}
          />
          <Tag color="default">共 {listQuery.data.total} 个活跃项目</Tag>
        </div>

        <Table
          size="small"
          rowKey="id"
          loading={listQuery.isFetching}
          dataSource={listQuery.data.items}
          columns={[
            {
              title: '项目名称',
              dataIndex: 'name',
              render: (name: string, r) => (
                <Space size={6}>
                  <span style={{ fontWeight: 600 }}>{name}</span>
                  {r.id === projectId ? <Tag color="blue">当前项目</Tag> : null}
                </Space>
              ),
            },
            { title: '项目 Key', dataIndex: 'key', width: 130, render: (v: string) => <Tag>{v}</Tag> },
            { title: '我的角色', dataIndex: 'my_role', width: 100, render: (v: string | null) => v || '-' },
            { title: '描述', dataIndex: 'description', ellipsis: true },
            { title: '更新时间', dataIndex: 'updated_at', width: 165, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              width: 240,
              render: (_, r) => (
                <Space size={4}>
                  {r.id !== projectId ? (
                    <Button size="small" type="link" onClick={() => setProjectId(r.id)}>
                      设为当前
                    </Button>
                  ) : null}
                  <Button
                    size="small"
                    type="link"
                    icon={<SettingOutlined />}
                    onClick={() => setConfigProject(r)}
                  >
                    环境与凭据
                  </Button>
                  <Popconfirm title="确认将该项目归档到回收站？" onConfirm={() => archiveMutation.mutate(r.id)}>
                    <Button size="small" type="link" danger>
                      归档
                    </Button>
                  </Popconfirm>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建项目"
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnClose
      >
        <Form
          form={form}
          layout="vertical"
          initialValues={{ organization_id: orgId ?? organizations[0]?.id }}
          onFinish={(v) => createMutation.mutate(v)}
        >
          <Form.Item name="organization_id" label="所属组织" rules={[{ required: true, message: '请选择组织' }]}>
            <Select options={organizations.map((o) => ({ value: o.id, label: `${o.name} (${o.slug})` }))} />
          </Form.Item>
          <Form.Item name="name" label="项目名称" rules={[{ required: true, message: '请输入项目名称' }]}>
            <Input placeholder="例如：核心交易平台" />
          </Form.Item>
          <Form.Item
            name="key"
            label="项目 Key"
            rules={[
              { required: true, message: '请输入唯一标识 Key' },
              { pattern: /^[A-Za-z0-9_-]+$/, message: '仅支持字母、数字、中划线和下划线' },
            ]}
          >
            <Input placeholder="例如：CORE-PAY" />
          </Form.Item>
          <Form.Item name="description" label="项目描述">
            <Input.TextArea rows={3} placeholder="简要说明被测系统范围与目标" />
          </Form.Item>
        </Form>
      </Modal>

      <ProjectConfigDrawer project={configProject} onClose={() => setConfigProject(null)} />
    </div>
  );
}
