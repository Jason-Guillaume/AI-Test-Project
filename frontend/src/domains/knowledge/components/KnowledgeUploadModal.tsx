/**
 * 知识库多文件拖拽上传队列弹窗：支持批量拖入/移除/失败重试与逐文件部分成功汇报。
 */
import { useQueryClient } from '@tanstack/react-query';
import { App, Button, Modal, Space } from 'antd';
import { useState } from 'react';
import { knowledgeApi } from '@/domains/knowledge/api/knowledgeApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { FileDropQueue, type QueuedFileItem } from '@/shared/components/FileDropQueue';

interface KnowledgeUploadModalProps {
  projectId: number;
  baseId?: number;
  open: boolean;
  onClose: () => void;
}

export function KnowledgeUploadModal({ projectId, baseId, open, onClose }: KnowledgeUploadModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [items, setItems] = useState<QueuedFileItem[]>([]);
  const [uploading, setUploading] = useState(false);

  const handleClose = () => {
    setItems([]);
    setUploading(false);
    onClose();
  };

  const handleAddFiles = (files: File[]) => {
    setItems((prev) => [
      ...prev,
      ...files.map((file) => ({
        uid: `${file.name}-${file.size}-${Date.now()}-${Math.random()}`,
        file,
        status: 'pending' as const,
      })),
    ]);
  };

  const uploadSingle = async (item: QueuedFileItem) => {
    setItems((prev) => prev.map((it) => (it.uid === item.uid ? { ...it, status: 'processing', detail: '正在上传并入队...' } : it)));
    try {
      await knowledgeApi.uploadDocument(projectId, item.file, baseId);
      setItems((prev) => prev.map((it) => (it.uid === item.uid ? { ...it, status: 'done', detail: '已提交持久化索引队列' } : it)));
      return true;
    } catch (err) {
      setItems((prev) =>
        prev.map((it) => (it.uid === item.uid ? { ...it, status: 'error', detail: getErrorMessage(err, '上传失败') } : it)),
      );
      return false;
    }
  };

  const handleStartUpload = async () => {
    const targets = items.filter((it) => it.status === 'pending' || it.status === 'error');
    if (targets.length === 0 || uploading) return;
    setUploading(true);
    let okCount = 0;
    let errCount = 0;
    try {
      for (const item of targets) {
        const ok = await uploadSingle(item);
        if (ok) okCount += 1;
        else errCount += 1;
      }
      if (okCount > 0) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId) });
        void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-health'] });
      }
      if (errCount > 0) {
        message.warning(`批量上传完成：成功 ${okCount} 个，失败 ${errCount} 个（可单独重试失败项）`);
      } else {
        message.success(`全部 ${okCount} 个文档已上传并提交持久化索引队列`);
      }
    } finally {
      setUploading(false);
    }
  };

  const handleRetryOne = async (uid: string) => {
    const target = items.find((it) => it.uid === uid);
    if (!target || uploading) return;
    setUploading(true);
    try {
      const ok = await uploadSingle(target);
      if (ok) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId) });
        void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-health'] });
      }
    } finally {
      setUploading(false);
    }
  };

  const pendingOrError = items.filter((it) => it.status === 'pending' || it.status === 'error').length;

  return (
    <Modal
      title="批量上传知识库文档"
      open={open}
      width={680}
      onCancel={handleClose}
      destroyOnHidden
      footer={
        <Space>
          <Button onClick={handleClose}>关闭</Button>
          <Button
            type="primary"
            loading={uploading}
            disabled={pendingOrError === 0}
            onClick={() => void handleStartUpload()}
          >
            开始上传（{pendingOrError}）
          </Button>
        </Space>
      }
    >
      <FileDropQueue
        accept=".md,.txt,.json,.yaml,.yml,.pdf,.docx,.xlsx,.csv"
        multiple
        maxSizeBytes={20 * 1024 * 1024}
        title="点击选择或拖拽多个知识文档到此处"
        hint="支持 Markdown、TXT、JSON、YAML、PDF、Word、Excel、CSV；上传后自动进入持久化分块与向量索引队列"
        items={items}
        disabled={uploading}
        onAddFiles={handleAddFiles}
        onRemove={(uid) => setItems((prev) => prev.filter((it) => it.uid !== uid))}
        onRetry={(uid) => void handleRetryOne(uid)}
      />
    </Modal>
  );
}
