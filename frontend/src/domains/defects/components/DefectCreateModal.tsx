/**
 * 禅道风格新建缺陷弹窗：左侧主内容区（标题、复现步骤、实际/预期结果、接口证据、附件），右侧属性栏（模块、归类、严重度、优先级、指派人、关联用例）。
 */
import { InboxOutlined, SendOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Col, Form, Image, Input, Modal, Row, Space, Switch, Typography, Upload } from 'antd';
import type { UploadFile } from 'antd/es/upload/interface';
import { useEffect, useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { DefectApiEvidenceFields } from '@/domains/defects/components/DefectApiEvidenceFields';
import { DefectAttributeFields } from '@/domains/defects/components/DefectAttributeFields';
import {
  buildApiEvidence,
  ZENTAO_REPRO_TEMPLATE,
  type ApiEvidenceFormFields,
  type DefectCategory,
  type DefectPriority,
  type DefectSeverity,
} from '@/domains/defects/constants/defectOptions';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectOut } from '@/shared/api/types';

interface DefectCreateFormValues extends ApiEvidenceFormFields {
  title: string;
  module_name?: string;
  category: DefectCategory;
  severity: DefectSeverity;
  priority: DefectPriority;
  assignee_user_id?: number;
  linked_case_id?: number;
  reproduction_steps?: string;
  actual_result?: string;
  expected_result?: string;
  root_cause?: string;
}

interface DefectCreateModalProps {
  projectId: number;
  open: boolean;
  defaultCategory?: DefectCategory;
  onClose: () => void;
  onCreatedAndShare?: (defect: DefectOut) => void;
}

export function DefectCreateModal({
  projectId,
  open,
  defaultCategory = 'functional',
  onClose,
  onCreatedAndShare,
}: DefectCreateModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm<DefectCreateFormValues>();
  const [files, setFiles] = useState<UploadFile[]>([]);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [allowPublicAttachments, setAllowPublicAttachments] = useState(false);
  const [shareAfterCreate, setShareAfterCreate] = useState(false);

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  const handlePreviewFile = (file: UploadFile) => {
    const isImg = (file.type ?? '').startsWith('image/') || /\.(png|jpe?g|webp|gif)$/i.test(file.name);
    if (!isImg || !file.originFileObj) return;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    const nextUrl = URL.createObjectURL(file.originFileObj);
    setPreviewUrl(nextUrl);
    setPreviewOpen(true);
  };
  const [caseKeyword, setCaseKeyword] = useState('');
  const selectedCategory = Form.useWatch('category', form) ?? defaultCategory;

  const membersQuery = useQuery({
    queryKey: queryKeys.projects.members(projectId),
    queryFn: () => projectsApi.listMembers(projectId),
    enabled: open && Boolean(projectId),
  });

  const casesQuery = useQuery({
    queryKey: ['project', projectId, 'defect-link-cases', caseKeyword],
    queryFn: () => defectsApi.searchTestCases(projectId, caseKeyword),
    enabled: open && Boolean(projectId),
  });

  const resetAndClose = () => {
    form.resetFields();
    setFiles([]);
    setPreviewOpen(false);
    setPreviewUrl(null);
    setAllowPublicAttachments(false);
    setShareAfterCreate(false);
    setCaseKeyword('');
    onClose();
  };

  const createMutation = useMutation({
    mutationFn: async (v: DefectCreateFormValues) => {
      const created = await defectsApi.create(projectId, {
        title: v.title.trim(),
        module_name: v.module_name?.trim() ?? '',
        severity: v.severity,
        priority: v.priority,
        category: v.category,
        assignee_user_id: v.assignee_user_id ?? null,
        linked_case_id: v.linked_case_id ?? null,
        reproduction_steps: v.reproduction_steps?.trim() ?? '',
        actual_result: v.actual_result?.trim() ?? '',
        expected_result: v.expected_result?.trim() ?? '',
        root_cause: v.root_cause?.trim() ?? '',
        api_evidence: v.category === 'api' ? buildApiEvidence(v) : null,
      });
      const failedFiles: string[] = [];
      for (const item of files) {
        if (!item.originFileObj) continue;
        try {
          await defectsApi.uploadAttachment(projectId, created.id, item.originFileObj, !allowPublicAttachments);
        } catch {
          failedFiles.push(item.name);
        }
      }
      return { created, failedFiles };
    },
    onSuccess: ({ created, failedFiles }) => {
      if (failedFiles.length > 0) {
        message.warning(`缺陷 ${created.defect_key} 已创建，但以下附件上传失败：${failedFiles.join('、')}`);
      } else {
        message.success(`缺陷 ${created.defect_key} 已提交`);
      }
      const shouldShare = shareAfterCreate;
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
      resetAndClose();
      if (shouldShare) onCreatedAndShare?.(created);
    },
    onError: (e) => {
      setShareAfterCreate(false);
      message.error(getErrorMessage(e));
    },
  });

  const handleSubmit = (withShare: boolean) => {
    setShareAfterCreate(withShare);
    form.submit();
  };

  return (
    <Modal
      title="新建缺陷"
      open={open}
      width={940}
      onCancel={resetAndClose}
      destroyOnHidden
      footer={
        <Space>
          <Button onClick={resetAndClose}>取消</Button>
          {onCreatedAndShare && (
            <Button
              icon={<SendOutlined />}
              loading={createMutation.isPending && shareAfterCreate}
              disabled={createMutation.isPending && !shareAfterCreate}
              onClick={() => handleSubmit(true)}
            >
              提交并推送飞书
            </Button>
          )}
          <Button
            type="primary"
            loading={createMutation.isPending && !shareAfterCreate}
            disabled={createMutation.isPending && shareAfterCreate}
            onClick={() => handleSubmit(false)}
          >
            提交缺陷
          </Button>
        </Space>
      }
    >
      <Form
        form={form}
        layout="vertical"
        initialValues={{ category: defaultCategory, severity: 'medium', priority: 'P1' }}
        onFinish={(v) => createMutation.mutate(v)}
      >
        <Row gutter={20}>
          <Col xs={24} lg={16}>
            <Form.Item
              name="title"
              label="缺陷标题"
              rules={[
                { required: true, message: '请输入缺陷标题' },
                { min: 2, message: '缺陷标题至少 2 个字符' },
              ]}
            >
              <Input maxLength={255} showCount placeholder="用一句话概括问题现象，例如：订单列表切换分页后筛选条件被清空" />
            </Form.Item>
            <Form.Item
              name="reproduction_steps"
              label={
                <Space size={8}>
                  <span>复现步骤</span>
                  <Button
                    type="link"
                    size="small"
                    style={{ padding: 0, height: 'auto' }}
                    onClick={() => form.setFieldValue('reproduction_steps', ZENTAO_REPRO_TEMPLATE)}
                  >
                    填入模板
                  </Button>
                </Space>
              }
            >
              <Input.TextArea rows={5} placeholder={ZENTAO_REPRO_TEMPLATE} />
            </Form.Item>
            <Row gutter={12}>
              <Col xs={24} sm={12}>
                <Form.Item name="actual_result" label="实际结果">
                  <Input.TextArea rows={3} placeholder="描述实际出现的异常结果、报错信息或界面问题" />
                </Form.Item>
              </Col>
              <Col xs={24} sm={12}>
                <Form.Item name="expected_result" label="预期结果">
                  <Input.TextArea rows={3} placeholder="描述需求或业务规则下的正确预期表现" />
                </Form.Item>
              </Col>
            </Row>
            <Form.Item name="root_cause" label="原因记录（选填）">
              <Input.TextArea rows={2} placeholder="选填：记录已知或初步定位的缺陷原因、触发条件或排查备注" />
            </Form.Item>
            {selectedCategory === 'api' && <DefectApiEvidenceFields />}
            <Form.Item
              label={
                <Space size={10} wrap>
                  <span>附件与截图（可选）</span>
                  <Space size={4}>
                    <Switch size="small" checked={allowPublicAttachments} onChange={setAllowPublicAttachments} />
                    <Typography.Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
                      允许在公开分享页展示（请确认已脱敏）
                    </Typography.Text>
                  </Space>
                </Space>
              }
            >
              <Upload.Dragger
                multiple
                listType="picture"
                fileList={files}
                beforeUpload={() => false}
                onPreview={handlePreviewFile}
                onChange={({ fileList }) => setFiles(fileList.slice(0, 10))}
              >
                <p className="ant-upload-drag-icon" style={{ marginBottom: 6 }}>
                  <InboxOutlined />
                </p>
                <p className="ant-upload-text" style={{ fontSize: 13 }}>点击或拖拽上传截图、日志等附件</p>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  最多 10 个文件（单个 ≤10MB）；{allowPublicAttachments ? '提交后可随公开分享页预览图片与下载' : '默认仅内部可见（推送时也可勾选一键同步公开）'}
                </Typography.Text>
              </Upload.Dragger>
            </Form.Item>
          </Col>
          <Col xs={24} lg={8}>
            <DefectAttributeFields
              members={membersQuery.data ?? []}
              membersLoading={membersQuery.isFetching}
              cases={casesQuery.data ?? []}
              casesLoading={casesQuery.isFetching}
              onCaseSearch={setCaseKeyword}
            />
          </Col>
        </Row>
      </Form>
      {previewUrl && (
        <Image
          style={{ display: 'none' }}
          src={previewUrl}
          preview={{
            visible: previewOpen,
            onVisibleChange: (vis) => setPreviewOpen(vis),
          }}
        />
      )}
    </Modal>
  );
}
