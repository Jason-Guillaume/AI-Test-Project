/**
 * 安全测试管理页面：基于授权目标的被动/受控扫描配置、主动扫描审批、触发/取消执行与漏洞发现研判流转。
 */
import {
  BugOutlined,
  CopyOutlined,
  DeleteOutlined,
  EditOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  RedoOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Popconfirm, Space, Table, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { ActiveScanApprovalModal } from '../components/ActiveScanApprovalModal';
import { SecurityEnginesBanner } from '../components/SecurityEnginesBanner';
import { SecurityFindingDrawer } from '../components/SecurityFindingDrawer';
import { SecurityScanCloneModal, SecurityScanFormModal } from '../components/SecurityScanModals';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { securityTestingApi } from '@/domains/security-testing/api/securityTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { SecurityFindingOut, SecurityScanConfigOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

function renderApprovalTag(scan: SecurityScanConfigOut) {
  if (scan.scan_mode !== 'active') return <Tag>被动无需审批</Tag>;
  const approval = scan.options?.active_scan_approval as { approved?: boolean; approved_by?: string } | undefined;
  if (!approval) return <Tag color="warning">待人工审批</Tag>;
  return approval.approved ? <Tag color="success">已批准 ({approval.approved_by ?? '负责人'})</Tag> : <Tag color="error">已驳回</Tag>;
}

export function SecurityTestingPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const returnTo = searchParams.get('returnTo');

  const [formModalOpen, setFormModalOpen] = useState(false);
  const [editingScan, setEditingScan] = useState<SecurityScanConfigOut | null>(null);
  const [cloneTarget, setCloneTarget] = useState<SecurityScanConfigOut | null>(null);
  const [approvalTarget, setApprovalTarget] = useState<SecurityScanConfigOut | null>(null);
  const [activeFinding, setActiveFinding] = useState<SecurityFindingOut | null>(null);
  const [executingId, setExecutingId] = useState<number | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [convertingId, setConvertingId] = useState<number | null>(null);
  const [retestingFindingId, setRetestingFindingId] = useState<number | null>(null);

  const targetsQuery = useQuery({
    queryKey: queryKeys.projects.targets(projectId ?? 0),
    queryFn: () => projectsApi.listTargets(projectId!),
    enabled: Boolean(projectId),
  });
  const envsQuery = useQuery({
    queryKey: queryKeys.projects.environments(projectId ?? 0),
    queryFn: () => projectsApi.listEnvironments(projectId!),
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

  const targetMap = useMemo(
    () => new Map((targetsQuery.data ?? []).map((t) => [t.id, `${t.scheme}://${t.host}:${t.port}`])),
    [targetsQuery.data],
  );

  const executeScanMutation = useMutation({
    mutationFn: (configId: number) => {
      setExecutingId(configId);
      return securityTestingApi.executeScan(projectId!, configId);
    },
    onSuccess: (run) => {
      message.success(`安全扫描已完成（Run #${run.id} · ${run.status}）`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.findings(projectId!) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'security-testing', 'engines'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
    onSettled: () => setExecutingId(null),
  });

  const deleteScanMutation = useMutation({
    mutationFn: (configId: number) => {
      setDeletingId(configId);
      return securityTestingApi.deleteScan(projectId!, configId);
    },
    onSuccess: () => {
      message.success('扫描配置已删除');
      void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.scans(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
    onSettled: () => setDeletingId(null),
  });

  const convertToDefectMutation = useMutation({
    mutationFn: async (findingId: number) => {
      setConvertingId(findingId);
      const draft = await securityTestingApi.getDefectDraft(projectId!, findingId);
      return defectsApi.create(projectId!, {
        title: draft.title,
        module_name: '安全测试',
        category: 'security',
        severity: (draft.severity as 'critical' | 'high' | 'medium' | 'low') || 'high',
        priority: (draft.priority as 'P0' | 'P1' | 'P2' | 'P3') || 'P1',
        reproduction_steps: draft.reproduction_steps,
        actual_result: draft.actual_result,
        expected_result: draft.expected_result,
        root_cause: '',
      });
    },
    onSuccess: (created) => {
      message.success(`已转为缺陷：${created.defect_key}`);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e, '转缺陷失败')),
    onSettled: () => setConvertingId(null),
  });

  const retestFindingMutation = useMutation({
    mutationFn: (findingId: number) => {
      setRetestingFindingId(findingId);
      return securityTestingApi.retestFinding(projectId!, findingId);
    },
    onSuccess: (res) => {
      message.success(res.still_present ? `复测完成（Run #${res.run.id}）：漏洞仍存在` : `复测完成（Run #${res.run.id}）：漏洞已修复`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.findings(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e, '复测失败')),
    onSettled: () => setRetestingFindingId(null),
  });

  if (!projectId) return <ProjectRequiredState />;

  const renderScansTab = () => {
    if (scansQuery.isPending) return <LoadingState tip="正在加载安全扫描配置..." />;
    if (scansQuery.isError) return <ErrorState error={scansQuery.error} onRetry={scansQuery.refetch} />;
    if (!scansQuery.data?.length) {
      return (
        <EmptyState
          description="暂无安全扫描配置，请先选择项目授权目标创建扫描"
          action={<Button type="primary" icon={<PlusOutlined />} onClick={() => { setEditingScan(null); setFormModalOpen(true); }}>新建扫描配置</Button>}
        />
      );
    }
    return (
      <Table
        size="small"
        rowKey="id"
        loading={scansQuery.isFetching}
        dataSource={scansQuery.data}
        columns={[
          { title: '配置名称', dataIndex: 'name' },
          { title: '扫描模式', dataIndex: 'scan_mode', width: 100, render: (v: string) => <Tag>{v}</Tag> },
          { title: '审批状态', width: 145, render: (_, r) => renderApprovalTag(r) },
          { title: '授权目标', dataIndex: 'target_id', width: 200, ellipsis: true, render: (id: number) => targetMap.get(id) ?? `#${id}` },
          { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          {
            title: '操作',
            width: 310,
            render: (_, r) => (
              <Space size={4} wrap>
                <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingScan(r); setFormModalOpen(true); }}>编辑</Button>
                <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => setCloneTarget(r)}>克隆</Button>
                {r.scan_mode === 'active' ? (
                  <Button size="small" type="link" icon={<SafetyCertificateOutlined />} onClick={() => setApprovalTarget(r)}>审批</Button>
                ) : null}
                <Button size="small" type="primary" ghost icon={<PlayCircleOutlined />} loading={executeScanMutation.isPending && executingId === r.id} onClick={() => executeScanMutation.mutate(r.id)}>执行扫描</Button>
                <Popconfirm title="确认删除此扫描配置？" onConfirm={() => deleteScanMutation.mutate(r.id)}>
                  <Button size="small" type="link" danger icon={<DeleteOutlined />} loading={deleteScanMutation.isPending && deletingId === r.id}>删除</Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />
    );
  };

  const renderFindingsTab = () => {
    if (findingsQuery.isPending) return <LoadingState tip="正在加载安全发现..." />;
    if (findingsQuery.isError) return <ErrorState error={findingsQuery.error} onRetry={findingsQuery.refetch} />;
    if (!findingsQuery.data?.length) return <EmptyState description="暂无安全漏洞发现记录" />;
    return (
      <Table
        size="small"
        rowKey="id"
        loading={findingsQuery.isFetching}
        dataSource={findingsQuery.data}
        columns={[
          { title: '风险项', dataIndex: 'title', ellipsis: true },
          { title: '风险等级', dataIndex: 'risk_level', width: 95, render: (v: string) => <StatusTag value={v} /> },
          { title: 'CWE', dataIndex: 'cwe_id', width: 100 },
          { title: '研判状态', dataIndex: 'review_status', width: 105, render: (v: string) => <StatusTag value={v} /> },
          {
            title: '操作',
            width: 245,
            render: (_, r) => (
              <Space size={4}>
                <Button size="small" type="link" onClick={() => setActiveFinding(r)}>查看研判</Button>
                <Button size="small" type="link" icon={<RedoOutlined />} loading={retestFindingMutation.isPending && retestingFindingId === r.id} onClick={() => retestFindingMutation.mutate(r.id)}>复测</Button>
                <Button size="small" type="link" icon={<BugOutlined />} loading={convertToDefectMutation.isPending && convertingId === r.id} onClick={() => convertToDefectMutation.mutate(r.id)}>转缺陷</Button>
              </Space>
            ),
          },
        ]}
      />
    );
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="安全测试"
        subtitle="严格校验项目授权目标白名单，支持被动与受控安全扫描、主动扫描审批及漏洞研判闭环"
        extra={
          <Space>
            {returnTo ? <Button onClick={() => navigate(returnTo)}>返回用例</Button> : null}
            <Button type="primary" icon={<PlusOutlined />} onClick={() => { setEditingScan(null); setFormModalOpen(true); }}>新建扫描配置</Button>
          </Space>
        }
      />

      <SecurityEnginesBanner projectId={projectId} isExecuting={executeScanMutation.isPending} />

      <Card size="small">
        <Tabs items={[{ key: 'scans', label: `扫描配置 (${scansQuery.data?.length ?? 0})`, children: renderScansTab() }, { key: 'findings', label: `安全发现 (${findingsQuery.data?.length ?? 0})`, children: renderFindingsTab() }]} />
      </Card>

      <SecurityScanFormModal open={formModalOpen} projectId={projectId} editingScan={editingScan} targets={targetsQuery.data ?? []} environments={envsQuery.data ?? []} onCancel={() => { setFormModalOpen(false); setEditingScan(null); }} onSuccess={() => void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.scans(projectId) })} />
      <SecurityScanCloneModal projectId={projectId} cloneTarget={cloneTarget} onCancel={() => setCloneTarget(null)} onSuccess={() => void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.scans(projectId) })} />
      <ActiveScanApprovalModal projectId={projectId} approvalTarget={approvalTarget} onCancel={() => setApprovalTarget(null)} onSuccess={() => void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.scans(projectId) })} />
      <SecurityFindingDrawer projectId={projectId} finding={activeFinding} onClose={() => setActiveFinding(null)} onReviewed={() => void queryClient.invalidateQueries({ queryKey: queryKeys.securityTesting.findings(projectId) })} />
    </div>
  );
}
