/**
 * 手工执行结果登记：基于运行冻结的不可变步骤快照（step_snapshot）逐条记录实际观察，
 * 支持保存草稿与终态提交、乐观锁冲突保草稿、步骤级错误定位与受控产物附件上传。
 */
import { UploadOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Form, Input, Modal, Radio, Space, Tag, Typography, Upload } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { executionApi, type ManualResultUpdate } from '@/domains/test-management/api/executionApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { ArtifactOut, TestResultOut } from '@/shared/api/types';

interface ManualResultModalProps {
  projectId: number;
  runId: number;
  result: TestResultOut | null;
  onClose: () => void;
  onSaved: () => void;
}

interface SnapshotStep {
  index: number;
  action: string;
  expected: string;
  required?: boolean;
}

const STEP_OPTIONS = [
  { value: 'passed', label: '通过' },
  { value: 'failed', label: '失败' },
  { value: 'blocked', label: '阻塞' },
  { value: 'skipped', label: '跳过' },
  { value: 'not_run', label: '未执行' },
];

export function ManualResultModal({ projectId, runId, result, onClose, onSaved }: ManualResultModalProps) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{
    status: ManualResultUpdate['status'];
    actual_result: string;
    comment: string;
    steps: { status: string; actual: string; skip_reason?: string }[];
  }>();
  const [attachments, setAttachments] = useState<ArtifactOut[]>([]);
  const [stepErrors, setStepErrors] = useState<Record<number, string>>({});
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [expectedVersion, setExpectedVersion] = useState<number | undefined>();

  const snapshotSteps = useMemo<SnapshotStep[]>(() => {
    const raw = (result?.metrics_json?.step_snapshot as SnapshotStep[] | undefined) ?? [];
    return Array.isArray(raw) ? raw : [];
  }, [result]);

  useEffect(() => {
    if (!result) return;
    const prevLogs = (result.step_logs ?? []) as Array<{ index: number; status?: string; actual?: string; skip_reason?: string }>;
    const byIdx = new Map(prevLogs.map((l) => [l.index, l]));
    const draftStatus = String(result.metrics_json?.draft_status || '');
    const initStatus = (result.status !== 'unexecuted' ? result.status : (draftStatus || 'passed')) as ManualResultUpdate['status'];
    form.setFieldsValue({
      status: initStatus,
      actual_result: result.actual_result || '',
      comment: String(result.metrics_json?.comment || result.error_message || ''),
      steps: snapshotSteps.map((s) => ({
        status: byIdx.get(s.index)?.status ?? 'not_run',
        actual: byIdx.get(s.index)?.actual ?? '',
        skip_reason: byIdx.get(s.index)?.skip_reason ?? '',
      })),
    });
    setExpectedVersion(result.version ?? 1);
    setAttachments([]);
    setStepErrors({});
    setConflictMsg(null);
  }, [result, snapshotSteps, form]);

  const watchedStepsRaw = Form.useWatch('steps', form);
  const progress = useMemo(() => {
    const watchedSteps = watchedStepsRaw ?? [];
    const reqTotal = snapshotSteps.filter((s) => s.required !== false).length;
    const reqDone = snapshotSteps.filter((s, idx) => s.required !== false && watchedSteps[idx]?.status && watchedSteps[idx]?.status !== 'not_run').length;
    const failed = watchedSteps.filter((s) => s?.status === 'failed').length;
    const blocked = watchedSteps.filter((s) => s?.status === 'blocked').length;
    const pending = snapshotSteps.length - watchedSteps.filter((s) => s?.status && s.status !== 'not_run').length;
    return { reqTotal, reqDone, failed, blocked, pending };
  }, [snapshotSteps, watchedStepsRaw]);

  const upload = useMutation({
    mutationFn: (file: File) => executionApi.uploadManualAttachment(projectId, runId, result!.id, file),
    onSuccess: (art) => {
      setAttachments((prev) => [...prev, art]);
      message.success(`已上传附件 ${art.name}`);
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const save = useMutation({
    mutationFn: async (submissionMode: 'draft' | 'final') => {
      const values = await form.validateFields();
      const prevIds = (result?.metrics_json?.attachment_artifact_ids as number[] | undefined) ?? [];
      return executionApi.recordManual(projectId, runId, result!.id, {
        status: values.status,
        actual_result: values.actual_result ?? '',
        comment: values.comment ?? '',
        submission_mode: submissionMode,
        expected_version: expectedVersion,
        attachment_artifact_ids: [...prevIds, ...attachments.map((a) => a.id)],
        step_results: (values.steps ?? []).map((s, index) => ({
          index,
          status: (s.status || 'not_run') as 'passed',
          actual: s.actual ?? '',
          skip_reason: s.skip_reason ?? '',
        })),
      });
    },
    onSuccess: (_, mode) => {
      setStepErrors({});
      setConflictMsg(null);
      message.success(mode === 'draft' ? '已保存手工草稿（未计为最终结论）' : '已提交手工最终结果');
      onSaved();
      onClose();
    },
    onError: (e: unknown) => {
      const resp = (e as { response?: { status?: number; data?: { details?: { step_errors?: Array<{ index: number; message: string }> } } } })?.response;
      const errs = resp?.data?.details?.step_errors;
      if (Array.isArray(errs)) {
        setStepErrors(Object.fromEntries(errs.map((x) => [x.index, x.message])));
      }
      const msg = getErrorMessage(e);
      if (resp?.status === 409) {
        setConflictMsg(`${msg}（您未保存的文本已保留在表单中，可刷新结果版本后重新提交）`);
      }
      message.error(msg);
    },
  });

  const preconditions = String(result?.metrics_json?.preconditions || '');
  const expectedResult = String(result?.metrics_json?.expected_result || '');

  return (
    <Modal
      open={Boolean(result)}
      title={`登记实际结果：${result?.case_title ?? ''}（快照 v${String(result?.metrics_json?.case_version ?? 1)}）`}
      width={780}
      onCancel={onClose}
      destroyOnHidden
      footer={[
        <Button key="cancel" onClick={onClose}>取消</Button>,
        <Button key="draft" loading={save.isPending} disabled={save.isPending} onClick={() => save.mutate('draft')}>保存草稿</Button>,
        <Button key="final" type="primary" loading={save.isPending} disabled={save.isPending} onClick={() => save.mutate('final')}>提交最终结果</Button>,
      ]}
    >
      <Space direction="vertical" style={{ width: '100%' }} size={10}>
        {conflictMsg ? <Alert type="warning" showIcon message="版本冲突" description={conflictMsg} /> : null}
        {snapshotSteps.length > 0 ? (
          <Space wrap>
            <Tag color="blue">必选步骤 {progress.reqDone} / {progress.reqTotal}</Tag>
            <Tag color="error">失败 {progress.failed}</Tag>
            <Tag color="warning">阻塞 {progress.blocked}</Tag>
            <Tag>待执行 {progress.pending}</Tag>
          </Space>
        ) : (
          <Alert type="info" showIcon message="当前用例无拆解步骤，提交最终结论时必须填写实际观察结果。" />
        )}
        <Form form={form} layout="vertical">
          {preconditions ? <Typography.Paragraph type="secondary">前置条件（快照只读）：{preconditions}</Typography.Paragraph> : null}
          {snapshotSteps.map((step) => (
            <Space key={step.index} direction="vertical" style={{ width: '100%', marginBottom: 8, padding: 8, borderRadius: 6, border: stepErrors[step.index] ? '1px solid #ff4d4f' : '1px solid var(--ant-color-border)' }} size={4}>
              <Space>
                <Typography.Text strong>{`步骤 ${step.index + 1}：${step.action}`}</Typography.Text>
                {step.required !== false ? <Tag color="purple">必选</Tag> : <Tag>可选</Tag>}
              </Space>
              <Typography.Text type="secondary">预期（快照只读）：{step.expected || '—'}</Typography.Text>
              <Space wrap>
                <Form.Item name={['steps', step.index, 'status']} noStyle>
                  <Radio.Group size="small" optionType="button" options={STEP_OPTIONS} />
                </Form.Item>
                <Form.Item name={['steps', step.index, 'actual']} noStyle>
                  <Input size="small" placeholder="实际观察结果 / 跳过原因" style={{ width: 320 }} />
                </Form.Item>
              </Space>
              {stepErrors[step.index] ? <Typography.Text type="danger">{stepErrors[step.index]}</Typography.Text> : null}
            </Space>
          ))}
          <Form.Item label="整体结论" name="status" rules={[{ required: true }]}>
            <Radio.Group optionType="button" options={[{ value: 'passed', label: '通过' }, { value: 'failed', label: '失败' }, { value: 'blocked', label: '阻塞' }, { value: 'skipped', label: '跳过' }]} />
          </Form.Item>
          <Form.Item label={`实际观察结果${expectedResult ? `（预期快照：${expectedResult}）` : ''}`} name="actual_result">
            <Input.TextArea rows={3} maxLength={8000} />
          </Form.Item>
          <Form.Item label="备注 / 失败或跳过原因" name="comment">
            <Input.TextArea rows={2} maxLength={2000} />
          </Form.Item>
          <Space wrap>
            <Upload
              showUploadList={false}
              beforeUpload={(f) => { upload.mutate(f); return false; }}
            >
              <Button size="small" icon={<UploadOutlined />} loading={upload.isPending}>上传受控证据附件</Button>
            </Upload>
            {attachments.map((a) => <Tag key={a.id} color="blue">{a.name}</Tag>)}
          </Space>
        </Form>
      </Space>
    </Modal>
  );
}
