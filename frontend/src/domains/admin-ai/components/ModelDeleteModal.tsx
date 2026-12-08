/**
 * 模型引用影响评估与安全删除/归档弹窗：展示依赖 Agent/Team/KB 数量，支持迁移至替代模型或安全归档。
 */
import { DeleteOutlined, WarningOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Checkbox, Descriptions, Modal, Select, Space, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { adminAiApi } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { ModelConfigOut } from '@/shared/api/types';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';

export function ModelDeleteModal({
  orgId,
  model,
  models,
  onClose,
  onSuccess,
}: {
  orgId: number;
  model: ModelConfigOut | null;
  models: ModelConfigOut[];
  onClose: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [replacementId, setReplacementId] = useState<number | undefined>(undefined);
  const [forceUnbind, setForceUnbind] = useState(false);

  useEffect(() => {
    if (model) {
      setReplacementId(undefined);
      setForceUnbind(false);
    }
  }, [model]);

  const refsQuery = useQuery({
    queryKey: ['admin', 'model-references', orgId, model?.id],
    queryFn: () => adminAiApi.getModelReferences(orgId, model!.id),
    enabled: Boolean(orgId && model),
  });

  const deleteMutation = useMutation({
    mutationFn: (archive: boolean) =>
      adminAiApi.deleteModel(orgId, model!.id, {
        replacement_model_id: replacementId ?? null,
        force: forceUnbind,
        archive,
      }),
    onSuccess: (res) => {
      message.success(res.archived ? '模型已安全归档停用' : '模型配置已删除');
      onSuccess();
      onClose();
    },
    onError: (err) => message.error(getErrorMessage(err, '操作模型失败')),
  });

  const refs = refsQuery.data;
  const blocked = Boolean(refs?.has_active_references && !replacementId && !forceUnbind);
  const replacementOptions = models
    .filter((m) => m.id !== model?.id && m.is_active && m.model_kind === model?.model_kind)
    .map((m) => ({ value: m.id, label: `${m.name} (${m.model_id})` }));

  return (
    <Modal
      title={
        <Space>
          <WarningOutlined style={{ color: '#faad14' }} />
          <span>引用影响检查与安全删除/归档 · {model?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(model)}
      width={660}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button
            disabled={!refs || blocked}
            loading={deleteMutation.isPending}
            onClick={() => deleteMutation.mutate(true)}
          >
            仅归档停用
          </Button>
          <Button
            danger
            type="primary"
            icon={<DeleteOutlined />}
            disabled={!refs || blocked}
            loading={deleteMutation.isPending}
            onClick={() => deleteMutation.mutate(false)}
          >
            确认删除
          </Button>
        </Space>
      }
      destroyOnHidden
    >
      {refsQuery.isPending ? (
        <LoadingState tip="正在扫描模型引用依赖..." />
      ) : refsQuery.isError ? (
        <ErrorState error={refsQuery.error} onRetry={refsQuery.refetch} />
      ) : refs ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          <Alert
            type={refs.has_active_references ? 'warning' : 'info'}
            showIcon
            message={
              refs.total_references === 0
                ? '当前模型未被任何 Agent、Team、知识库或降级链引用，可安全归档或删除。'
                : `检测到 ${refs.total_references} 处引用（其中活跃引用 ${refs.active_references_count} 处），建议先选择同类型替代模型迁移，或选择仅归档停用。`
            }
          />
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label={`Agent 引用 (${refs.agents.count})`}>
              {refs.agents.items.length ? (
                <Space wrap>{refs.agents.items.map((a) => <Tag key={a.id} color={a.enabled ? 'blue' : 'default'}>{a.name} ({a.fields.join(',')})</Tag>)}</Space>
              ) : '无'}
            </Descriptions.Item>
            <Descriptions.Item label={`Team 角色策略引用 (${refs.teams.count})`}>
              {refs.teams.items.length ? (
                <Space wrap>{refs.teams.items.map((t) => <Tag key={t.id} color={t.enabled ? 'purple' : 'default'}>{t.name} ({t.roles.join(',')})</Tag>)}</Space>
              ) : '无'}
            </Descriptions.Item>
            <Descriptions.Item label={`知识库绑定 (${refs.knowledge_bases.count})`}>
              {refs.knowledge_bases.items.length ? (
                <Space wrap>{refs.knowledge_bases.items.map((k) => <Tag key={k.id} color="cyan">{k.name} ({k.fields.join(',')})</Tag>)}</Space>
              ) : '无'}
            </Descriptions.Item>
            <Descriptions.Item label={`降级备选引用 (${refs.fallback_models.count})`}>
              {refs.fallback_models.items.length ? (
                <Space wrap>{refs.fallback_models.items.map((m) => <Tag key={m.id}>{m.name}</Tag>)}</Space>
              ) : '无'}
            </Descriptions.Item>
          </Descriptions>

          {refs.total_references > 0 ? (
            <Space direction="vertical" className="atp-full-width" size={8}>
              <Typography.Text strong>迁移至替代模型（可选，仅展示同类型启用模型）：</Typography.Text>
              <Select
                allowClear
                style={{ width: '100%' }}
                placeholder={`选择同类型 (${model?.model_kind}) 替代模型以自动迁移引用`}
                value={replacementId}
                onChange={(val) => setReplacementId(val)}
                options={replacementOptions}
              />
              {!replacementId && refs.has_active_references ? (
                <Checkbox checked={forceUnbind} onChange={(e) => setForceUnbind(e.target.checked)}>
                  未指定替代模型时，强制解除以上全部引用绑定并继续操作
                </Checkbox>
              ) : null}
            </Space>
          ) : null}
        </Space>
      ) : null}
    </Modal>
  );
}
