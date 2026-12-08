/**
 * Skill 浏览器包导入弹窗：支持 Upload.Dragger (.md/.json/.zip)、安全校验预览、脚本拦截提示与版本冲突策略确认。
 */
import { CloudUploadOutlined, InboxOutlined, SafetyCertificateOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Modal, Radio, Space, Table, Tag, Typography, Upload } from 'antd';
import { useEffect, useState } from 'react';
import { adminAiApi, type SkillImportPreviewItem, type SkillImportPreviewResponse } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';

const ACTION_LABELS: Record<SkillImportPreviewItem['action'], { text: string; color: string }> = {
  create: { text: '新建', color: 'green' },
  overwrite: { text: '覆盖更新', color: 'orange' },
  skip: { text: '跳过冲突', color: 'default' },
};

export function SkillImportModal({
  open,
  projectId,
  onClose,
  onImported,
}: {
  open: boolean;
  projectId: number;
  onClose: () => void;
  onImported: () => void;
}) {
  const { message } = App.useApp();
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [conflictStrategy, setConflictStrategy] = useState<'skip' | 'overwrite'>('skip');
  const [preview, setPreview] = useState<SkillImportPreviewResponse | null>(null);

  useEffect(() => {
    if (!open) {
      setSelectedFile(null);
      setConflictStrategy('skip');
      setPreview(null);
    }
  }, [open]);

  const buildFormData = () => {
    const fd = new FormData();
    if (selectedFile) fd.append('file', selectedFile);
    fd.append('conflict_strategy', conflictStrategy);
    return fd;
  };

  const previewMutation = useMutation({
    mutationFn: () => adminAiApi.previewSkillsImport(projectId, buildFormData(), conflictStrategy),
    onSuccess: (res) => {
      setPreview(res);
      if (res.valid) message.success(`校验通过，共识别 ${res.summary.total} 个 Skill`);
      else message.warning('导入包存在安全或格式问题，请查看下方详情');
    },
    onError: (err) => message.error(getErrorMessage(err, 'Skill 导入校验预览失败')),
  });

  const confirmMutation = useMutation({
    mutationFn: () => adminAiApi.importSkillsBundle(projectId, buildFormData(), conflictStrategy),
    onSuccess: () => {
      message.success('Skill 导入完成');
      onImported();
      onClose();
    },
    onError: (err) => message.error(getErrorMessage(err, '导入 Skill 失败')),
  });

  return (
    <Modal
      title={
        <Space>
          <CloudUploadOutlined />
          <span>导入 Skill 包（支持 SKILL.md / .json / .zip）</span>
        </Space>
      }
      open={open}
      width={760}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button
            disabled={!selectedFile}
            loading={previewMutation.isPending}
            onClick={() => previewMutation.mutate()}
          >
            校验并预览
          </Button>
          <Button
            type="primary"
            disabled={!selectedFile || !preview?.valid}
            loading={confirmMutation.isPending}
            onClick={() => confirmMutation.mutate()}
          >
            确认导入
          </Button>
        </Space>
      }
      destroyOnHidden
    >
      <Space direction="vertical" className="atp-full-width" size={12}>
        <Alert
          type="info"
          showIcon
          icon={<SafetyCertificateOutlined />}
          message="所有导入包将经过路径穿越、符号链接与可执行脚本扫描；普通脚本文件仅作为只读元数据导入（executable=false）。"
        />

        <Upload.Dragger
          maxCount={1}
          accept=".md,.json,.zip"
          beforeUpload={(file) => {
            setSelectedFile(file);
            setPreview(null);
            return false;
          }}
          onRemove={() => {
            setSelectedFile(null);
            setPreview(null);
          }}
          fileList={selectedFile ? [{ uid: selectedFile.name, name: selectedFile.name, status: 'done' }] : []}
        >
          <p className="ant-upload-drag-icon"><InboxOutlined /></p>
          <p className="ant-upload-text">点击或拖拽 SKILL.md / .json / .zip 文件到此处</p>
          <p className="ant-upload-hint">单包大小上限 5MB；上传后请先点击「校验并预览」确认冲突与资源清单</p>
        </Upload.Dragger>

        <Space wrap>
          <Typography.Text strong>版本冲突策略：</Typography.Text>
          <Radio.Group
            value={conflictStrategy}
            onChange={(e) => {
              setConflictStrategy(e.target.value as 'skip' | 'overwrite');
              setPreview(null);
            }}
          >
            <Radio value="skip">跳过同名 Slug (skip)</Radio>
            <Radio value="overwrite">覆盖已有配置 (overwrite)</Radio>
          </Radio.Group>
        </Space>

        {preview ? (
          <Space direction="vertical" className="atp-full-width" size={10}>
            <Space wrap>
              <Tag color={preview.valid ? 'green' : 'red'}>{preview.valid ? '校验通过' : '校验未通过'}</Tag>
              <Tag>总计 {preview.summary.total}</Tag>
              <Tag color="green">新建 {preview.summary.create_count}</Tag>
              <Tag color="orange">覆盖 {preview.summary.overwrite_count}</Tag>
              <Tag>跳过 {preview.summary.skip_count}</Tag>
              <Tag color="blue">冲突 {preview.summary.conflict_count}</Tag>
            </Space>

            {preview.errors.length > 0 ? (
              <Alert type="error" showIcon message="阻断错误（禁止导入）" description={preview.errors.join('；')} />
            ) : null}
            {preview.unauthorized_scripts.length > 0 ? (
              <Alert
                type="error"
                showIcon
                message="检测到未授权可执行文件或越权标记"
                description={preview.unauthorized_scripts.join('、')}
              />
            ) : null}
            {preview.warnings.length > 0 || preview.detected_scripts.length > 0 ? (
              <Alert
                type="warning"
                showIcon
                message="只读脚本安全提示"
                description={
                  <div>
                    {preview.warnings.map((w, idx) => <div key={`w-${idx}`}>{w}</div>)}
                    {preview.detected_scripts.length > 0 ? (
                      <div>已识别脚本：{preview.detected_scripts.join('、')}</div>
                    ) : null}
                  </div>
                }
              />
            ) : null}

            <Table<SkillImportPreviewItem>
              size="small"
              rowKey="slug"
              pagination={false}
              dataSource={preview.items}
              columns={[
                { title: 'Slug', dataIndex: 'slug', render: (v: string) => <Tag>{v}</Tag> },
                { title: '名称', dataIndex: 'name' },
                { title: '导入版本', dataIndex: 'version', width: 100, render: (v: string) => `v${v}` },
                {
                  title: '现有版本',
                  dataIndex: 'existing_version',
                  width: 100,
                  render: (v?: string | null) => (v ? `v${v}` : '-'),
                },
                {
                  title: '执行动作',
                  dataIndex: 'action',
                  width: 110,
                  render: (v: SkillImportPreviewItem['action']) => (
                    <Tag color={ACTION_LABELS[v].color}>{ACTION_LABELS[v].text}</Tag>
                  ),
                },
              ]}
            />
          </Space>
        ) : null}
      </Space>
    </Modal>
  );
}
