/**
 * Skill 新建与编辑弹窗组件：使用 Monaco Markdown 编辑器在线编写 SKILL.md 正文。
 */
import { Col, Form, Input, Modal, Row, Select, Switch } from 'antd';
import { useEffect, useState } from 'react';
import type { AgentSkillPayload } from '../api/adminAiApi';
import type { AgentSkillOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';

interface SkillFormValues {
  name: string;
  slug: string;
  version: string;
  description: string;
  tags: string[];
  allowed_roles: string[];
  enabled: boolean;
}

const DEFAULT_SKILL_MD = `# 技能规范

## 适用场景
描述该测试方法论或领域技能的触发条件。

## 执行步骤
1. 读取目标上下文与约束；
2. 按检查清单输出结构化建议。
`;

export function SkillEditorModal({
  open,
  editingSkill,
  loading,
  onCancel,
  onSubmit,
}: {
  open: boolean;
  editingSkill: AgentSkillOut | null;
  loading: boolean;
  onCancel: () => void;
  onSubmit: (payload: AgentSkillPayload & { slug: string }) => void;
}) {
  const [form] = Form.useForm<SkillFormValues>();
  const [markdownContent, setMarkdownContent] = useState(DEFAULT_SKILL_MD);

  useEffect(() => {
    if (!open) return;
    if (editingSkill) {
      form.setFieldsValue({
        name: editingSkill.name,
        slug: editingSkill.slug,
        version: editingSkill.version,
        description: editingSkill.description,
        tags: editingSkill.tags ?? [],
        allowed_roles: editingSkill.allowed_roles ?? ['viewer', 'tester', 'owner'],
        enabled: editingSkill.enabled,
      });
      setMarkdownContent(editingSkill.markdown_content || '');
    } else {
      form.resetFields();
      form.setFieldsValue({
        version: '1.0.0',
        tags: [],
        allowed_roles: ['viewer', 'tester', 'owner'],
        enabled: true,
      });
      setMarkdownContent(DEFAULT_SKILL_MD);
    }
  }, [open, editingSkill, form]);

  return (
    <Modal
      title={editingSkill ? `编辑 Skill · ${editingSkill.name}` : '新建 Skill 能力规范'}
      open={open}
      width={780}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Form
        form={form}
        layout="vertical"
        size="small"
        onFinish={(v) =>
          onSubmit({
            name: v.name.trim(),
            slug: v.slug.trim(),
            version: v.version?.trim() || '1.0.0',
            description: v.description ?? '',
            tags: v.tags ?? [],
            allowed_roles: v.allowed_roles ?? ['viewer', 'tester', 'owner'],
            enabled: v.enabled,
            markdown_content: markdownContent,
          })
        }
      >
        <Row gutter={12}>
          <Col span={10}>
            <Form.Item name="name" label="技能名称" rules={[{ required: true, message: '请输入技能名称' }]}>
              <Input placeholder="例如：接口契约边界分析" />
            </Form.Item>
          </Col>
          <Col span={8}>
            <Form.Item name="slug" label="唯一标识 Slug" rules={[{ required: true, message: '请输入 Slug' }]}>
              <Input disabled={Boolean(editingSkill)} placeholder="api-boundary-check" />
            </Form.Item>
          </Col>
          <Col span={6}>
            <Form.Item name="version" label="版本号">
              <Input placeholder="1.0.0" />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item name="description" label="简要说明">
          <Input placeholder="供轻量索引展示，Agent 据此按需加载正文" />
        </Form.Item>
        <Row gutter={12}>
          <Col span={10}>
            <Form.Item name="tags" label="分类标签">
              <Select mode="tags" placeholder="输入标签后回车" />
            </Form.Item>
          </Col>
          <Col span={10}>
            <Form.Item name="allowed_roles" label="允许调用角色">
              <Select
                mode="multiple"
                options={[
                  { value: 'viewer', label: '只读成员 (viewer)' },
                  { value: 'tester', label: '测试工程师 (tester)' },
                  { value: 'owner', label: '项目维护者 (owner)' },
                ]}
              />
            </Form.Item>
          </Col>
          <Col span={4}>
            <Form.Item name="enabled" label="启用" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item label="SKILL.md 规范正文（Markdown）">
          <CodeEditor
            title="SKILL.md"
            language="markdown"
            height={260}
            value={markdownContent}
            onChange={setMarkdownContent}
          />
        </Form.Item>
      </Form>
    </Modal>
  );
}
