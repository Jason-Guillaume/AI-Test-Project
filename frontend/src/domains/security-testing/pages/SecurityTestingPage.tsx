/**
 * 安全测试管理页面：基于授权目标的被动/受控扫描配置、触发执行与漏洞发现研判流转。
 */
import { PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Descriptions, Drawer, Form, Input, Modal, Select, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { securityTestingApi } from '@/domains/security-testing/api/securityTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { SecurityFindingOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function SecurityTestingPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const [modalOpen, setModalOpen] = useState(false);
  const [activeFinding, setActiveFinding] = useState<SecurityFindingOut | null>(null);
  const [form] = Form.useForm();

  const targetsQuery = useQuery({
    queryKey: queryKeys.projects.targets(projectId ?? 0),
    queryFn: () => projectsApi.listTargets(projectId!),
    enabled: Boolean(projectId),
  });
  const scansQuery = useQuery({
    queryKey: queryKeys.securityTesting.scans(projectId ?? 0),
    queryFn: () => securityTestingApi.listScans(projectId!),
    enabled: Boolean(projectId),
  });
  const findingsQuery = useQuery({
    queryKey: queryKeys.securityTesting.findings(projectId ?? 0),
    queryFn: () => securityTestingApi.listFindings(projectId!),
    enabled: Boolean(projectId),
  });

  const createScanMutation = useMutation({
    mutationFn: (v: { name: string; target_id: number; scan_mode: 'passive' | 'active' }) =>
      securityTestingApi.createScan(projectId!, { ...v, zap_api_url: '' }),
    onSuccess: () => {
      message.success('安全扫描配置已创建');
      setModalOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.scans(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const executeScanMutation = useMutation({
    mutationFn: (configId: number) => securityTestingApi.executeScan(projectId!, configId),
    onSuccess: () => {
      message.success('安全扫描已触发');
      void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.findings(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const reviewFindingMutation = useMutation({
    mutationFn: ({ id, status }: { id: number; status: string }) =>
      securityTestingApi.reviewFinding(projectId!, id, status),
    onSuccess: () => {
      message.success('漏洞研判状态已更新');
      setActiveFinding(null);
      void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.findings(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState onGoProjects={() => navigate('/workspace/projects')} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="安全测试"
        subtitle="严格校验项目授权目标白名单，支持被动与受控安全扫描及漏洞研判闭环"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setModalOpen(true)}>
            新建扫描配置
          </Button>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'scans',
              label: `扫描配置 (${scansQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={scansQuery.isFetching}
                  dataSource={scansQuery.data ?? []}
                  columns={[
                    { title: '配置名称', dataIndex: 'name' },
                    { title: '扫描模式', dataIndex: 'scan_mode', width: 120, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '目标 ID', dataIndex: 'target_id', width: 90 },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 120,
                      render: (_, r) => (
                        <Button
                          size="small"
                          type="primary"
                          ghost
                          icon={<PlayCircleOutlined />}
                          loading={executeScanMutation.isPending}
                          onClick={() => executeScanMutation.mutate(r.id)}
                        >
                          执行扫描
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'findings',
              label: `安全发现 (${findingsQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={findingsQuery.isFetching}
                  dataSource={findingsQuery.data ?? []}
                  columns={[
                    { title: '风险项', dataIndex: 'title', ellipsis: true },
                    { title: '风险等级', dataIndex: 'risk_level', width: 95, render: (v: string) => <StatusTag value={v} /> },
                    { title: 'CWE', dataIndex: 'cwe_id', width: 100 },
                    { title: '研判状态', dataIndex: 'review_status', width: 105, render: (v: string) => <StatusTag value={v} /> },
                    {
                      title: '操作',
                      width: 100,
                      render: (_, r) => (
                        <Button size="small" type="link" onClick={() => setActiveFinding(r)}>
                          查看研判
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建安全扫描配置"
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createScanMutation.isPending}
        destroyOnClose
      >
        <Form form={form} layout="vertical" onFinish={(v) => createScanMutation.mutate(v)}>
          <Form.Item name="name" label="配置名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：预发环境基线安全扫描" />
          </Form.Item>
          <Form.Item name="target_id" label="项目授权目标" rules={[{ required: true, message: '请先在项目配置中添加授权目标' }]}>
            <Select
              options={(targetsQuery.data ?? []).map((t) => ({
                value: t.id,
                label: `${t.scheme}://${t.host}:${t.port}`,
              }))}
            />
          </Form.Item>
          <Form.Item name="scan_mode" label="扫描模式" initialValue="passive">
            <Select options={[{ value: 'passive', label: '被动扫描 (安全基线)' }, { value: 'active', label: '主动扫描 (需目标授权)' }]} />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        title={activeFinding?.title ?? '漏洞详情与研判'}
        open={Boolean(activeFinding)}
        onClose={() => setActiveFinding(null)}
        width={640}
      >
        {activeFinding ? (
          <Space direction="vertical" style={{ width: '100%' }} size={14}>
            <Descriptions bordered size="small" column={2}>
              <Descriptions.Item label="风险等级">
                <StatusTag value={activeFinding.risk_level} />
              </Descriptions.Item>
              <Descriptions.Item label="CWE">{activeFinding.cwe_id || '-'}</Descriptions.Item>
              <Descriptions.Item label="目标 URL" span={2}>
                {activeFinding.url}
              </Descriptions.Item>
              <Descriptions.Item label="证据摘要" span={2}>
                {activeFinding.evidence || '-'}
              </Descriptions.Item>
              <Descriptions.Item label="修复建议" span={2}>
                {activeFinding.remediation || '-'}
              </Descriptions.Item>
            </Descriptions>
            <Space>
              <Button
                type="primary"
                loading={reviewFindingMutation.isPending}
                onClick={() => reviewFindingMutation.mutate({ id: activeFinding.id, status: 'confirmed' })}
              >
                确认为有效漏洞
              </Button>
              <Button
                loading={reviewFindingMutation.isPending}
                onClick={() => reviewFindingMutation.mutate({ id: activeFinding.id, status: 'false_positive' })}
              >
                标记为误报
              </Button>
            </Space>
          </Space>
        ) : null}
      </Drawer>
    </div>
  );
}
