/**
 * 公开分享缺陷详情与修复反馈抽屉：支持上一条/下一条快速流转、原因记录、截图灯箱预览、附件下载与内联反馈提交。
 */
import {
  CopyOutlined,
  DownloadOutlined,
  EyeOutlined,
  LeftOutlined,
  PaperClipOutlined,
  RightOutlined,
} from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Drawer,
  Form,
  Image,
  Input,
  List,
  Row,
  Select,
  Space,
  Tag,
  Typography,
} from 'antd';
import { useEffect } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import {
  DEFECT_CATEGORY_COLOR,
  DEFECT_CATEGORY_LABEL,
  formatFileSize,
  isPreviewableImage,
} from '@/domains/defects/constants/defectOptions';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { copyTextWithFallback } from '@/shared/lib/fileDownload';
import { formatDateTime } from '@/shared/lib/formatters';

export type PublicDefectItem = Schemas['PublicSharedDefectItem'];

const WRITEBACK_TAG_MAP: Record<string, { color: string; label: string }> = {
  none: { color: 'default', label: '待反馈' },
  pending_review: { color: 'warning', label: '待测试审核' },
  applied: { color: 'success', label: '已回写' },
  rejected: { color: 'error', label: '已驳回' },
};

interface PublicDefectDetailDrawerProps {
  token: string;
  item: PublicDefectItem | null;
  requireReview: boolean;
  focusAttachmentsToken?: number;
  positionLabel?: string;
  hasPrev?: boolean;
  hasNext?: boolean;
  onPrev?: () => void;
  onNext?: () => void;
  onClose: () => void;
  onFeedbackSubmitted: () => void;
}

export function PublicDefectDetailDrawer({
  token,
  item,
  requireReview,
  focusAttachmentsToken = 0,
  positionLabel,
  hasPrev = false,
  hasNext = false,
  onPrev,
  onNext,
  onClose,
  onFeedbackSubmitted,
}: PublicDefectDetailDrawerProps) {
  const { message } = App.useApp();
  const [form] = Form.useForm();

  useEffect(() => {
    if (!item || !focusAttachmentsToken) return;
    const timer = window.setTimeout(() => {
      document.getElementById('public-defect-attachments')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 180);
    return () => window.clearTimeout(timer);
  }, [item, focusAttachmentsToken]);

  useEffect(() => {
    if (!item) return;
    form.setFieldsValue({
      operator_name: item.submitted_by_name || '',
      proposed_status: (item.proposed_status as '已修复' | '待复测' | '已解决') || '已修复',
      fix_note: item.proposed_fix_note || '',
    });
  }, [item, form]);

  const feedbackMutation = useMutation({
    mutationFn: (v: { proposed_status?: '已解决' | '待复测' | '已修复'; fix_note?: string; operator_name?: string }) =>
      defectsApi.submitPublicFeedback(token, item!.defect_id, {
        proposed_status: v.proposed_status ?? '已修复',
        operator_name: (v.operator_name ?? '').trim(),
        fix_note: (v.fix_note ?? '').trim(),
        source: 'feishu_share_page',
      }),
    onSuccess: () => {
      message.success(requireReview ? '修复反馈已提交，等待测试人员审核后回写' : '修复反馈已提交并回写');
      onFeedbackSubmitted();
      if (hasNext && onNext) onNext();
      else onClose();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const wb = WRITEBACK_TAG_MAP[item?.writeback_status ?? 'none'] ?? WRITEBACK_TAG_MAP.none;
  const attachments = item?.attachments ?? [];
  const screenshots = attachments.filter((att) =>
    isPreviewableImage(att.file_name, att.content_type, att.is_screenshot),
  );
  const files = attachments.filter(
    (att) => !isPreviewableImage(att.file_name, att.content_type, att.is_screenshot),
  );

  return (
    <Drawer
      width={800}
      open={Boolean(item)}
      onClose={onClose}
      destroyOnHidden
      title={
        item ? (
          <Space size={8} wrap>
            <Tag style={{ marginInlineEnd: 0, fontVariantNumeric: 'tabular-nums' }}>{item.defect_key}</Tag>
            <Button
              size="small"
              type="text"
              icon={<CopyOutlined />}
              onClick={async () => {
                const ok = await copyTextWithFallback(item.defect_key);
                message[ok ? 'success' : 'warning'](ok ? `已复制编号 ${item.defect_key}` : '复制失败');
              }}
            />
            <span style={{ fontWeight: 600 }}>{item.title}</span>
          </Space>
        ) : (
          '缺陷详情'
        )
      }
      extra={
        item && (
          <Space size={4}>
            {positionLabel && (
              <Typography.Text type="secondary" style={{ fontSize: 12, marginRight: 4 }}>
                {positionLabel}
              </Typography.Text>
            )}
            <Button size="small" icon={<LeftOutlined />} disabled={!hasPrev} onClick={onPrev}>
              上一条
            </Button>
            <Button size="small" disabled={!hasNext} onClick={onNext}>
              下一条 <RightOutlined />
            </Button>
          </Space>
        )
      }
    >
      {item && (
        <Space direction="vertical" size={14} style={{ width: '100%' }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, padding: '8px 12px', background: '#f8fafc', borderRadius: 8, border: '1px solid #eef2f6' }}>
            <StatusTag value={item.severity} />
            <StatusTag value={item.priority} />
            <StatusTag value={item.status} />
            {item.category && (
              <Tag color={DEFECT_CATEGORY_COLOR[item.category] ?? 'default'}>
                {DEFECT_CATEGORY_LABEL[item.category] ?? item.category}
              </Tag>
            )}
            {item.module_name && <Tag>模块：{item.module_name}</Tag>}
            <Tag color={wb.color}>反馈：{wb.label}</Tag>
          </div>

          <Card size="small" title="复现步骤">
            <Typography.Paragraph style={{ margin: 0, whiteSpace: 'pre-wrap', lineHeight: 1.7 }}>
              {item.reproduction_steps || '暂无复现步骤'}
            </Typography.Paragraph>
          </Card>

          <Row gutter={12}>
            <Col xs={24} md={12}>
              <Card size="small" title="实际结果" style={{ borderLeft: '3px solid #ff4d4f', height: '100%' }}>
                <Typography.Paragraph style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
                  {item.actual_result || '未填写'}
                </Typography.Paragraph>
              </Card>
            </Col>
            <Col xs={24} md={12}>
              <Card size="small" title="预期结果" style={{ borderLeft: '3px solid #52c41a', height: '100%' }}>
                <Typography.Paragraph style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
                  {item.expected_result || '未填写'}
                </Typography.Paragraph>
              </Card>
            </Col>
          </Row>

          {item.root_cause && (
            <Card size="small" title="原因记录" style={{ borderLeft: '3px solid #1677ff' }}>
              <Typography.Paragraph style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
                {item.root_cause}
              </Typography.Paragraph>
            </Card>
          )}

          {(screenshots.length > 0 || files.length > 0) && (
            <Card id="public-defect-attachments" size="small" title={`附件与截图 (${attachments.length})`}>
              {screenshots.length > 0 && (
                <div style={{ marginBottom: files.length > 0 ? 12 : 0 }}>
                  <Image.PreviewGroup>
                    <Space wrap size={10}>
                      {screenshots.map((img) => {
                        const previewUrl = defectsApi.getPublicAttachmentUrl(token, item.defect_id, img.id, true);
                        const downloadUrl = defectsApi.getPublicAttachmentUrl(token, item.defect_id, img.id, false);
                        return (
                          <div
                            key={img.id}
                            style={{ border: '1px solid #e5e7eb', borderRadius: 8, padding: 6, background: '#fff', width: 172 }}
                          >
                            <Image
                              src={previewUrl}
                              alt={img.file_name}
                              width={158}
                              height={100}
                              style={{ objectFit: 'cover', borderRadius: 4, background: '#f5f7fa' }}
                              preview={{
                                mask: (
                                  <Space size={4}>
                                    <EyeOutlined />
                                    <span>预览</span>
                                  </Space>
                                ),
                              }}
                            />
                            <Space style={{ width: '100%', justifyContent: 'space-between', marginTop: 4 }} size={4}>
                              <Typography.Text
                                type="secondary"
                                ellipsis
                                style={{ width: 112, fontSize: 11.5 }}
                                title={`${img.file_name} (${formatFileSize(img.size_bytes)})`}
                              >
                                {img.file_name}
                              </Typography.Text>
                              <a href={downloadUrl} download={img.file_name} title="下载原图" style={{ fontSize: 12 }}>
                                <DownloadOutlined />
                              </a>
                            </Space>
                          </div>
                        );
                      })}
                    </Space>
                  </Image.PreviewGroup>
                </div>
              )}
              {files.length > 0 && (
                <List
                  size="small"
                  dataSource={files}
                  renderItem={(f) => (
                    <List.Item
                      actions={[
                        <a
                          key="dl"
                          href={defectsApi.getPublicAttachmentUrl(token, item.defect_id, f.id, false)}
                          download={f.file_name}
                        >
                          <DownloadOutlined /> 下载
                        </a>,
                      ]}
                    >
                      <Space size={8}>
                        <PaperClipOutlined />
                        <Typography.Text>{f.file_name}</Typography.Text>
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                          {formatFileSize(f.size_bytes)}
                        </Typography.Text>
                      </Space>
                    </List.Item>
                  )}
                />
              )}
            </Card>
          )}

          {item.writeback_status !== 'none' && (
            <Alert
              showIcon
              type={item.writeback_status === 'applied' ? 'success' : item.writeback_status === 'rejected' ? 'error' : 'warning'}
              message={`最新反馈：${wb.label}${item.proposed_status ? ` · 提议状态「${item.proposed_status}」` : ''}`}
              description={
                <Space direction="vertical" size={2}>
                  <span>{item.proposed_fix_note || '—'}</span>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {[item.submitted_by_name ? `提交人：${item.submitted_by_name}` : '', item.submitted_at ? formatDateTime(item.submitted_at) : '']
                      .filter(Boolean)
                      .join(' · ')}
                  </Typography.Text>
                </Space>
              }
            />
          )}

          <Card size="small" title="提交修复反馈">
            <Form form={form} layout="vertical" onFinish={(v) => feedbackMutation.mutate(v)}>
              <Row gutter={12}>
                <Col xs={24} sm={12}>
                  <Form.Item name="operator_name" label="处理人姓名（选填）">
                    <Input placeholder="选填，例如：张三" maxLength={120} />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="proposed_status" label="建议状态" initialValue="已修复">
                    <Select
                      options={[
                        { value: '已修复', label: '已修复' },
                        { value: '待复测', label: '待复测' },
                        { value: '已解决', label: '已解决' },
                      ]}
                    />
                  </Form.Item>
                </Col>
              </Row>
              <Form.Item name="fix_note" label="修复说明（选填）">
                <Input.TextArea rows={3} maxLength={2000} showCount placeholder="选填，说明根因、修复提交记录与自测结论" />
              </Form.Item>
              <Space style={{ width: '100%', justifyContent: 'flex-end' }}>
                <Button onClick={onClose}>关闭</Button>
                <Button type="primary" htmlType="submit" loading={feedbackMutation.isPending}>
                  {hasNext ? '提交并查看下一条' : '提交反馈'}
                </Button>
              </Space>
            </Form>
          </Card>
        </Space>
      )}
    </Drawer>
  );
}
