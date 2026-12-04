/**
 * 知识库分块实时预览抽屉与安全代际重建确认弹窗。
 */
import { Alert, Button, Descriptions, Drawer, Input, List, Modal, Space, Tag, Typography } from 'antd';
import type { ChunkPreviewResponse, RebuildPreviewOut } from '@/domains/knowledge/api/knowledgeApi';

interface Props {
  previewOpen: boolean;
  onClosePreview: () => void;
  previewText: string;
  onChangePreviewText: (v: string) => void;
  onRunPreview: () => void;
  previewLoading: boolean;
  previewResult?: ChunkPreviewResponse;
  rebuildPreview?: RebuildPreviewOut;
  onCloseRebuild: () => void;
  onConfirmRebuild: () => void;
  rebuildLoading: boolean;
}

export function KnowledgeRebuildPreviewModals({
  previewOpen,
  onClosePreview,
  previewText,
  onChangePreviewText,
  onRunPreview,
  previewLoading,
  previewResult,
  rebuildPreview,
  onCloseRebuild,
  onConfirmRebuild,
  rebuildLoading,
}: Props) {
  return (
    <>
      <Drawer title="分块策略实时预览" width="min(720px, 100vw)" open={previewOpen} onClose={onClosePreview}>
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Input.TextArea rows={6} value={previewText} onChange={(e) => onChangePreviewText(e.target.value)} />
          <Button type="primary" loading={previewLoading} onClick={onRunPreview}>
            计算预览切片
          </Button>
          {previewResult && (
            <>
              <Space wrap>
                <Tag color="blue">预计切片：{previewResult.estimated_chunks}</Tag>
                <Tag color="purple">最大 Token：{previewResult.max_token_count} / {previewResult.max_embedding_tokens}</Tag>
                <Tag>分块器：{previewResult.chunker_used}</Tag>
              </Space>
              <List
                size="small"
                bordered
                dataSource={previewResult.items}
                renderItem={(it) => (
                  <List.Item>
                    <Space direction="vertical" style={{ width: '100%' }} size={4}>
                      <Space wrap>
                        <Tag color="blue">#{it.chunk_index}</Tag>
                        <Tag>{it.chunk_type}</Tag>
                        <Tag>{it.token_count} tok</Tag>
                        <Typography.Text type="secondary">{it.section_path}</Typography.Text>
                      </Space>
                      <Typography.Paragraph style={{ margin: 0, whiteSpace: 'pre-wrap' }}>{it.content}</Typography.Paragraph>
                    </Space>
                  </List.Item>
                )}
              />
            </>
          )}
        </Space>
      </Drawer>

      <Modal
        title="确认执行安全代际重建"
        open={Boolean(rebuildPreview)}
        onCancel={onCloseRebuild}
        onOk={onConfirmRebuild}
        confirmLoading={rebuildLoading}
        okText="确认提交重建任务"
      >
        {rebuildPreview && (
          <Space direction="vertical" style={{ width: '100%' }} size={10}>
            <Alert type="info" showIcon message={rebuildPreview.warning} />
            <Descriptions size="small" bordered column={1}>
              <Descriptions.Item label="代际切换">
                v{rebuildPreview.current_generation} → v{rebuildPreview.next_generation}
              </Descriptions.Item>
              <Descriptions.Item label="目标 Embedding 模型">
                {rebuildPreview.target_model_name} ({rebuildPreview.target_model_id || '-'})
              </Descriptions.Item>
              <Descriptions.Item label="影响文档数">
                {rebuildPreview.affected_documents} 篇（含仅关键词待回填 {rebuildPreview.keyword_only_documents} 篇）
              </Descriptions.Item>
            </Descriptions>
          </Space>
        )}
      </Modal>
    </>
  );
}
