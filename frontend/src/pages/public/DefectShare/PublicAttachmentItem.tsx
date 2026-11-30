// 公开缺陷页单个附件展示与按需预览组件。
// 挂载阶段只展示名称、类型、大小和可用操作，绝不主动发起附件请求；
// 仅在用户点击“预览”或“下载”时按需读取，并在切换缺陷或卸载时取消在途请求与释放对象 URL。
// 不使用任何持久化存储或控制台日志，避免暴露分享凭证。
import { DownloadOutlined, EyeInvisibleOutlined, EyeOutlined } from '@ant-design/icons';
import { Button, Spin, Tag, Typography } from 'antd';
import { isAxiosError } from 'axios';
import { useEffect, useRef, useState } from 'react';
import { publicDefectApi, type PublicDefect } from '@/features/defects/api/publicShare';
import { attachmentTypeLabel, formatFileSize, isPreviewableContentType } from './batchState';

type PublicAttachmentMeta = NonNullable<PublicDefect['content']['attachments']>[number];

interface PublicAttachmentItemProps {
  shareId: string;
  batchId?: string;
  token: string;
  attachment: PublicAttachmentMeta;
}

interface LoadedPreview {
  url: string;
  type: string;
  text?: string;
}

/** 判断是否为手动中止导致的请求取消，避免误报为附件读取失败。 */
function isCanceledError(reason: unknown): boolean {
  return isAxiosError(reason) && reason.code === 'ERR_CANCELED';
}

/**
 * 公开缺陷单条附件项。
 *
 * 会发请求：仅在用户点击“预览”或“下载”时调用 publicDefectApi.attachment。
 * 副作用：创建并在卸载/切换缺陷时回收 URL.createObjectURL 生成的对象 URL。
 * 错误处理：读取失败只在本附件内展示局部提示，不阻断正文阅读和条目切换。
 */
export function PublicAttachmentItem({ shareId, batchId, token, attachment }: PublicAttachmentItemProps) {
  const [preview, setPreview] = useState<LoadedPreview | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const objectUrlRef = useRef<string | null>(null);
  const previewControllerRef = useRef<AbortController | null>(null);
  const downloadControllerRef = useRef<AbortController | null>(null);

  const canInlinePreview = isPreviewableContentType(attachment.content_type);
  const typeLabel = attachmentTypeLabel(attachment.content_type, attachment.filename);

  useEffect(() => {
    // 卸载或切换缺陷时取消全部在途附件请求，并立即释放对象 URL 防止内存泄漏。
    return () => {
      previewControllerRef.current?.abort();
      downloadControllerRef.current?.abort();
      if (objectUrlRef.current) {
        URL.revokeObjectURL(objectUrlRef.current);
        objectUrlRef.current = null;
      }
    };
  }, [shareId, batchId, attachment.id]);

  /** 触发浏览器保存文件；若传入临时 URL 则在派发点击后延迟回收。 */
  function triggerBrowserDownload(url: string, revokeAfter: boolean) {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = attachment.filename;
    anchor.rel = 'noopener noreferrer';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    if (revokeAfter) {
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  }

  /** 按需加载并展开/收起内联预览。已加载过则直接切换显示状态，不重复下载。 */
  async function handleTogglePreview() {
    if (!attachment.available || !canInlinePreview) return;
    if (preview) {
      setPreviewOpen((open) => !open);
      return;
    }
    if (loadingPreview) return;

    previewControllerRef.current?.abort();
    const controller = new AbortController();
    previewControllerRef.current = controller;
    setError(null);
    setLoadingPreview(true);
    setPreviewOpen(true);

    try {
      const blob = await publicDefectApi.attachment(
        shareId,
        token,
        attachment.id,
        false,
        batchId,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const type = (blob.type || attachment.content_type || '').split(';')[0].trim().toLowerCase();
      const text = type === 'text/plain' ? await blob.text() : undefined;
      // 再次检查取消态，避免读取文本期间切换条目后遗留未回收的对象 URL。
      if (controller.signal.aborted) {
        URL.revokeObjectURL(url);
        return;
      }
      if (objectUrlRef.current) {
        URL.revokeObjectURL(objectUrlRef.current);
      }
      objectUrlRef.current = url;
      setPreview({ url, type, text });
    } catch (reason) {
      if (isCanceledError(reason)) return;
      setPreviewOpen(false);
      setError('附件已删除或暂时无法读取');
    } finally {
      if (!controller.signal.aborted) {
        setLoadingPreview(false);
      }
    }
  }

  /** 按需下载附件；若已预览则复用内存中的 Blob，否则请求下载接口。 */
  async function handleDownload() {
    if (!attachment.available || downloading) return;
    if (preview?.url) {
      triggerBrowserDownload(preview.url, false);
      return;
    }

    downloadControllerRef.current?.abort();
    const controller = new AbortController();
    downloadControllerRef.current = controller;
    setError(null);
    setDownloading(true);

    try {
      const blob = await publicDefectApi.attachment(
        shareId,
        token,
        attachment.id,
        true,
        batchId,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      const tempUrl = URL.createObjectURL(blob);
      triggerBrowserDownload(tempUrl, true);
    } catch (reason) {
      if (isCanceledError(reason)) return;
      setError('附件已删除或暂时无法读取');
    } finally {
      if (!controller.signal.aborted) {
        setDownloading(false);
      }
    }
  }

  return (
    <div className="public-defect-attachment">
      <div className="public-defect-attachment-head">
        <div className="public-defect-attachment-info">
          <Typography.Text strong className="public-defect-attachment-name">
            {attachment.filename}
          </Typography.Text>
          <div className="public-defect-attachment-sub">
            <Tag bordered={false}>{typeLabel}</Tag>
            <Typography.Text type="secondary">{formatFileSize(attachment.size)}</Typography.Text>
            {!attachment.available && <Typography.Text type="secondary">附件已删除</Typography.Text>}
          </div>
        </div>
        {attachment.available && (
          <div className="public-defect-attachment-ops">
            {canInlinePreview && (
              <Button
                size="small"
                icon={previewOpen && preview ? <EyeInvisibleOutlined /> : <EyeOutlined />}
                loading={loadingPreview}
                onClick={handleTogglePreview}
              >
                {previewOpen && preview ? '收起预览' : '预览'}
              </Button>
            )}
            <Button
              size="small"
              icon={<DownloadOutlined />}
              loading={downloading}
              onClick={handleDownload}
            >
              下载
            </Button>
          </div>
        )}
      </div>

      {error && (
        <Typography.Text type="secondary" role="alert">
          {error}
        </Typography.Text>
      )}

      {previewOpen && loadingPreview && (
        <div className="public-defect-attachment-loading">
          <Spin size="small" />
          <Typography.Text type="secondary">正在读取附件...</Typography.Text>
        </div>
      )}

      {previewOpen && preview && (
        <div className="public-defect-attachment-preview">
          {preview.type.startsWith('image/') && (
            <img className="public-defect-image" src={preview.url} alt={attachment.filename} />
          )}
          {preview.type === 'application/pdf' && (
            <iframe
              className="public-defect-pdf"
              src={preview.url}
              title={attachment.filename}
              sandbox=""
            />
          )}
          {preview.type === 'text/plain' && (
            <pre className="public-defect-log">{preview.text}</pre>
          )}
        </div>
      )}
    </div>
  );
}
