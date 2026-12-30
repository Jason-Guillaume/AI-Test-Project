import { RowActions } from '@/shared/components/RowActions';
/**
 * 系统管理后台 - 项目管理页面：
 * 统一承载项目创建、编辑、归档/恢复、删除，以及项目级成员、环境、加密凭据与授权目标配置。
 */
import { EditOutlined, PlusOutlined, SettingOutlined, UndoOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Popconfirm, Select, Space, Switch, Table, Tag, Grid } from 'antd';
import { useMemo, useState } from 'react';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { ProjectConfigDrawer } from '@/domains/projects/components/ProjectConfigDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ProjectOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ProjectsManagementPage() {
  const compact = Grid.useBreakpoint().md === false;
  const { message } = App.useApp();
  const { organizations, orgId, refreshWorkspace } = useWorkspace();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [filterOrgId, setFilterOrgId] = useState<number | undefined>(undefined);
  const [keyword, setKeyword] = useState('');
  const [includeArchived, setIncludeArchived] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [editingProject, setEditingProject] = useState<ProjectOut | null>(null);
  const [configProject, setConfigProject] = useState<ProjectOut | null>(null);
  const [createForm] = Form.useForm();
  const [editForm] = Form.useForm();
  const orgNameMap = useMemo(
    () => new Map(organizations.map((o) => [o.id, o.name])),
    [organizations],
  );
  const listQuery = useQuery({
    queryKey: queryKeys.projects.list({
      page,
      page_size: pageSize,
      organization_id: filterOrgId,
      keyword,
      include_archived: includeArchived,
    }),
    queryFn: () =>
      projectsApi.list({
        page,
        page_size: pageSize,
        organization_id: filterOrgId,
        keyword: keyword || undefined,
        include_archived: includeArchived,
      }),
  });

  const syncProjects = () => {
    void refreshWorkspace();
  };

  const createMutation = useMutation({
    mutationFn: (v: { organization_id: number; name: string; key: string; description?: string }) =>
      projectsApi.create({ ...v, key: v.key.trim().toUpperCase(), description: v.description ?? '' }),
    onSuccess: () => {
      message.success('项目已创建');
      setCreateOpen(false);
      createForm.resetFields();
      syncProjects();
    },
    onError: (e) => message.error(getErrorMessage(e, '创建项目失败')),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, body }: { id: number; body: { name?: string; description?: string } }) =>
      projectsApi.update(id, body),
    onSuccess: () => {
      message.success('项目信息已更新');
      setEditingProject(null);
      editForm.resetFields();
      syncProjects();
    },
    onError: (e) => message.error(getErrorMessage(e, '更新项目失败')),
  });

  const archiveMutation = useMutation({
    mutationFn: (id: number) => projectsApi.archive(id),
    onSuccess: () => {
      message.success('项目已归档');
      syncProjects();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const restoreMutation = useMutation({
    mutationFn: (id: number) => projectsApi.restore(id),
    onSuccess: () => {
      message.success('项目已恢复为活跃状态');
      syncProjects();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => projectsApi.remove(id),
    onSuccess: () => {
      message.success('项目已删除');
      syncProjects();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const openEditModal = (project: ProjectOut) => {
    setEditingProject(project);
    editForm.setFieldsValue({ name: project.name, description: project.description });
  };

  if (listQuery.isPending) return <LoadingState tip="正在加载项目列表..." />;
  if (listQuery.isError) return <ErrorState error={listQuery.error} onRetry={listQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="项目管理"
        subtitle="统一管理平台项目生命周期、成员授权、运行环境、加密凭据与出站授权目标"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
            新建项目
          </Button>
        }
      />

      <Card size="small">
        <div className="atp-toolbar">
          <Space wrap>
            <Select
              allowClear
              showSearch optionFilterProp="label" placeholder="按所属组织筛选"
              style={{ width: 190 }}
              value={filterOrgId}
              onChange={(v) => { setFilterOrgId(v); setPage(1); }}
              options={organizations.map((o) => ({ value: o.id, label: o.name }))}
            />
            <Input.Search
              allowClear
              placeholder="搜索项目名称或标识 Key"
              style={{ width: 250 }}
              onSearch={(v) => { setKeyword(v); setPage(1); }}
            />
            <Space size={6}>
              <Switch size="small" checked={includeArchived} onChange={(v) => { setIncludeArchived(v); setPage(1); }} />
              <span style={{ fontSize: 12, color: 'var(--atp-muted)' }}>包含已归档</span>
            </Space>
          </Space>
          <Tag color="default">共 {listQuery.data.total} 个项目</Tag>
        </div>

        <Table
          scroll={{ x: 1080 }}
          size="small"
          rowKey="id"
          loading={listQuery.isFetching}
          dataSource={listQuery.data.items}
          pagination={{
            current: page,
            pageSize,
            total: listQuery.data.total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 个项目`,
            onChange: (nextPage, nextSize) => {
              setPage(nextSize !== pageSize ? 1 : nextPage);
              setPageSize(nextSize);
            },
          }}
          columns={[
            {
              title: '项目名称',
              dataIndex: 'name',
              render: (name: string, project) => <><strong>{name}</strong>{compact && <div>{project.key}</div>}</>,
            },
            { title: '项目 Key', responsive: ['md'], dataIndex: 'key', width: 115, render: (v: string) => <Tag>{v}</Tag> },
            {
              title: '所属组织',
              dataIndex: 'organization_id',
              width: 140,
              ellipsis: true,
              render: (id: number) => orgNameMap.get(id) ?? `组织 #${id}`,
            },
            {
              title: '状态',
              dataIndex: 'archived_at',
              width: 90,
              render: (archivedAt: string | null) =>
                archivedAt ? <Tag color="default">已归档</Tag> : <Tag color="success">活跃</Tag>,
            },
            { title: '描述', dataIndex: 'description', ellipsis: true },
            { title: '更新时间', dataIndex: 'updated_at', width: 155, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              fixed: 'right',
              width: compact ? 76 : 260,
              render: (_, r) => (
                <RowActions name={r.name}>
                  <Button size="small" type="link" icon={<SettingOutlined />} onClick={() => setConfigProject(r)}>
                    配置
                  </Button>
                  <Button size="small" type="link" icon={<EditOutlined />} onClick={() => openEditModal(r)}>
                    编辑
                  </Button>
                  {r.archived_at ? (
                    <Popconfirm title="确认恢复该项目为活跃状态？" onConfirm={() => restoreMutation.mutate(r.id)}>
                      <Button size="small" type="link" icon={<UndoOutlined />}>
                        恢复
                      </Button>
                    </Popconfirm>
                  ) : (
                    <Popconfirm title="确认归档该项目？归档后工作台将不可切换使用。" onConfirm={() => archiveMutation.mutate(r.id)}>
                      <Button size="small" type="link">
                        归档
                      </Button>
                    </Popconfirm>
                  )}
                  <Popconfirm title="确认删除该项目？此操作会将其软删除。" onConfirm={() => deleteMutation.mutate(r.id)}>
                    <Button size="small" type="link" danger>
                      删除
                    </Button>
                  </Popconfirm>
                </RowActions>
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建项目"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => createForm.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnHidden
      >
        <Form
          form={createForm}
          layout="vertical"
          initialValues={{ organization_id: orgId ?? organizations[0]?.id }}
          onFinish={(v) => createMutation.mutate(v)}
        >
          <Form.Item name="organization_id" label="所属组织" rules={[{ required: true, message: '请选择所属组织' }]}>
            <Select showSearch optionFilterProp="label" options={organizations.map((o) => ({ value: o.id, label: `${o.name} (${o.slug})` }))} />
          </Form.Item>
          <Form.Item name="name" label="项目名称" rules={[{ required: true, min: 2, message: '请输入至少 2 个字符的项目名称' }]}>
            <Input placeholder="例如：核心交易平台" />
          </Form.Item>
          <Form.Item
            name="key"
            label="项目 Key"
            rules={[
              { required: true, min: 2, message: '请输入唯一标识 Key' },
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

      <Modal
        title={editingProject ? `编辑项目 · ${editingProject.name}` : '编辑项目'}
        open={Boolean(editingProject)}
        onCancel={() => setEditingProject(null)}
        onOk={() => editForm.submit()}
        confirmLoading={updateMutation.isPending}
        destroyOnHidden
      >
        <Form
          form={editForm}
          layout="vertical"
          onFinish={(v: { name: string; description?: string }) =>
            editingProject && updateMutation.mutate({ id: editingProject.id, body: v })
          }
        >
          <Form.Item name="name" label="项目名称" rules={[{ required: true, min: 2, message: '请输入项目名称' }]}>
            <Input />
          </Form.Item>
          <Form.Item name="description" label="项目描述">
            <Input.TextArea rows={3} />
          </Form.Item>
        </Form>
      </Modal>

      <ProjectConfigDrawer project={configProject} onClose={() => setConfigProject(null)} />
    </div>
  );
}
