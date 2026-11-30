// 测试计划的运行操作，复用已有计划执行和幂等查询接口。
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  App,
  Button,
  Descriptions,
  Form,
  Modal,
  Select,
  Space,
  Statistic,
  theme,
  Typography,
} from 'antd';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isAxiosError } from 'axios';
import { testManagementApi } from '@/features/test-management/api/testManagement';
import { getErrorMessage } from '@/shared/api/client';
import { StatusBadge } from '@/shared/ui/StatusBadge';
import { fmtTimeSec } from '@/shared/lib/format';
import { TEST_RUN_STATUS_COLOR } from '@/features/test-management/status';
import { TEST_RUN_STATUS_OPTIONS } from './constants';
import { useAuth } from '@/app/providers/AuthProvider';
import type { Environment } from '@/features/environments/contracts';
import type { TestPlan, TestRun } from '@/features/test-management/contracts';


interface RunFormValues {
  environment_id?: number | null;
}

/** 复用原执行中心的环境、幂等请求与结果弹窗，由计划列表提供数据。 */
export function PlanRunControls({
  projectId, activePlan, onClose, environments,
}: { projectId: number; activePlan: TestPlan | null; onClose: () => void; environments: Environment[] }) {
  const { message } = App.useApp();
  const { token } = theme.useToken();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const storageKey = useCallback((projectId: number) => `run-intent-${user?.id ?? 0}-${projectId}`, [user?.id]);

  const [resultRun, setResultRun] = useState<TestRun | null>(null);
  const [form] = Form.useForm<RunFormValues>();
  const projectRef = useRef(projectId);
  projectRef.current = projectId;
  type Intent = { projectId: number; planId: number; environmentId: number | null; key: string };
  const [intent, setIntent] = useState<Intent | null>(null);
  useEffect(() => {
    setResultRun(null);
    try { setIntent(JSON.parse(localStorage.getItem(storageKey(projectId)) || 'null')); }
    catch { setIntent(null); }
  }, [projectId, storageKey]);
  /** 在发送前保存幂等键，让刷新后可以核对同一次请求。 */
  const saveIntent = (value: Intent) => {
    try { localStorage.setItem(storageKey(value.projectId), JSON.stringify(value)); } catch { /* 存储不可用时仍可在当前页核对 */ }
    setIntent(value);
  };
  /** 清除已取得结果或被服务端明确拒绝的请求。 */
  const clearIntent = (submission: Intent) => {
    try { localStorage.removeItem(storageKey(submission.projectId)); } catch { /* 当前页仍可清除提交状态 */ }
    setIntent(null);
  };
  /** 只有已取得终态时，下一次执行才需要生成新的请求键。 */
  const acceptResult = (run: TestRun, submission: Intent) => {
    setResultRun(run);
    onClose();
    if (!['RUNNING', 'PENDING'].includes(run.status)) clearIntent(submission);
    void queryClient.invalidateQueries({ queryKey: ['test-runs', submission.projectId] });
  };
  /** 使用已保存的请求键核对数据库中的真实结果。 */
  const lookup = async () => {
    if (!intent) return;
    try {
      const run = await testManagementApi.getRunByRequest(intent.projectId, intent.key);
      if (projectRef.current === intent.projectId) acceptResult(run, intent);
    } catch (e) { if (projectRef.current === intent.projectId) message.warning(getErrorMessage(e, '尚未找到运行，可使用同一请求重试')); }
  };

  const runMutation = useMutation({
    mutationFn: (submission: Intent) => testManagementApi.createRun(submission.planId, { environment_id: submission.environmentId, request_key: submission.key }),
    onSuccess: (run, submission) => {
      if (projectRef.current !== submission.projectId) return;
      message.success(run.status === 'RUNNING' ? '执行中，可稍后核对结果' : '已取得执行结果');
      acceptResult(run, submission);
    },
    onError: (e, submission) => {
      if (projectRef.current !== submission.projectId) return;
      const status = isAxiosError(e) ? e.response?.status : undefined;
      if (status && [400, 403, 404, 422].includes(status)) {
        clearIntent(submission);
        message.error(getErrorMessage(e, '执行请求被拒绝'));
      } else {
        onClose();
        message.warning(getErrorMessage(e, '提交结果待确认，请核对或使用相同请求重试'));
      }
    },
  });

  return (
    <>
      {intent && <Space style={{ marginBottom: 16 }} wrap>
        <Typography.Text>请求待核对 · 计划 #{intent.planId}</Typography.Text>
        <Button onClick={() => void lookup()}>核对运行</Button>
        <Button loading={runMutation.isPending} onClick={() => runMutation.mutate(intent)}>使用相同请求重试</Button>
      </Space>}
      {/* 执行参数弹窗 */}
      <Modal
        title={activePlan ? `执行计划：${activePlan.name}` : '执行计划'}
        open={activePlan != null}
        onCancel={onClose}
        onOk={async () => {
          const values = await form.validateFields();
          if (!activePlan || intent || runMutation.isPending || projectRef.current !== projectId) return;
          const submission = { projectId, planId: activePlan.id, environmentId: values.environment_id ?? null, key: crypto.randomUUID() };
          saveIntent(submission);
          runMutation.mutate(submission);
        }}
        okButtonProps={{ disabled: intent != null }}
        confirmLoading={runMutation.isPending}
        okText="执行"
        cancelText="取消"
        destroyOnHidden
        width={460}
      >
        <Typography.Text>项目 #{projectId} · 计划 {activePlan?.name}</Typography.Text>
        <Form<RunFormValues> key={activePlan?.id} form={form} layout="vertical" preserve={false} initialValues={{ environment_id: activePlan?.environment_id }}>
          <Form.Item name="environment_id" label="执行环境（覆盖计划环境；留空使用计划环境）">
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="使用计划环境"
              options={environments.map((e) => ({ value: e.id!, label: e.display_name }))}
            />
          </Form.Item>
          <Typography.Text type="secondary">
            运行计划套件中的已启用用例。
          </Typography.Text>
        </Form>
      </Modal>

      {/* 执行结果弹窗 */}
      <Modal
        title="执行结果"
        open={resultRun != null}
        onCancel={() => setResultRun(null)}
        footer={[
          <Button key="history" onClick={() => { setResultRun(null); navigate(`/console/execution-records?tab=platform&runId=${resultRun!.id}&projectId=${resultRun!.project_id}`); }}>
            查看执行记录
          </Button>,
          <Button key="close" type="primary" onClick={() => setResultRun(null)}>
            关闭
          </Button>,
        ]}
        width={560}
      >
        {resultRun && (
          <>
            <Space style={{ marginBottom: 12 }}>
              <StatusBadge
                value={resultRun.status}
                options={TEST_RUN_STATUS_OPTIONS}
                colors={TEST_RUN_STATUS_COLOR}
              />
              <Typography.Text type="secondary">执行 #{resultRun.id}</Typography.Text>
            </Space>
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label="计划ID">{resultRun.plan_id ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="环境ID">{resultRun.environment_id ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="开始">{fmtTimeSec(resultRun.started_at)}</Descriptions.Item>
              <Descriptions.Item label="结束">{fmtTimeSec(resultRun.finished_at)}</Descriptions.Item>
            </Descriptions>
            <Space style={{ marginTop: 16, width: '100%', justifyContent: 'space-around' }} wrap>
              <Statistic title="总数" value={resultRun.total} />
              <Statistic title="通过" value={resultRun.passed} valueStyle={{ color: token.colorSuccess }} />
              <Statistic title="失败" value={resultRun.failed} valueStyle={{ color: token.colorError }} />
              <Statistic title="跳过" value={resultRun.skipped} />
              <Statistic title="错误" value={resultRun.error} valueStyle={{ color: token.colorWarning }} />
            </Space>
          </>
        )}
      </Modal>
    </>
  );
}
