/**
 * Agent Team 删除前影响确认弹窗：检查活跃协作任务引用，阻断不安全删除。
 */
import { DeleteOutlined, WarningOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Modal, Space, Tag } from 'antd';
import { teamsApi, type AgentTeamOut } from '../api/teamsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';

export function TeamDeleteModal({
  projectId,
  team,
  onClose,
  onDeleted,
}: {
  projectId: number;
  team: AgentTeamOut | null;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const { message } = App.useApp();

  const refsQuery = useQuery({
    queryKey: ['admin', 'team-references', projectId, team?.id],
    queryFn: () => teamsApi.getTeamReferences(projectId, team!.id),
    enabled: Boolean(projectId && team),
  });

  const deleteMutation = useMutation({
    mutationFn: () => teamsApi.deleteTeam(projectId, team!.id),
    onSuccess: () => {
      message.success(`团队「${team?.name}」已受控删除`);
      onDeleted();
      onClose();
    },
    onError: (err) => message.error(getErrorMessage(err, '删除团队失败')),
  });

  const refs = refsQuery.data;

  return (
    <Modal
      title={
        <Space>
          <WarningOutlined style={{ color: '#faad14' }} />
          <span>删除团队影响确认 · {team?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(team)}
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
        <LoadingState tip="正在检查团队活跃任务引用..." />
      ) : refsQuery.isError ? (
        <ErrorState error={refsQuery.error} onRetry={refsQuery.refetch} />
      ) : refs ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          <Alert
            type={refs.can_delete ? 'info' : 'error'}
            showIcon
            message={
              refs.can_delete
                ? '当前团队无活跃任务阻断，可安全软删除。'
                : `当前团队无法删除：${refs.blocking_reasons.join('；')}`
            }
          />
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="活跃协作任务">
              {refs.active_tasks.count ? (
                <Space wrap>
                  {refs.active_tasks.items.map((t) => (
                    <Tag key={t.id} color="orange">#{t.id} {t.title} ({t.phase})</Tag>
                  ))}
                </Space>
              ) : '无'}
            </Descriptions.Item>
            <Descriptions.Item label="累计历史任务 / 会话">
              {refs.total_tasks_count} 个任务 / {refs.sessions_count} 个会话
            </Descriptions.Item>
          </Descriptions>
        </Space>
      ) : null}
    </Modal>
  );
}
