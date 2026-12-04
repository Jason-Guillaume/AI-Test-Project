/**
 * 跨领域共享文件拖拽/选择队列组件：基于 Ant Design Upload.Dragger，提供大小校验、状态提示、移除与重试。
 */
import { DeleteOutlined, InboxOutlined, ReloadOutlined } from '@ant-design/icons';
import { App, Button, List, Space, Tag, Typography, Upload } from 'antd';
import type { UploadProps } from 'antd';
import { formatBytes } from '@/shared/lib/fileDownload';

export type QueuedFileStatus = 'pending' | 'processing' | 'done' | 'error';

export interface QueuedFileItem {
  uid: string;
  file: File;
  status: QueuedFileStatus;
  detail?: string;
}

const STATUS_META: Record<QueuedFileStatus, { color: string; label: string }> = {
  pending: { color: 'default', label: '待处理' },
  processing: { color: 'processing', label: '处理中' },
  done: { color: 'success', label: '已完成' },
  error: { color: 'error', label: '失败' },
};

interface FileDropQueueProps {
  accept: string;
  multiple?: boolean;
  maxSizeBytes?: number;
  title?: string;
  hint?: string;
  items: QueuedFileItem[];
  disabled?: boolean;
  onAddFiles: (files: File[]) => void;
  onRemove?: (uid: string) => void;
  onRetry?: (uid: string) => void;
}

export function FileDropQueue({
  accept,
  multiple = false,
  maxSizeBytes = 10 * 1024 * 1024,
  title = '点击选择或将文件拖拽到此区域',
  hint,
  items,
  disabled = false,
  onAddFiles,
  onRemove,
  onRetry,
}: FileDropQueueProps) {
  const { message } = App.useApp();
  const allowedExts = accept
    .split(',')
    .map((ext) => ext.trim().toLowerCase())
    .filter((ext) => ext.startsWith('.'));

  const handleBeforeUpload: UploadProps['beforeUpload'] = (rawFile) => {
    const name = rawFile.name.toLowerCase();
    if (allowedExts.length > 0 && !allowedExts.some((ext) => name.endsWith(ext))) {
      message.error(`不支持的文件类型：${rawFile.name}（仅支持 ${allowedExts.join(' / ')}）`);
      return Upload.LIST_IGNORE;
    }
    if (rawFile.size > maxSizeBytes) {
      message.error(`文件 ${rawFile.name} 超出大小上限（最大 ${formatBytes(maxSizeBytes)}）`);
      return Upload.LIST_IGNORE;
    }
    onAddFiles([rawFile]);
    return false;
  };

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Upload.Dragger
        accept={accept}
        multiple={multiple}
        disabled={disabled}
        showUploadList={false}
        beforeUpload={handleBeforeUpload}
      >
        <p className="ant-upload-drag-icon">
          <InboxOutlined />
        </p>
        <p className="ant-upload-text">{title}</p>
        <p className="ant-upload-hint">
          {hint ?? `支持格式：${accept}，单文件上限 ${formatBytes(maxSizeBytes)}`}
        </p>
      </Upload.Dragger>

      {items.length > 0 && (
        <List
          size="small"
          bordered
          dataSource={items}
          renderItem={(item) => {
            const meta = STATUS_META[item.status];
            return (
              <List.Item
                actions={[
                  item.status === 'error' && onRetry ? (
                    <Button
                      key="retry"
                      type="link"
                      size="small"
                      icon={<ReloadOutlined />}
                      onClick={() => onRetry(item.uid)}
                      disabled={disabled}
                    >
                      重试
                    </Button>
                  ) : null,
                  onRemove ? (
                    <Button
                      key="remove"
                      type="link"
                      size="small"
                      danger
                      icon={<DeleteOutlined />}
                      onClick={() => onRemove(item.uid)}
                      disabled={disabled && item.status === 'processing'}
                    >
                      移除
                    </Button>
                  ) : null,
                ].filter(Boolean)}
              >
                <Space size={8} wrap>
                  <Typography.Text strong>{item.file.name}</Typography.Text>
                  <Typography.Text type="secondary">{formatBytes(item.file.size)}</Typography.Text>
                  <Tag color={meta.color}>{meta.label}</Tag>
                  {item.detail && (
                    <Typography.Text type={item.status === 'error' ? 'danger' : 'secondary'}>
                      {item.detail}
                    </Typography.Text>
                  )}
                </Space>
              </List.Item>
            );
          }}
        />
      )}
    </Space>
  );
}
