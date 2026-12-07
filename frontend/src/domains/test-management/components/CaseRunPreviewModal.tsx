/**
 * 直接运行确认：服务端展开去重后的不可变清单预览、预览摘要防漂移确认、环境与并行策略、多绑定选择，无需测试计划。
 */
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, App, Checkbox, Form, Input, InputNumber, Modal, Segmented, Select, Space, Statistic, Table, Tag } from 'antd';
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
  const [confirmEnv, setConfirmEnv] = useState(false);
  const [staleNotice, setStaleNotice] = useState<string | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState<string>(() => crypto.randomUUID());

  useEffect(() => {
    setChosen({});
    setName('');
    setConfirmEnv(false);
    setStaleNotice(null);
    setIdempotencyKey(crypto.randomUUID());
  }, [selection]);

  const envs = useQuery({
    queryKey: queryKeys.projects.environments(projectId),
    queryFn: () => projectsApi.listEnvironments(projectId),
    enabled: Boolean(selection),
  });
  const selectedEnv = (envs.data ?? []).find((e) => e.id === environmentId);
  const linkIds = useMemo(() => Object.values(chosen), [chosen]);
  const body = useMemo(
    () => ({
      ...selection,
      environment_id: environmentId ?? null,
      link_ids: linkIds,
      execution_mode: mode,
      max_concurrency: concurrency,
      timeout_seconds: 15,
    }),
    [selection, environmentId, linkIds, mode, concurrency],
  );
  const preview = useQuery({
    queryKey: ['project', projectId, 'case-run-preview', body],
    queryFn: () => executionApi.previewRun(projectId, body),
    enabled: Boolean(selection),
  });
  const data = preview.data;

  useEffect(() => {
    if (data?.preview_digest) {
      setIdempotencyKey(crypto.randomUUID());
    }
  }, [data?.preview_digest]);

  const start = useMutation({
    mutationFn: () =>
      executionApi.startRun(projectId, {
        ...body,
        name,
        idempotency_key: idempotencyKey,
        preview_digest: data?.preview_digest || undefined,
        confirm_environment: confirmEnv,
      }),
    onSuccess: (run) => {
      message.success(`已创建运行 #${run.id}`);
      onStarted(run.id);
      onClose();
    },
    onError: (e) => {
      const msg = getErrorMessage(e);
      if (msg.includes('预览') || msg.includes('变化') || msg.includes('冲突')) {
        setStaleNotice(msg);
        void preview.refetch();
      }
      message.error(msg);
    },
  });

  const needsEnvConfirm = Boolean(data && data.auto_count > 0 && (selectedEnv?.is_production || environmentId == null));
  const blocked = !data || data.case_count === 0 || data.ambiguous_count > 0 || (needsEnvConfirm && !confirmEnv);

  return (
    <Modal
      open={Boolean(selection)}
      title={title ?? '运行所选用例'}
      width={920}
      okText="确认并开始运行"
      onCancel={onClose}
      okButtonProps={{ disabled: blocked, loading: start.isPending }}
      onOk={() => start.mutate()}
      destroyOnHidden
    >
      <Space direction="vertical" style={{ width: '100%' }} size={12}>
        <Form layout="inline">
          <Form.Item label="运行名称">
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="默认按用例数命名" style={{ width: 190 }} />
          </Form.Item>
          <Form.Item label="环境">
            <Select
              allowClear
              style={{ width: 180 }}
              placeholder="选择执行环境"
              value={environmentId}
              onChange={(v) => { setEnvironmentId(v); setConfirmEnv(false); }}
              loading={envs.isPending}
              options={(envs.data ?? []).map((e) => ({ value: e.id, label: e.is_production ? `${e.name}（生产）` : e.name }))}
            />
          </Form.Item>
          <Form.Item label="执行方式">
            <Segmented
              value={mode}
              onChange={(v) => setMode(v as 'serial' | 'parallel')}
              options={[{ label: '串行', value: 'serial' }, { label: '并行', value: 'parallel' }]}
            />
          </Form.Item>
          {mode === 'parallel' ? (
            <Form.Item label="并发上限">
              <InputNumber min={1} max={16} value={concurrency} onChange={(v) => setConcurrency(v ?? 4)} />
            </Form.Item>
          ) : null}
        </Form>
        {staleNotice ? (
          <Alert
            type="error"
            showIcon
            message="执行清单已变更"
            description={`${staleNotice}，请核对最新预览后重新确认启动。`}
            action={<a onClick={() => { setStaleNotice(null); void preview.refetch(); }}>刷新最新预览</a>}
          />
        ) : null}
        {preview.isError ? <Alert type="error" showIcon message={getErrorMessage(preview.error)} /> : null}
        {data ? (
          <>
            <Space size={28} wrap>
              <Statistic title="用例" value={data.case_count} />
              <Statistic title="自动执行" value={data.auto_count} suffix={`/ 唯一执行组 ${data.unique_auto_target_count}`} />
              <Statistic title="手工登记" value={data.manual_count} />
              <Statistic title="不在此执行" value={data.not_runnable_count} />
              {data.preview_digest ? <Tag>清单摘要 {data.preview_digest.slice(0, 12)}</Tag> : null}
              {data.effective_config_version ? <Tag color="geekblue">配置版本 {data.effective_config_version.slice(0, 12)}</Tag> : null}
              {data.has_sensitive_material ? <Tag color="blue">敏感参数已脱敏隔离</Tag> : null}
            </Space>
            {(data.warnings ?? []).map((w) => <Alert key={w} type="warning" showIcon message={w} />)}
            {needsEnvConfirm ? (
              <Checkbox checked={confirmEnv} onChange={(e) => setConfirmEnv(e.target.checked)}>
                {selectedEnv?.is_production ? `我已确认向生产环境「${selectedEnv.name}」发起自动测试请求` : '我已确认在未选环境情况下使用接口定义完整地址执行'}
              </Checkbox>
            ) : null}
            {data.ambiguous_count > 0 ? <Alert type="warning" showIcon message={`${data.ambiguous_count} 条用例存在多个可执行绑定，请在下表中选择`} /> : null}
            <Table<CaseRunTargetOut>
              rowKey={(t) => `${t.case_id}-${t.link_id ?? t.mode}`}
              size="small"
              dataSource={data.targets}
              pagination={{ pageSize: 10 }}
              columns={[
                { title: '用例', render: (_, t) => `${t.case_key} ${t.case_title}` },
                { title: '版本', width: 60, render: (_, t) => `v${t.case_version}` },
                { title: '方式', width: 170, render: (_, t) => <Tag color={MODE_TAG[t.mode]?.color}>{MODE_TAG[t.mode]?.label ?? t.mode}</Tag> },
                {
                  title: '执行目标 / 去重策略',
                  render: (_, t) =>
                    t.mode === 'ambiguous' ? (
                      <Select
                        size="small"
                        style={{ width: 260 }}
                        placeholder="选择要运行的绑定"
                        value={chosen[t.case_id]}
                        onChange={(v) => setChosen((prev) => ({ ...prev, [t.case_id]: v }))}
                        options={(t.candidate_link_ids ?? []).map((id, i) => ({ value: id, label: t.candidate_labels?.[i] ?? `绑定 #${id}` }))}
                      />
                    ) : (
                      <Space size={4} wrap>
                        <span>{t.asset_title ? `${t.asset_title}${t.asset_revision ? ` · r${t.asset_revision}` : ''}` : t.reason}</span>
                        {t.mode === 'auto' ? (
                          <Tag color={t.shared_execution_policy === 'allow' ? 'green' : 'default'}>
                            {t.shared_execution_policy === 'allow' ? '幂等可共享' : '独立执行'}
                          </Tag>
                        ) : null}
                      </Space>
                    ),
                },
              ]}
            />
          </>
        ) : null}
      </Space>
    </Modal>
  );
}
