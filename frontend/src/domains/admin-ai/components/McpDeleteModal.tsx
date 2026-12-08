/**
 * MCP Server 删除前引用影响确认弹窗：检查 Agent 引用并在启用引用存在时提供强制解绑选项。
 */
import { DeleteOutlined, WarningOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Checkbox, Descriptions, Modal, Space, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { adminAiApi } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { McpServerOut } from '@/shared/api/types';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';

export function McpDeleteModal({
  projectId,
  server,
  onClose,
  onDeleted,
}: {
  projectId: number;
  server: McpServerOut | null;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const { message } = App.useApp();
  const [forceUnbind, setForceUnbind] = useState(false);

  useEffect(() => {
    if (server) setForceUnbind(false);
  }, [server]);

  const refsQuery = useQuery({
    queryKey: ['admin', 'mcp-references', projectId, server?.id],
    queryFn: () => adminAiApi.getMcpServerReferences(projectId, server!.id),
    enabled: Boolean(projectId && server),
  });

  const deleteMutation = useMutation({
    mutationFn: () => adminAiApi.deleteMcpServer(projectId, server!.id, forceUnbind),
    onSuccess: () => {
      message.success(`MCP Server「${server?.name}」已删除`);
      onDeleted();
      onClose();
    },
    onError: (err) => message.error(getErrorMessage(err, '删除 MCP Server 失败')),
  });

  const refs = refsQuery.data;
  const blocked = Boolean(refs && !refs.can_delete && !forceUnbind);

  return (
    <Modal
      title={
        <Space>
          <WarningOutlined style={{ color: '#faad14' }} />
          <span>删除 MCP Server 影响检查 · {server?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(server)}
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
        <LoadingState tip="正在检查 MCP Server 引用关系..." />
      ) : refsQuery.isError ? (
        <ErrorState error={refsQuery.error} onRetry={refsQuery.refetch} />
      ) : refs ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          <Alert
            type={refs.can_delete ? 'info' : 'warning'}
            showIcon
            message={
              refs.agents.count === 0
                ? '当前 MCP Server 未被任何 Agent 引用，可安全删除。'
                : refs.can_delete
                  ? `检测到 ${refs.agents.count} 个已停用 Agent 引用此服务，可直接删除。`
                  : `当前服务正被启用中的 Agent 引用，需先解绑或勾选强制解绑后删除。`
            }
          />
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label={`关联 Agent (${refs.agents.count})`}>
              {refs.agents.items.length ? (
                <Space wrap>
                  {refs.agents.items.map((a) => (
                    <Tag key={a.id} color={a.enabled ? 'blue' : 'default'}>
                      {a.name} ({a.slug}){a.enabled ? '' : ' [已停用]'}
                    </Tag>
                  ))}
                </Space>
              ) : '无'}
            </Descriptions.Item>
          </Descriptions>
          {!refs.can_delete ? (
            <Checkbox checked={forceUnbind} onChange={(e) => setForceUnbind(e.target.checked)}>
              强制从上述 Agent 的 allowed_mcp_ids 中解绑并删除
            </Checkbox>
          ) : null}
        </Space>
      ) : null}
    </Modal>
  );
}
