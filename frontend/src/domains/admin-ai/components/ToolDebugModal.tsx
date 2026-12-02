/**
 * 平台内置工具受控调试弹窗组件（调用 POST /projects/{pid}/tools/{name}/debug）。
 */
import { BugOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Modal, Space, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { adminAiApi, type PlatformToolItem } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { StatusTag } from '@/shared/components/StatusTag';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

export function ToolDebugModal({
  projectId,
  tool,
  onClose,
  onExecuted,
}: {
  projectId: number;
  tool: PlatformToolItem | null;
  onClose: () => void;
  onExecuted?: () => void;
}) {
  const { message } = App.useApp();
  const [argsText, setArgsText] = useState('{}');
  const [outputText, setOutputText] = useState('');

  useEffect(() => {
    if (tool) {
      setArgsText('{}');
      setOutputText('');
    }
  }, [tool]);

  const debugMutation = useMutation({
    mutationFn: async () => {
      const parsed = safeJsonParse<Record<string, unknown>>(argsText || '{}');
      if (!parsed.ok || typeof parsed.data !== 'object' || Array.isArray(parsed.data) || parsed.data === null) {
        throw new Error('工具入参必须是合法的 JSON 对象');
      }
      return adminAiApi.debugTool(projectId, tool!.name, parsed.data);
    },
    onSuccess: (res) => {
      setOutputText(safeJsonStringify(res));
      message.success(`工具 ${res.tool_name} 调试执行完成`);
      onExecuted?.();
    },
    onError: (err) => message.error(getErrorMessage(err, '工具调试执行失败')),
  });

  return (
    <Modal
      title={
        <Space>
          <BugOutlined />
          <span>受控工具调试 · {tool?.name ?? ''}</span>
          {tool?.risk_level ? <StatusTag value={tool.risk_level} /> : null}
          {tool?.has_side_effects ? <Tag color="volcano">含副作用</Tag> : <Tag color="green">只读安全</Tag>}
        </Space>
      }
      open={Boolean(tool)}
      width={720}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>关闭</Button>
          <Button
            type="primary"
            icon={<PlayCircleOutlined />}
            loading={debugMutation.isPending}
            onClick={() => debugMutation.mutate()}
          >
            执行调试
          </Button>
        </Space>
      }
      destroyOnHidden
    >
      <Space direction="vertical" className="atp-full-width" size={12}>
        {tool?.has_side_effects ? (
          <Alert
            type="warning"
            showIcon
            message="该工具具有副作用（写入/触发类操作），后端仅放行项目维护者（owner）或平台管理员调试，且全量写入审计日志。"
          />
        ) : null}
        <CodeEditor
          title="调用入参 args (JSON)"
          language="json"
          height={180}
          value={argsText}
          onChange={setArgsText}
        />
        {outputText ? (
          <CodeEditor
            title="调试返回结果 (JSON)"
            language="json"
            readOnly
            height={220}
            value={outputText}
          />
        ) : null}
      </Space>
    </Modal>
  );
}
