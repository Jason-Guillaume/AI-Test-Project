/**
 * 接口管理页面：接口目录、OpenAPI/curl/Postman 导入、在线调试与响应查看。
 */
import { ApiOutlined, CloudUploadOutlined, PlusOutlined } from '@ant-design/icons';
import {
  ModalForm,
  ProFormSelect,
  ProFormText,
  ProFormTextArea,
  ProTable,
  type ActionType,
  type ProColumns,
} from '@ant-design/pro-components';
import { App, Button, Drawer, Input, Space, Tag, Typography } from 'antd';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import { apiTestingApi, type ApiDef } from '@/api/testing';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function ApiTestingPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [projectId, setProjectId] = useState<number | null>(null);
  const [debugTarget, setDebugTarget] = useState<ApiDef | null>(null);
  const [debugBaseUrl, setDebugBaseUrl] = useState('');
  const [debugResult, setDebugResult] = useState<unknown>(null);
  const [debugging, setDebugging] = useState(false);

  const columns: ProColumns<ApiDef>[] = [
    {
      title: '方法',
      dataIndex: 'method',
      width: 90,
      search: false,
      render: (v) => <Tag color={v === 'GET' ? 'green' : v === 'POST' ? 'blue' : 'orange'}>{v}</Tag>,
    },
    { title: '接口名称 / 路径', dataIndex: 'name' },
    { title: '路径', dataIndex: 'path', search: false, ellipsis: true },
    { title: '来源', dataIndex: 'source_type', width: 100, search: false, render: (v) => <Tag>{v}</Tag> },
    { title: '版本', dataIndex: 'version', width: 70, search: false, render: (v) => `v${v}` },
    {
      title: '操作',
      valueType: 'option',
      width: 110,
      render: (_, row) => [
        <a
          key="debug"
          onClick={() => {
            setDebugTarget(row);
            setDebugResult(null);
          }}
        >
          <ApiOutlined /> 调试
        </a>,
      ],
    },
  ];

  return (
    <PageShell
      title="接口管理"
      subTitle="统一接口定义真相源：OpenAPI/curl/Postman 导入与在线受控调试"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={(id) => { setProjectId(id); void actionRef.current?.reload(); }} />]}
    >
      {!projectId ? (
        <EmptyView description="请先在「项目管理」中创建并选择一个项目" />
      ) : (
        <ProTable<ApiDef>
          key={projectId}
          rowKey="id"
          actionRef={actionRef}
          columns={columns}
          request={async (params) => {
            const res = await apiTestingApi.list(projectId, {
              page: params.current || 1,
              page_size: params.pageSize || 20,
              keyword: params.name as string | undefined,
            });
            return { data: res.items, total: res.total, success: true };
          }}
          toolBarRender={() => [
            <ModalForm
              key="import"
              title="导入接口（OpenAPI / curl / Postman / Bruno）"
              trigger={<Button icon={<CloudUploadOutlined />}>导入接口</Button>}
              modalProps={{ destroyOnClose: true }}
              onFinish={async (v) => {
                try {
                  const res = await apiTestingApi.importApis(projectId, {
                    source_type: v.source_type as 'openapi' | 'curl' | 'postman' | 'bruno',
                    content: v.content as string,
                  });
                  message.success(`导入完成：新增 ${res.created}，更新 ${res.updated}`);
                  void actionRef.current?.reload();
                  return true;
                } catch (err) {
                  message.error(getErrorMessage(err));
                  return false;
                }
              }}
            >
              <ProFormSelect
                name="source_type"
                label="导入格式"
                initialValue="openapi"
                options={[
                  { label: 'OpenAPI / Swagger (YAML/JSON)', value: 'openapi' },
                  { label: 'curl 命令', value: 'curl' },
                  { label: 'Postman 集合 JSON', value: 'postman' },
                  { label: 'Bruno 集合 JSON', value: 'bruno' },
                ]}
              />
              <ProFormTextArea name="content" label="导入内容" rules={[{ required: true }]} fieldProps={{ rows: 8 }} />
            </ModalForm>,
            <ModalForm
              key="create"
              title="新建接口"
              trigger={<Button type="primary" icon={<PlusOutlined />}>新建接口</Button>}
              modalProps={{ destroyOnClose: true }}
              onFinish={async (v) => {
                try {
                  await apiTestingApi.create(projectId, {
                    name: v.name as string,
                    method: v.method as string,
                    path: v.path as string,
                  });
                  message.success('接口创建成功');
                  void actionRef.current?.reload();
                  return true;
                } catch (err) {
                  message.error(getErrorMessage(err));
                  return false;
                }
              }}
            >
              <ProFormText name="name" label="接口名称" rules={[{ required: true }]} />
              <ProFormSelect
                name="method"
                label="HTTP 方法"
                initialValue="GET"
                options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ label: m, value: m }))}
              />
              <ProFormText name="path" label="路径" placeholder="/api/v1/orders" rules={[{ required: true }]} />
            </ModalForm>,
          ]}
        />
      )}

      <Drawer
        title={debugTarget ? `在线调试：${debugTarget.method} ${debugTarget.path}` : '在线调试'}
        width={640}
        open={debugTarget !== null}
        onClose={() => setDebugTarget(null)}
      >
        {debugTarget && projectId ? (
          <Space direction="vertical" style={{ width: '100%' }} size="middle">
            <Input
              addonBefore="Base URL"
              placeholder="例如 https://staging.example.com（需在授权目标或公网）"
              value={debugBaseUrl}
              onChange={(e) => setDebugBaseUrl(e.target.value)}
            />
            <Button
              type="primary"
              loading={debugging}
              onClick={async () => {
                setDebugging(true);
                try {
                  const res = await apiTestingApi.debug(projectId, debugTarget.id, {
                    base_url_override: debugBaseUrl || undefined,
                  });
                  setDebugResult(res);
                } catch (err) {
                  message.error(getErrorMessage(err));
                } finally {
                  setDebugging(false);
                }
              }}
            >
              发送受控请求
            </Button>
            {debugResult ? (
              <Typography.Paragraph>
                <pre style={{ background: '#f5f5f5', padding: 12, borderRadius: 6, overflow: 'auto', maxHeight: 420 }}>
                  {JSON.stringify(debugResult, null, 2)}
                </pre>
              </Typography.Paragraph>
            ) : null}
          </Space>
        ) : null}
      </Drawer>
    </PageShell>
  );
}
