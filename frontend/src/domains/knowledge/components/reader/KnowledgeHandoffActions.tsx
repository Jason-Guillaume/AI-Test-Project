/**
 * SuperAgent 知识交接 6 项快捷动作卡片（KC10）：
 * 复用现有 PageContext 与全局 SuperAgentPanel，先调用 /handoff/preview 校验作用域清单再交接。
 */
import { RobotOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { App, Button, Card, Space, Typography } from 'antd';
import {
  knowledgeCenterApi,
  type HandoffActionKey,
} from '@/domains/knowledge/api/knowledgeCenterApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { usePageContext } from '@/shared/context/PageContext';

interface Props {
  projectId: number;
  baseId?: number;
  documentId: number;
  documentVersion: number;
  projectionRevision?: string;
  documentTitle: string;
  sectionId?: number;
  sectionTitle?: string;
}

const HANDOFF_ACTIONS: Array<{ key: HandoffActionKey; label: string }> = [
  { key: 'extract_test_points', label: '提取测试点' },
  { key: 'generate_test_cases', label: '生成测试用例' },
  { key: 'analyze_security_risks', label: '分析安全风险' },
  { key: 'analyze_version_diff', label: '分析版本差异' },
  { key: 'check_test_coverage', label: '核查测试覆盖' },
  { key: 'knowledge_qa', label: '知识深度问答' },
];

export function KnowledgeHandoffActions({
  projectId,
  baseId,
  documentId,
  documentVersion,
  projectionRevision,
  documentTitle,
  sectionId,
  sectionTitle,
}: Props) {
  const { message } = App.useApp();
  const { addExtraRef, setHandoffDraft, setPanelOpen } = usePageContext();

  const handoffMut = useMutation({
    mutationFn: (actionKey: HandoffActionKey) =>
      knowledgeCenterApi.previewHandoff(projectId, {
        action_key: actionKey,
        knowledge_base_id: baseId ?? null,
        document_id: documentId,
        section_ids: sectionId ? [sectionId] : [],
        expected_document_version: documentVersion,
        expected_projection_revision: projectionRevision ?? null,
        user_note: '',
      }),
    onSuccess: (res) => {
      if (!res.allowed) {
        message.warning(`当前角色仅允许只读操作，无法执行「${res.action_label}」`);
        return;
      }
      const refs = res.context_refs ?? [];
      const mappedRefs = refs.map((ref) => ({
        key: ref.key,
        resource_type: ref.resource_type,
        resource_id: ref.resource_id,
        label: ref.label,
        revision: ref.revision,
        path: ref.path,
      }));
      if (mappedRefs.length > 0) {
        for (const ref of mappedRefs) {
          addExtraRef(ref);
        }
      } else {
        addExtraRef({
          key: `knowledge-${documentId}-${sectionId ?? 'doc'}-v${documentVersion}`,
          resource_type: sectionId ? 'knowledge_section' : 'knowledge_document',
          resource_id: sectionId ?? documentId,
          label: sectionTitle ? `${documentTitle} / ${sectionTitle}` : documentTitle,
          revision: `v${documentVersion}`,
        });
      }
      setHandoffDraft({
        action_key: res.action_key,
        action_label: res.action_label,
        access_mode: res.access_mode,
        manifest_digest: res.manifest_digest,
        prefilled_prompt: res.prefilled_prompt,
        context_refs: mappedRefs,
        created_at: Date.now(),
      });
      setPanelOpen(true);
      if (res.scope_drifted && res.drift_warnings?.length) {
        message.warning(`作用域存在版本漂移提示：${res.drift_warnings.join('；')}`);
      } else {
        message.success(`已交接「${res.action_label}」作用域清单至 SuperAgent`);
      }
    },
    onError: (e) => message.error(getErrorMessage(e, '知识交接校验失败')),
  });

  return (
    <Card
      size="small"
      title={
        <Space size={6}>
          <RobotOutlined style={{ color: 'var(--atp-brand)' }} />
          <span>交接给 SuperAgent</span>
        </Space>
      }
    >
      <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 8 }}>
        基于当前文档/章节版本生成受保护作用域清单并唤起全局智能体助手：
      </Typography.Text>
      <Space wrap size={6}>
        {HANDOFF_ACTIONS.map((item) => (
          <Button
            key={item.key}
            size="small"
            loading={handoffMut.isPending && handoffMut.variables === item.key}
            onClick={() => handoffMut.mutate(item.key)}
          >
            {item.label}
          </Button>
        ))}
      </Space>
    </Card>
  );
}
