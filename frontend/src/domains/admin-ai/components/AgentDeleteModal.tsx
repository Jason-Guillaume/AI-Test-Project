/**
 * Agent 删除前引用影响确认弹窗：检查团队绑定与活跃 Worker 运行态，阻断不安全删除。
 */
import { DeleteOutlined, WarningOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Modal, Space, Tag } from 'antd';
import { adminAiApi } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { AgentConfigOut } from '@/shared/api/types';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';

export function AgentDeleteModal({
  projectId,
  agent,
  onClose,
  onDeleted,
}: {
  projectId: number;
  agent: AgentConfigOut | null;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const { message } = App.useApp();

  const refsQuery = useQuery({
    queryKey: ['admin', 'agent-references', projectId, agent?.id],
    queryFn: () => adminAiApi.getAgentReferences(projectId, agent!.id),
    enabled: Boolean(projectId && agent),
  });

  const deleteMutation = useMutation({
    mutationFn: () => adminAiApi.deleteAgent(projectId, agent!.id),
    onSuccess: () => {
      message.success(`Agent「${agent?.name}」已受控删除`);
      onDeleted();
      onClose();
    },
    onError: (err) => message.error(getErrorMessage(err, '删除 Agent 失败')),
  });

  const refs = refsQuery.data;

  return (
    <Modal
      title={
        <Space>
          <WarningOutlined style={{ color: '#faad14' }} />
          <span>删除 Agent 影响确认 · {agent?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(agent)}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button
            danger
            type="primary"
            icon={<DeleteOutlined />}
            disabled={!refs?.can_delete}
            loading={deleteMutation.isPending}
            onClick={() => deleteMutation.mutate()}
          >
            确认删除
          </Button>
        </Space>
      }
      destroyOnHidden
    >
      {refsQuery.isPending ? (
        <LoadingState tip="正在检查 Agent 依赖引用..." />
      ) : refsQuery.isError ? (
        <ErrorState error={refsQuery.error} onRetry={refsQuery.refetch} />
      ) : refs ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          <Alert
            type={refs.can_delete ? 'info' : 'error'}
            showIcon
            message={
              refs.can_delete
                ? '当前 Agent 无活跃阻断引用，可安全软删除。'
                : `当前 Agent 无法删除：${refs.blocking_reasons.join('；')}`
            }
          />
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label={`引用团队 (${refs.teams.count})`}>
              {refs.teams.items.length ? (
                <Space wrap>
                  {refs.teams.items.map((t) => (
                    <Tag key={t.id} color={t.enabled ? 'blue' : 'default'}>
                      {t.name} ({t.roles.join(',')})
                    </Tag>
                  ))}
                </Space>
              ) : '无'}
            </Descriptions.Item>
            <Descriptions.Item label="活跃 Worker / 历史会话">
              {refs.active_worker_runs_count} 个活跃执行 / {refs.total_sessions_count} 个会话
            </Descriptions.Item>
          </Descriptions>
        </Space>
      ) : null}
    </Modal>
  );
}
