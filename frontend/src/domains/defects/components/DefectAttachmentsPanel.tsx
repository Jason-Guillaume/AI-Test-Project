/**
 * 缺陷附件与截图面板：图片支持鉴权在线缩略图与灯箱大图预览，非图片支持列表下载；均支持切换「仅内部 / 可分享」。
 */
import { DownloadOutlined, PaperClipOutlined, UploadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Empty, Image, List, Space, Spin, Switch, Tag, Typography, Upload } from 'antd';
import { useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { DefectAuthImageCard } from '@/domains/defects/components/DefectAuthImageCard';
import { formatFileSize, isPreviewableImage } from '@/domains/defects/constants/defectOptions';
import { getErrorMessage } from '@/shared/api/httpClient';
import { downloadBlob } from '@/shared/lib/fileDownload';

export function DefectAttachmentsPanel({ projectId, defectId }: { projectId: number; defectId: number }) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [allowPublicUpload, setAllowPublicUpload] = useState(false);

  const queryKey = ['project', projectId, 'defect-attachments', defectId];
  const attachmentsQuery = useQuery({
    queryKey,
    queryFn: () => defectsApi.listAttachments(projectId, defectId),
    enabled: Boolean(projectId && defectId),
  });

  const uploadMutation = useMutation({
    mutationFn: (file: File) => defectsApi.uploadAttachment(projectId, defectId, file, !allowPublicUpload),
    onSuccess: () => {
      message.success(allowPublicUpload ? '附件已上传（已允许公开分享）' : '附件已上传（仅内部可见）');
      void queryClient.invalidateQueries({ queryKey });
    },
    onError: (e) => message.error(getErrorMessage(e, '附件上传失败')),
  });

  const toggleMutation = useMutation({
    mutationFn: ({ attachmentId, isInternal }: { attachmentId: number; isInternal: boolean }) =>
      defectsApi.updateAttachmentVisibility(projectId, defectId, attachmentId, isInternal),
    onSuccess: (updated) => {
      message.success(updated.is_internal ? '已设为仅内部可见' : '已设为可随公开分享展示');
      void queryClient.invalidateQueries({ queryKey });
    },
    onError: (e) => message.error(getErrorMessage(e, '切换可见性失败')),
  });

  const handleDownload = async (attachmentId: number, fileName: string) => {
    try {
      const blob = await defectsApi.downloadAttachment(projectId, defectId, attachmentId);
      downloadBlob(blob, fileName);
    } catch (e) {
      message.error(getErrorMessage(e, '下载失败'));
    }
  };

  const attachments = attachmentsQuery.data ?? [];
  const imageAttachments = attachments.filter((att) =>
    isPreviewableImage(att.file_name, att.content_type, att.is_screenshot),
  );
  const fileAttachments = attachments.filter(
    (att) => !isPreviewableImage(att.file_name, att.content_type, att.is_screenshot),
  );

  return (
    <div>
      <Space style={{ justifyContent: 'space-between', width: '100%', marginBottom: 8 }} wrap>
        <Typography.Text strong>
          附件与截图 ({attachments.length})
        </Typography.Text>
        <Space size={10} wrap>
          <Space size={4}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              上传时允许公开分享
            </Typography.Text>
            <Switch size="small" checked={allowPublicUpload} onChange={setAllowPublicUpload} />
          </Space>
          <Upload
            showUploadList={false}
            beforeUpload={(file) => {
              uploadMutation.mutate(file);
              return false;
            }}
          >
            <Button size="small" icon={<UploadOutlined />} loading={uploadMutation.isPending}>
              上传附件
            </Button>
          </Upload>
        </Space>
      </Space>

      {attachmentsQuery.isPending ? (
        <div style={{ padding: 24, textAlign: 'center', border: '1px solid #f0f0f0', borderRadius: 6 }}>
          <Spin size="small" />
        </div>
      ) : attachments.length === 0 ? (
        <div style={{ padding: 16, border: '1px solid #f0f0f0', borderRadius: 6 }}>
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无附件或截图" />
        </div>
      ) : (
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          {imageAttachments.length > 0 && (
            <Image.PreviewGroup>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
                {imageAttachments.map((att) => (
                  <DefectAuthImageCard
                    key={att.id}
                    projectId={projectId}
                    defectId={defectId}
                    attachment={att}
                    toggleLoading={toggleMutation.isPending}
                    onToggleVisibility={(attachmentId, isInternal) =>
                      toggleMutation.mutate({ attachmentId, isInternal })
                    }
                    onDownload={(attachmentId, fileName) => void handleDownload(attachmentId, fileName)}
                  />
                ))}
              </div>
            </Image.PreviewGroup>
          )}
          {fileAttachments.length > 0 && (
            <List
              size="small"
              bordered
              dataSource={fileAttachments}
              renderItem={(att) => (
                <List.Item
                  actions={[
                    <Space key="vis" size={4}>
                      <Tag color={att.is_internal ? 'default' : 'blue'} style={{ marginInlineEnd: 0 }}>
                        {att.is_internal ? '仅内部' : '可分享'}
                      </Tag>
                      <Switch
                        size="small"
                        checked={!att.is_internal}
                        loading={toggleMutation.isPending}
                        onChange={(checked) => toggleMutation.mutate({ attachmentId: att.id, isInternal: !checked })}
                      />
                    </Space>,
                    <Button
                      key="dl"
                      size="small"
                      type="link"
                      icon={<DownloadOutlined />}
                      onClick={() => void handleDownload(att.id, att.file_name)}
                    >
                      下载
                    </Button>,
                  ]}
                >
                  <Space size={8}>
                    <PaperClipOutlined />
                    <Typography.Text ellipsis style={{ maxWidth: 240 }}>
                      {att.file_name}
                    </Typography.Text>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {formatFileSize(att.size_bytes)}
                    </Typography.Text>
                  </Space>
                </List.Item>
              )}
            />
          )}
        </Space>
      )}
    </div>
  );
}
