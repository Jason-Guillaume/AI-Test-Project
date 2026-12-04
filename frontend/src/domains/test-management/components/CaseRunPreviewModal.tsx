/**
 * 直接运行确认：服务端展开去重后的目标预览（手工/自动/专业执行器/仅证据）、环境与并行策略、多绑定选择，无需测试计划。
 */
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, App, Form, Input, InputNumber, Modal, Segmented, Select, Space, Statistic, Table, Tag } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { executionApi, type CaseRunSelection, type CaseRunTargetOut } from '@/domains/test-management/api/executionApi';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';

const MODE_TAG: Record<string, { label: string; color: string }> = {
  manual: { label: '手工登记', color: 'blue' },
  auto: { label: '自动执行', color: 'cyan' },
  dedicated: { label: '需专业执行器（不执行）', color: 'default' },
  evidence: { label: '代码结果证据（不执行）', color: 'purple' },
  ambiguous: { label: '需选择绑定', color: 'orange' },
};

interface CaseRunPreviewModalProps {
  projectId: number;
  selection: Pick<CaseRunSelection, 'case_ids' | 'execution_set_id'> | null;
  title?: string;
  onClose: () => void;
  onStarted: (runId: number) => void;
}

export function CaseRunPreviewModal({ projectId, selection, title, onClose, onStarted }: CaseRunPreviewModalProps) {
  const { message } = App.useApp();
  const [environmentId, setEnvironmentId] = useState<number | undefined>();
  const [mode, setMode] = useState<'serial' | 'parallel'>('serial');
  const [concurrency, setConcurrency] = useState(4);
  const [name, setName] = useState('');
  const [chosen, setChosen] = useState<Record<number, number>>({});
  useEffect(() => { setChosen({}); setName(''); }, [selection]);

  const envs = useQuery({
    queryKey: queryKeys.projects.environments(projectId),
    queryFn: () => projectsApi.listEnvironments(projectId),
    enabled: Boolean(selection),
  });
  const linkIds = useMemo(() => Object.values(chosen), [chosen]);
  const body = useMemo(() => ({ ...selection, environment_id: environmentId ?? null, link_ids: linkIds }), [selection, environmentId, linkIds]);
  const preview = useQuery({
    queryKey: ['project', projectId, 'case-run-preview', body],
    queryFn: () => executionApi.previewRun(projectId, body),
    enabled: Boolean(selection),
  });
  const start = useMutation({
    mutationFn: () => executionApi.startRun(projectId, {
      ...body, name, execution_mode: mode, max_concurrency: concurrency, timeout_seconds: 15, idempotency_key: crypto.randomUUID(),
    }),
    onSuccess: (run) => { message.success(`已创建运行 #${run.id}`); onStarted(run.id); onClose(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const data = preview.data;
  const blocked = !data || data.case_count === 0 || data.ambiguous_count > 0;

  return (
    <Modal open={Boolean(selection)} title={title ?? '运行所选用例'} width={900} okText="开始运行" onCancel={onClose}
      okButtonProps={{ disabled: blocked, loading: start.isPending }} onOk={() => start.mutate()} destroyOnHidden>
      <Space direction="vertical" style={{ width: '100%' }} size={12}>
        <Form layout="inline">
          <Form.Item label="运行名称"><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="默认按用例数命名" style={{ width: 200 }} /></Form.Item>
          <Form.Item label="环境">
            <Select allowClear style={{ width: 180 }} placeholder="选择执行环境" value={environmentId} onChange={setEnvironmentId}
              loading={envs.isPending} options={(envs.data ?? []).map((e) => ({ value: e.id, label: e.name }))} />
          </Form.Item>
          <Form.Item label="执行方式">
            <Segmented value={mode} onChange={(v) => setMode(v as 'serial' | 'parallel')} options={[{ label: '串行', value: 'serial' }, { label: '并行', value: 'parallel' }]} />
          </Form.Item>
          {mode === 'parallel' ? (
            <Form.Item label="并发上限"><InputNumber min={1} max={16} value={concurrency} onChange={(v) => setConcurrency(v ?? 4)} /></Form.Item>
          ) : null}
        </Form>
        {preview.isError ? <Alert type="error" showIcon message={getErrorMessage(preview.error)} /> : null}
        {data ? (
          <>
            <Space size={32} wrap>
              <Statistic title="用例" value={data.case_count} />
              <Statistic title="自动执行" value={data.auto_count} suffix={`/ 去重后 ${data.unique_auto_target_count}`} />
              <Statistic title="手工登记" value={data.manual_count} />
              <Statistic title="不在此执行" value={data.not_runnable_count} />
            </Space>
            {(data.warnings ?? []).map((w) => <Alert key={w} type="warning" showIcon message={w} />)}
            {data.ambiguous_count > 0 ? <Alert type="warning" showIcon message={`${data.ambiguous_count} 条用例存在多个可执行绑定，请在下表中选择`} /> : null}
            <Table<CaseRunTargetOut> rowKey={(t) => `${t.case_id}-${t.link_id ?? t.mode}`} size="small" dataSource={data.targets}
              pagination={{ pageSize: 10 }} columns={[
                { title: '用例', render: (_, t) => `${t.case_key} ${t.case_title}` },
                { title: '版本', width: 60, render: (_, t) => `v${t.case_version}` },
                { title: '方式', width: 190, render: (_, t) => <Tag color={MODE_TAG[t.mode]?.color}>{MODE_TAG[t.mode]?.label ?? t.mode}</Tag> },
                { title: '执行目标 / 说明', render: (_, t) => (t.mode === 'ambiguous' ? (
                  <Select size="small" style={{ width: 260 }} placeholder="选择要运行的绑定" value={chosen[t.case_id]}
                    onChange={(v) => setChosen((prev) => ({ ...prev, [t.case_id]: v }))}
                    options={(t.candidate_link_ids ?? []).map((id, i) => ({ value: id, label: t.candidate_labels?.[i] ?? `绑定 #${id}` }))} />
                ) : t.asset_title ? `${t.asset_title}${t.asset_revision ? ` · v${t.asset_revision}` : ''}` : t.reason) },
              ]} />
          </>
        ) : null}
      </Space>
    </Modal>
  );
}
