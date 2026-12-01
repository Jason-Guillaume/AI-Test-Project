/**
 * 统一测试报告中心：手工/接口/业务场景/UI/本地流水线/安全报告 + JUnit XML 安全导入 + 真实 Allure 报告中心。
 */
import { DeleteOutlined, ShareAltOutlined, UploadOutlined } from '@ant-design/icons';
import { ProTable, type ActionType, type ProColumns } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import {
  App,
  Button,
  Card,
  Col,
  Drawer,
  Popconfirm,
  Row,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Upload,
} from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import { reportsApi, type ReportItem } from '@/api/p2p3';
import { qualityReportsApi, type AllureVersionItem } from '@/api/quality';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function ReportsPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [projectId, setProjectId] = useState<number | null>(null);
  const [detailId, setDetailId] = useState<number | null>(null);

  const detailQuery = useQuery({
    queryKey: ['report-detail', projectId, detailId],
    queryFn: () => qualityReportsApi.getDetail(projectId!, detailId!),
    enabled: projectId !== null && detailId !== null,
  });

  const allureQuery = useQuery({
    queryKey: ['allure-versions', projectId],
    queryFn: () => qualityReportsApi.listAllureVersions(projectId!),
    enabled: projectId !== null,
  });

  const columns: ProColumns<ReportItem>[] = [
    {
      title: '报告标题',
      dataIndex: 'title',
      search: false,
      render: (_, r) => <a onClick={() => setDetailId(r.id)}>{r.title}</a>,
    },
    {
      title: '类型',
      dataIndex: 'report_type',
      width: 130,
      valueType: 'select',
      valueEnum: {
        manual: { text: '手工测试' },
        api: { text: '接口测试' },
        scenario: { text: '业务场景' },
        ui: { text: 'UI 自动化' },
        local_pipeline: { text: '本地流水线' },
        security: { text: '业务安全测试' },
        plan: { text: '测试计划' },
      },
      render: (v) => <Tag color="blue">{v}</Tag>,
    },
    {
      title: '结论',
      search: false,
      width: 100,
      render: (_, r) => {
        const st = String(r.summary_json?.status ?? 'incomplete');
        return <Tag color={st === 'passed' ? 'green' : st === 'failed' ? 'red' : 'orange'}>{st}</Tag>;
      },
    },
    {
      title: '通过率',
      search: false,
      width: 90,
      render: (_, r) => `${Number(r.summary_json?.pass_rate ?? 0)}%`,
    },
    {
      title: '生成时间',
      dataIndex: 'created_at',
      search: false,
      width: 170,
      render: (_, r) => dayjs(r.created_at).format('YYYY-MM-DD HH:mm:ss'),
    },
    {
      title: '操作',
      valueType: 'option',
      width: 200,
      render: (_, r) => [
        <a key="detail" onClick={() => setDetailId(r.id)}>
          查看明细
        </a>,
        <a
          key="share"
          onClick={async () => {
            if (!projectId) return;
            const res = await reportsApi.share(projectId, r.id);
            message.success(`公开报告令牌：${res.share_token}`);
          }}
        >
          <ShareAltOutlined /> 分享
        </a>,
        <Popconfirm
          key="del"
          title="确认将此报告移入统一回收站？"
          onConfirm={async () => {
            if (!projectId) return;
            await qualityReportsApi.deleteReport(projectId, r.id, '报告中心删除');
            message.success('已移入统一回收站');
            void actionRef.current?.reload();
          }}
        >
          <a style={{ color: '#ff4d4f' }}>删除</a>
        </Popconfirm>,
      ],
    },
  ];

  return (
    <PageShell
      title="统一测试报告中心"
      subTitle="基于公共 Job/TestRun/TestResult/Artifact 协议，支持 JUnit XML 安全导入与真实 Allure 静态报告托管"
      extra={[
        <ProjectSelector
          key="ps"
          value={projectId}
          onChange={(id) => {
            setProjectId(id);
            setDetailId(null);
            void actionRef.current?.reload();
          }}
        />,
      ]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <Tabs
          items={[
            {
              key: 'reports',
              label: '统一报告列表',
              children: (
                <ProTable<ReportItem>
                  key={projectId}
                  rowKey="id"
                  actionRef={actionRef}
                  columns={columns}
                  toolBarRender={() => [
                    <Upload
                      key="junit"
                      showUploadList={false}
                      accept=".xml"
                      beforeUpload={async (file) => {
                        try {
                          const res = await qualityReportsApi.importJunit(projectId, file, file.name);
                          message.success(
                            res.idempotent_reused
                              ? `命中幂等记录，复用报告 #${res.report_id}`
                              : `JUnit 导入成功：共 ${res.total_count} 条，结论 ${res.run_status}`,
                          );
                          void actionRef.current?.reload();
                        } catch (err) {
                          message.error(getErrorMessage(err));
                        }
                        return false;
                      }}
                    >
                      <Button icon={<UploadOutlined />}>导入 JUnit XML</Button>
                    </Upload>,
                  ]}
                  request={async (params) => {
                    const res = await reportsApi.list(projectId, {
                      page: params.current || 1,
                      page_size: params.pageSize || 20,
                      report_type: params.report_type as string | undefined,
                    });
                    return { data: res.items, total: res.total, success: true };
                  }}
                />
              ),
            },
            {
              key: 'allure',
              label: '真实 Allure 报告中心',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size="middle">
                  <Space>
                    <Upload
                      showUploadList={false}
                      accept=".zip"
                      beforeUpload={async (file) => {
                        try {
                          const res = await qualityReportsApi.uploadAllure(projectId, file, 'allure_static_bundle');
                          message.success(`真实 Allure 静态报告 v${res.version_no} 上传成功`);
                          void allureQuery.refetch();
                        } catch (err) {
                          message.error(getErrorMessage(err));
                        }
                        return false;
                      }}
                    >
                      <Button type="primary" icon={<UploadOutlined />}>上传 Allure 静态报告包 (.zip)</Button>
                    </Upload>
                    <Upload
                      showUploadList={false}
                      accept=".zip"
                      beforeUpload={async (file) => {
                        try {
                          const res = await qualityReportsApi.uploadAllure(projectId, file, 'allure_results');
                          message.success(`真实 Allure Results v${res.version_no} 上传成功`);
                          void allureQuery.refetch();
                        } catch (err) {
                          message.error(getErrorMessage(err));
                        }
                        return false;
                      }}
                    >
                      <Button icon={<UploadOutlined />}>上传 Allure Results (.zip)</Button>
                    </Upload>
                    <Popconfirm
                      title="清理历史 Allure 版本（仅保留最新 5 个版本）？"
                      onConfirm={async () => {
                        const res = await qualityReportsApi.cleanupAllure(projectId, 5, 0);
                        message.success(`已清理 ${res.cleaned_versions} 个历史版本`);
                        void allureQuery.refetch();
                      }}
                    >
                      <Button icon={<DeleteOutlined />}>存储清理</Button>
                    </Popconfirm>
                  </Space>

                  <Table<AllureVersionItem>
                    rowKey="id"
                    dataSource={allureQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '版本', dataIndex: 'version_no', width: 80, render: (v: number) => `v${v}` },
                      { title: '产物类型', dataIndex: 'source_type', width: 160, render: (v: string) => <Tag color="purple">{v}</Tag> },
                      { title: '体积 (字节)', dataIndex: 'size_bytes', width: 120 },
                      {
                        title: '状态',
                        width: 100,
                        render: (_, v) => (v.is_cleaned ? <Tag>已清理</Tag> : <Tag color="green">可用</Tag>),
                      },
                      { title: '上传时间', dataIndex: 'created_at', width: 170, render: (v: string) => dayjs(v).format('YYYY-MM-DD HH:mm:ss') },
                    ]}
                  />
                </Space>
              ),
            },
          ]}
        />
      )}

      <Drawer
        title={detailQuery.data ? detailQuery.data.report.title : '报告详情'}
        open={detailId !== null}
        width={760}
        onClose={() => setDetailId(null)}
      >
        {detailQuery.data ? (
          <Space direction="vertical" style={{ width: '100%' }} size="middle">
            <Row gutter={12}>
              <Col span={4}><Card size="small"><Statistic title="结论" value={detailQuery.data.run_status} /></Card></Col>
              <Col span={4}><Card size="small"><Statistic title="总计" value={detailQuery.data.total_count} /></Card></Col>
              <Col span={4}><Card size="small"><Statistic title="通过" value={detailQuery.data.passed_count} /></Card></Col>
              <Col span={4}><Card size="small"><Statistic title="失败" value={detailQuery.data.failed_count} /></Card></Col>
              <Col span={4}><Card size="small"><Statistic title="阻塞" value={detailQuery.data.blocked_count} /></Card></Col>
              <Col span={4}><Card size="small"><Statistic title="跳过/取消" value={detailQuery.data.skipped_count + detailQuery.data.cancelled_count} /></Card></Col>
            </Row>
            <Card size="small" title="执行明细与失败原因">
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={detailQuery.data.results}
                columns={[
                  { title: '用例/检查项', dataIndex: 'case_title' },
                  { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <Tag>{v}</Tag> },
                  { title: '耗时(ms)', dataIndex: 'duration_ms', width: 90 },
                  { title: '失败原因', dataIndex: 'error_message', ellipsis: true },
                ]}
              />
            </Card>
            <Card size="small" title={`真实证据产物 (${detailQuery.data.evidences.length})`}>
              <Table
                rowKey="artifact_id"
                size="small"
                pagination={false}
                dataSource={detailQuery.data.evidences}
                columns={[
                  { title: '类型', dataIndex: 'kind', width: 100 },
                  { title: '文件名', dataIndex: 'name' },
                  { title: '大小(B)', dataIndex: 'size_bytes', width: 100 },
                ]}
              />
            </Card>
          </Space>
        ) : null}
      </Drawer>
    </PageShell>
  );
}
