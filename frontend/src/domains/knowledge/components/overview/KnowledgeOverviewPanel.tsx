/**
 * 知识中心概览面板（KC01 / KC07 / KC11）：
 * 紧凑 KPI 指标卡（区分文档与切片分母，零分母显示 N/A）、范围说明、主题卡片、最近变更与独立健康告警。
 */
import { BookOutlined, FileTextOutlined, ThunderboltOutlined, WarningOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Col, List, Row, Space, Statistic, Tag, Typography } from 'antd';
import { knowledgeCenterApi } from '@/domains/knowledge/api/knowledgeCenterApi';
import {
  CATEGORY_LABELS,
  formatRatioOrNA,
  PIPELINE_STATUS_META,
  SUMMARY_STATUS_META,
} from '@/domains/knowledge/components/knowledgeLabels';
import { queryKeys } from '@/shared/api/queryKeys';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

interface Props {
  projectId: number;
  baseId?: number;
  baseName?: string;
  canEdit: boolean;
  onSelectTopic: (category: string) => void;
  onOpenDocument: (docId: number) => void;
  onOpenBackfill: () => void;
}

const SEVERITY_COLOR: Record<string, string> = { error: 'red', warning: 'orange', info: 'blue' };

export function KnowledgeOverviewPanel({
  projectId, baseId, baseName, canEdit, onSelectTopic, onOpenDocument, onOpenBackfill,
}: Props) {
  const overviewQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.overview(projectId, baseId),
    queryFn: () => knowledgeCenterApi.getOverview(projectId, baseId),
  });

  if (overviewQuery.isPending) return <LoadingState tip="正在加载知识中心概览..." />;
  if (overviewQuery.isError) return <ErrorState error={overviewQuery.error} onRetry={overviewQuery.refetch} />;

  const data = overviewQuery.data;
  const topics = data.topic_cards ?? [];
  const recentUpdates = data.recent_updates ?? [];
  const healthItems = data.health_items ?? [];
  const scopeTitle = baseName ? `当前范围：知识库「${baseName}」` : '当前范围：项目全部知识库';

  const kpis = [
    {
      title: '活跃文档 / 章节',
      value: data.active_documents,
      suffix: '篇',
      sub: `解析完成 ${data.parsed_documents}/${data.active_documents} · 阅读章节 ${data.available_sections} 节`,
    },
    {
      title: '关键词文档覆盖率',
      value: formatRatioOrNA(data.keyword_coverage_ratio, data.active_documents),
      sub: `关键词已索引 ${data.keyword_indexed_documents}/${data.active_documents} 篇 · 活跃切片 ${data.active_chunks} 条`,
    },
    {
      title: '向量文档覆盖率',
      value: formatRatioOrNA(data.vector_coverage_ratio, data.active_documents),
      sub: `向量已索引 ${data.vector_indexed_documents}/${data.active_documents} 篇`,
    },
    {
      title: '摘要文档覆盖率',
      value: formatRatioOrNA(data.summary_coverage_ratio, data.active_documents),
      sub: `已生成摘要 ${data.summarized_documents}/${data.active_documents} 篇`,
    },
  ];

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Card
        size="small"
        style={{ background: 'var(--atp-subtle)', borderColor: 'var(--atp-border)' }}
      >
        <Row align="middle" justify="space-between" gutter={[12, 8]}>
          <Col flex="1 1 240px" style={{ minWidth: 0 }}>
            <Space direction="vertical" size={2}>
              <Typography.Text strong style={{ color: 'var(--atp-text)' }}>
                <BookOutlined style={{ marginRight: 6, color: 'var(--atp-brand)' }} />
                {scopeTitle}
              </Typography.Text>
              <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                解析、检索索引与 AI 摘要三条流水线相互独立；点击下方主题卡片或文档条目可直接进入三栏阅读与溯源视图。
              </Typography.Text>
              {data.summary_preview?.summary_text && (
                <Typography.Text style={{ fontSize: 12.5, color: 'var(--atp-secondary)' }}>
                  范围概览：{data.summary_preview.summary_text}
                </Typography.Text>
              )}
            </Space>
          </Col>
          {canEdit && (
            <Col>
              <Button icon={<ThunderboltOutlined />} onClick={onOpenBackfill}>
                批量摘要回填预览
              </Button>
            </Col>
          )}
        </Row>
      </Card>

      <Row gutter={[12, 12]}>
        {kpis.map((item) => (
          <Col key={item.title} xs={24} sm={12} lg={6}>
            <Card size="small" style={{ height: '100%' }}>
              <Statistic title={item.title} value={item.value} suffix={item.suffix} />
              <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 4 }}>
                {item.sub}
              </Typography.Text>
            </Card>
          </Col>
        ))}
      </Row>

      <Card size="small" title="知识主题导航（点击进入目录阅读）">
        {topics.length === 0 ? (
          <EmptyState description="当前范围暂无文档主题，上传或录入文档后将自动按分类聚合" />
        ) : (
          <Row gutter={[12, 12]}>
            {topics.map((topic, idx) => (
              <Col key={`${topic.knowledge_base_id ?? 'all'}-${topic.category}-${idx}`} xs={24} sm={12} md={8} lg={6}>
                <Card
                  size="small"
                  hoverable
                  onClick={() => onSelectTopic(topic.category)}
                  style={{ borderColor: 'var(--atp-border)', height: '100%' }}
                >
                  <Space direction="vertical" size={4} style={{ width: '100%' }}>
                    <Space style={{ justifyContent: 'space-between', width: '100%' }}>
                      <Typography.Text strong>
                        {CATEGORY_LABELS[topic.category] || topic.category}
                      </Typography.Text>
                      <Tag>{topic.document_count} 篇</Tag>
                    </Space>
                    {topic.knowledge_base_name && (
                      <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                        知识库：{topic.knowledge_base_name}
                      </Typography.Text>
                    )}
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      解析 {topic.parsed_count}/{topic.document_count} · 摘要 {topic.summarized_count}/{topic.document_count}（
                      {formatRatioOrNA(topic.summary_coverage_ratio, topic.document_count)}）
                    </Typography.Text>
                    {topic.latest_updated_at && (
                      <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                        最近更新：{formatDateTime(topic.latest_updated_at)}
                      </Typography.Text>
                    )}
                  </Space>
                </Card>
              </Col>
            ))}
          </Row>
        )}
      </Card>

      <Row gutter={[12, 12]}>
        <Col xs={24} lg={12}>
          <Card size="small" title="最近文档变更">
            {recentUpdates.length === 0 ? (
              <EmptyState description="暂无最近变更记录" />
            ) : (
              <List
                size="small"
                dataSource={recentUpdates}
                renderItem={(item) => {
                  const sumMeta = SUMMARY_STATUS_META[item.summary_status as keyof typeof SUMMARY_STATUS_META] ?? {
                    label: item.summary_status, color: 'default',
                  };
                  const parseMeta = PIPELINE_STATUS_META[item.parse_status] ?? {
                    label: item.parse_status, color: 'default',
                  };
                  return (
                    <List.Item
                      style={{ cursor: 'pointer', paddingInline: 4 }}
                      onClick={() => onOpenDocument(item.document_id)}
                    >
                      <List.Item.Meta
                        avatar={<FileTextOutlined style={{ color: 'var(--atp-brand)' }} />}
                        title={
                          <Space size={6} wrap>
                            <span>{item.title}</span>
                            <Tag>v{item.current_version}</Tag>
                            <Tag color={parseMeta.color}>{parseMeta.label}</Tag>
                            <Tag color={sumMeta.color}>{sumMeta.label}</Tag>
                          </Space>
                        }
                        description={`${CATEGORY_LABELS[item.category] ?? item.category} · ${item.source_type} · ${formatDateTime(item.updated_at)}`}
                      />
                    </List.Item>
                  );
                }}
              />
            )}
          </Card>
        </Col>

        <Col xs={24} lg={12}>
          <Card size="small" title="可执行健康告警（解析 / 索引 / 摘要独立诊断）">
            {healthItems.length === 0 ? (
              <EmptyState description="当前范围文档解析、索引与摘要状态均健康" />
            ) : (
              <List
                size="small"
                dataSource={healthItems}
                renderItem={(item) => {
                  const firstDocId = item.document_ids?.[0];
                  return (
                    <List.Item
                      actions={
                        firstDocId
                          ? [
                              <Button key="open" type="link" size="small" onClick={() => onOpenDocument(firstDocId)}>
                                前往查看
                              </Button>,
                            ]
                          : undefined
                      }
                    >
                      <List.Item.Meta
                        avatar={<WarningOutlined style={{ color: 'var(--atp-warning)' }} />}
                        title={
                          <Space size={6} wrap>
                            <Tag color={SEVERITY_COLOR[item.severity] ?? 'default'}>{item.severity}</Tag>
                            <span>{item.title}</span>
                            <Tag>{item.count} 项</Tag>
                          </Space>
                        }
                        description={item.detail}
                      />
                    </List.Item>
                  );
                }}
              />
            )}
          </Card>
        </Col>
      </Row>
    </Space>
  );
}
