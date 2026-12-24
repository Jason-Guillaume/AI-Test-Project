/**
 * 内部鉴权缺陷图片缩略图卡片：通过 Bearer Token 拉取 Blob 并管理 ObjectURL 生命周期，支持在线灯箱放大、下载与可见性切换。
 */
import { DownloadOutlined, EyeOutlined, ReloadOutlined } from '@ant-design/icons';
import { Button, Image, Space, Spin, Switch, Tag, Tooltip, Typography } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { formatFileSize } from '@/domains/defects/constants/defectOptions';
import type { Schemas } from '@/shared/api/types';

interface DefectAuthImageCardProps {
  projectId: number;
  defectId: number;
  attachment: Schemas['DefectAttachmentOut'];
  toggleLoading: boolean;
  onToggleVisibility: (attachmentId: number, isInternal: boolean) => void;
  onDownload: (attachmentId: number, fileName: string) => void;
}

export function DefectAuthImageCard({
  projectId,
  defectId,
  attachment,
  toggleLoading,
  onToggleVisibility,
  onDownload,
}: DefectAuthImageCardProps) {
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    let active = true;
    let createdUrl: string | null = null;
    setLoading(true);
    setFailed(false);

    defectsApi
      .downloadAttachment(projectId, defectId, attachment.id)
      .then((blob) => {
        if (!active) return;
        const mime =
          attachment.content_type && attachment.content_type.startsWith('image/')
            ? attachment.content_type
            : blob.type || 'image/png';
        const typedBlob = blob.type === mime ? blob : new Blob([blob], { type: mime });
        createdUrl = URL.createObjectURL(typedBlob);
        setObjectUrl(createdUrl);
        setLoading(false);
      })
      .catch(() => {
        if (!active) return;
        setObjectUrl(null);
        setFailed(true);
        setLoading(false);
      });

    return () => {
      active = false;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [projectId, defectId, attachment.id, attachment.content_type, reloadTick]);

  const handleRetry = useCallback(() => setReloadTick((n) => n + 1), []);

  return (
    <div
      style={{
        width: 172,
        border: '1px solid var(--ant-color-border-secondary, #e5e7eb)',
        borderRadius: 8,
        padding: 6,
        background: 'var(--ant-color-bg-container, #fff)',
      }}
    >
      <div
        style={{
          width: 158,
          height: 100,
          borderRadius: 4,
          overflow: 'hidden',
          background: '#f5f7fa',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        {loading ? (
          <Spin size="small" />
        ) : failed || !objectUrl ? (
          <Space direction="vertical" size={4} align="center">
            <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
              预览加载失败
            </Typography.Text>
            <Button size="small" type="link" icon={<ReloadOutlined />} onClick={handleRetry} style={{ padding: 0, height: 'auto' }}>
              重试
            </Button>
          </Space>
        ) : (
          <Image
            src={objectUrl}
            alt={attachment.file_name}
            width={158}
            height={100}
            style={{ objectFit: 'cover', display: 'block' }}
            preview={{
              visible: previewOpen,
              onVisibleChange: setPreviewOpen,
              mask: (
                <Space size={4}>
                  <EyeOutlined />
                  <span>预览</span>
                </Space>
              ),
            }}
          />
        )}
      </div>
      <Tooltip title={`${attachment.file_name} (${formatFileSize(attachment.size_bytes)})`}>
        <Typography.Text ellipsis style={{ display: 'block', width: 158, fontSize: 12, marginTop: 6 }}>
          {attachment.file_name}
        </Typography.Text>
      </Tooltip>
      <Space style={{ width: '100%', justifyContent: 'space-between', marginTop: 4 }} size={4}>
        <Space size={4}>
          <Tag color={attachment.is_internal ? 'default' : 'blue'} style={{ marginInlineEnd: 0, fontSize: 11 }}>
            {attachment.is_internal ? '仅内部' : '可分享'}
          </Tag>
          <Switch
            size="small"
            checked={!attachment.is_internal}
            loading={toggleLoading}
            onChange={(checked) => onToggleVisibility(attachment.id, !checked)}
          />
        </Space>
        <Space size={0}>
          {objectUrl && !failed && (
            <Tooltip title="放大预览">
              <Button size="small" type="text" icon={<EyeOutlined />} onClick={() => setPreviewOpen(true)} />
            </Tooltip>
          )}
          <Tooltip title="下载原图">
            <Button
              size="small"
              type="text"
              icon={<DownloadOutlined />}
              onClick={() => onDownload(attachment.id, attachment.file_name)}
            />
          </Tooltip>
        </Space>
      </Space>
    </div>
  );
}
