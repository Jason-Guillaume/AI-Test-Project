/**
 * 流水线定时调度配置标签页：支持 IANA 时区、5 段 Cron 实时服务端预览、防重叠策略与调度审计记录。
 */
import { ClockCircleOutlined, SaveOutlined } from '@ant-design/icons';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Col, Form, Input, InputNumber, List, Row, Select, Space, Switch, Table, Tag, Typography } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { PipelineOut, Schemas } from '@/shared/api/types';
import { EmptyState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

// 服务端分页每页条数（总数取自服务端，不在截断数据上做前端分页）
const LIST_PAGE_SIZE = 10;

interface PipelineScheduleTabProps {
  projectId: number;
  pipeline: PipelineOut | null;
  environments: Schemas['EnvironmentOut'][];
}

const TIMEZONE_OPTIONS = [
  { value: 'Asia/Shanghai', label: 'Asia/Shanghai (UTC+8 中国标准时间)' },
  { value: 'UTC', label: 'UTC (协调世界时)' },
  { value: 'Asia/Tokyo', label: 'Asia/Tokyo (UTC+9)' },
  { value: 'America/New_York', label: 'America/New_York (美东时间)' },
  { value: 'Europe/London', label: 'Europe/London (伦敦时间)' },
];

export function PipelineScheduleTab({ projectId, pipeline, environments }: PipelineScheduleTabProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const revision = useRef(0);
  const [previewData, setPreviewData] = useState<Schemas['CronPreviewResponse'] | null>(null);

  useEffect(() => {
    if (!pipeline) return;
    revision.current++;
    setPreviewData(null);
    form.setFieldsValue({
      schedule_enabled: pipeline.schedule_enabled,
      schedule_branch: pipeline.schedule_branch || 'main',
      schedule_environment_id: pipeline.schedule_environment_id ?? undefined,
      schedule_timezone: pipeline.schedule_timezone || 'Asia/Shanghai',
      schedule_cron: pipeline.schedule_cron || '0 9 * * *',
      schedule_overlap_policy: pipeline.schedule_overlap_policy || 'skip',
      schedule_misfire_grace_seconds: pipeline.schedule_misfire_grace_seconds ?? 300,
    });
  }, [pipeline, form]);

  const [eventsPage, setEventsPage] = useState(1);
  useEffect(() => setEventsPage(1), [pipeline?.id]);
  const eventsQuery = useQuery({
    queryKey: ['pipeline-schedule-events', projectId, pipeline?.id, eventsPage],
    queryFn: () => pipelinesApi.listScheduleEvents(projectId, pipeline!.id, eventsPage, LIST_PAGE_SIZE),
    enabled: Boolean(projectId && pipeline?.id),
    placeholderData: keepPreviousData,
  });

  const previewMutation = useMutation({
    mutationFn: ({ cron, timezone }: { cron: string; timezone: string; id: number }) =>
      pipelinesApi.previewCron(projectId, { cron, timezone, count: 5 }),
    onSuccess: (res, { id }) => {
      if (revision.current !== id) return;
      setPreviewData(res);
      if (!res.valid) message.warning(res.error || 'Cron 表达式无效');
    },
    onError: (e, { id }) => { if (revision.current === id) message.error(getErrorMessage(e)); },
  });

  function preview() {
    setPreviewData(null);
    previewMutation.mutate({
      id: ++revision.current,
      cron: String(form.getFieldValue('schedule_cron') || '').trim(),
      timezone: String(form.getFieldValue('schedule_timezone') || 'Asia/Shanghai'),
    });
  }

  const saveMutation = useMutation({
    mutationFn: (values: Partial<Schemas['PipelineUpdate']>) =>
      pipelinesApi.savePipeline(projectId, pipeline!.id, values),
    onSuccess: () => {
      message.success('定时调度配置已持久化保存（由独立调度主节点同步生效）');
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'pipelines-inventory'] });
      void eventsQuery.refetch();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!pipeline) {
    return <EmptyState description="请先选择一条流水线以配置定时调度" />;
  }

  return (
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={14}>
        <Card size="small" title="定时构建配置">
          <Form form={form} layout="vertical" onValuesChange={changes => {
            if ('schedule_cron' in changes || 'schedule_timezone' in changes) {
              revision.current++;
              setPreviewData(null);
            }
          }} onFinish={v => {
            if (v.schedule_enabled && !previewData?.valid) {
              message.warning('请先预览当前时区和表达式的触发时间，再启用定时调度');
              preview();
              return;
            }
            saveMutation.mutate(v);
          }}>
            <Row gutter={12}>
              <Col xs={24} sm={8}>
                <Form.Item name="schedule_enabled" label="启用定时调度" valuePropName="checked">
                  <Switch disabled={pipeline.status === 'archived' || (!pipeline.local_project_id && !pipeline.repository_id)} />
                </Form.Item>
              </Col>
              <Col xs={24} sm={8}>
                <Form.Item name="schedule_branch" label="构建分支">
                  <Input placeholder="例如：test 或 main" />
                </Form.Item>
              </Col>
              <Col xs={24} sm={8}>
                <Form.Item name="schedule_environment_id" label="目标环境">
                  <Select
                    allowClear
                    placeholder="默认环境"
                    options={environments.map((e) => ({ value: e.id, label: e.name }))}
                  />
                </Form.Item>
              </Col>
            </Row>

            <Row gutter={12}>
              <Col xs={24} sm={12}>
                <Form.Item name="schedule_timezone" label="IANA 时区" rules={[{ required: true }]}>
                  <Select showSearch options={TIMEZONE_OPTIONS} />
                </Form.Item>
              </Col>
              <Col xs={24} sm={12}>
                <Form.Item name="schedule_cron" label="Cron 表达式（5 段）" rules={[{ required: true, message: '请输入 5 段 Cron' }]}>
                  <Input placeholder="0 9 * * *" />
                </Form.Item>
              </Col>
            </Row>

            <Row gutter={12}>
              <Col xs={24} sm={12}>
                <Form.Item name="schedule_overlap_policy" label="重叠执行策略">
                  <Select
                    options={[
                      { value: 'skip', label: '跳过重叠（默认：有活跃任务则跳过并记录原因）' },
                      { value: 'queue', label: '排队等待（顺序入队执行）' },
                    ]}
                  />
                </Form.Item>
              </Col>
              <Col xs={24} sm={12}>
                <Form.Item name="schedule_misfire_grace_seconds" label="错过宽限期（秒）">
                  <InputNumber min={10} max={3600} style={{ width: '100%' }} />
                </Form.Item>
              </Col>
            </Row>

            <Space wrap>
              <Button icon={<ClockCircleOutlined />} loading={previewMutation.isPending} onClick={preview}>
                预览未来 5 次触发
              </Button>
              <Button type="primary" htmlType="submit" disabled={pipeline.status === 'archived' || previewMutation.isPending} icon={<SaveOutlined />} loading={saveMutation.isPending}>
                保存定时配置
              </Button>
            </Space>
          </Form>
        </Card>
      </Col>

      <Col xs={24} lg={10}>
        <Card size="small" title="计划触发预览（服务端计算）">
          {previewData?.valid && previewData.occurrences?.length ? (
            <List
              size="small"
              dataSource={previewData.occurrences}
              renderItem={(item, idx) => (
                <List.Item>
                  <Typography.Text>
                    #{idx + 1} 本地：{item.local}
                  </Typography.Text>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    UTC: {item.utc}
                  </Typography.Text>
                </List.Item>
              )}
            />
          ) : (
            <Typography.Text type="secondary">
              {previewData?.error || '点击左侧“预览未来 5 次触发”校验时区与 Cron 表达式'}
            </Typography.Text>
          )}
        </Card>

        <Card size="small" title={`调度触发与跳过审计 (${eventsQuery.data?.total ?? 0})`} style={{ marginTop: 12 }}>
          <Table
            size="small"
            rowKey="id"
            pagination={{ current: eventsPage, pageSize: LIST_PAGE_SIZE, total: eventsQuery.data?.total ?? 0, onChange: setEventsPage, showSizeChanger: false }}
            loading={eventsQuery.isFetching}
            dataSource={eventsQuery.data?.items ?? []}
            columns={[
              { title: '计划时刻', dataIndex: 'scheduled_for', width: 150, render: (v: string) => formatDateTime(v) },
              {
                title: '结果',
                dataIndex: 'outcome',
                width: 110,
                render: (v: string) => <Tag color={v === 'triggered' ? 'green' : 'orange'}>{v}</Tag>,
              },
              { title: '原因', dataIndex: 'reason', ellipsis: true },
            ]}
          />
        </Card>
      </Col>
    </Row>
  );
}
