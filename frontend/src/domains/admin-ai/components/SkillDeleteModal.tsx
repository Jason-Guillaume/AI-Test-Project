/**
 * Skill 删除前引用检查确认弹窗：展示引用 Agent 并在存在启用引用时要求确认强制解绑。
 */
import { DeleteOutlined, WarningOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Checkbox, Descriptions, Modal, Space, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { adminAiApi } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { AgentSkillOut } from '@/shared/api/types';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';

export function SkillDeleteModal({
  projectId,
  skill,
  onClose,
  onDeleted,
}: {
  projectId: number;
  skill: AgentSkillOut | null;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const { message } = App.useApp();
  const [forceUnbind, setForceUnbind] = useState(false);

  useEffect(() => {
    if (skill) setForceUnbind(false);
  }, [skill]);

  const refsQuery = useQuery({
    queryKey: ['admin', 'skill-references', projectId, skill?.id],
    queryFn: () => adminAiApi.getSkillReferences(projectId, skill!.id),
    enabled: Boolean(projectId && skill),
  });

  const deleteMutation = useMutation({
    mutationFn: () => adminAiApi.deleteSkill(projectId, skill!.id, forceUnbind),
    onSuccess: () => {
      message.success(`Skill「${skill?.name}」已删除`);
      onDeleted();
      onClose();
    },
    onError: (err) => message.error(getErrorMessage(err, '删除 Skill 失败')),
  });

  const refs = refsQuery.data;
  const blocked = Boolean(refs && !refs.can_delete && !forceUnbind);

  return (
    <Modal
      title={
        <Space>
          <WarningOutlined style={{ color: '#faad14' }} />
          <span>删除 Skill 影响确认 · {skill?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(skill)}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button
            danger
            type="primary"
            icon={<DeleteOutlined />}
            disabled={!refs || blocked}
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
        <LoadingState tip="正在检查 Skill 引用依赖..." />
      ) : refsQuery.isError ? (
        <ErrorState error={refsQuery.error} onRetry={refsQuery.refetch} />
      ) : refs ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          <Alert
            type={refs.can_delete ? 'info' : 'warning'}
            showIcon
            message={
              refs.agents.count === 0
                ? '当前 Skill 未被任何 Agent 绑定，可安全删除。'
                : refs.can_delete
                  ? `仅有已停用 Agent 引用此 Skill，可直接删除。`
                  : `当前 Skill 正被启用中的 Agent 引用，需先解绑或勾选强制解绑后删除。`
            }
          />
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label={`绑定 Agent (${refs.agents.count})`}>
              {refs.agents.items.length ? (
                <Space wrap>
                  {refs.agents.items.map((a) => (
                    <Tag key={a.id} color={a.enabled ? 'blue' : 'default'}>
                      {a.name} ({a.slug})
                    </Tag>
                  ))}
                </Space>
              ) : '无'}
            </Descriptions.Item>
          </Descriptions>
          {!refs.can_delete ? (
            <Checkbox checked={forceUnbind} onChange={(e) => setForceUnbind(e.target.checked)}>
              强制从以上 Agent 的 allowed_skills 中解绑并删除
            </Checkbox>
          ) : null}
        </Space>
      ) : null}
    </Modal>
  );
}
