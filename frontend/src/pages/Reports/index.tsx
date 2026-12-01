/**
 * 报告中心页面：统一展示测试计划/API/UI/CI/安全/AI 报告，支持公开分享链接。
 */
import { ShareAltOutlined } from '@ant-design/icons';
import { ProTable, type ActionType, type ProColumns } from '@ant-design/pro-components';
import { App, Tag } from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { reportsApi, type ReportItem } from '@/api/testing';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function ReportsPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [projectId, setProjectId] = useState<number | null>(null);

  const columns: ProColumns<ReportItem>[] = [
    { title: '报告标题', dataIndex: 'title', search: false },
    {
      title: '类型',
      dataIndex: 'report_type',
      width: 110,
      valueType: 'select',
      valueEnum: {
        plan: { text: '测试计划' },
        api: { text: 'API 自动化' },
        ui: { text: 'Web UI' },
        ci: { text: 'CI 流水线' },
        security: { text: '安全测试' },
        ai_eval: { text: 'AI 评测' },
      },
      render: (v) => <Tag color="blue">{v}</Tag>,
    },
    {
      title: '通过率',
      search: false,
      width: 100,
      render: (_, r) => `${Number(r.summary_json?.pass_rate ?? 0)}%`,
    },
    {
      title: '生成时间',
      dataIndex: 'created_at',
      search: false,
      width: 180,
      render: (_, r) => dayjs(r.created_at).format('YYYY-MM-DD HH:mm:ss'),
    },
    {
      title: '操作',
      valueType: 'option',
      width: 120,
      render: (_, r) => [
        <a
          key="share"
          onClick={async () => {
            if (!projectId) return;
            const res = await reportsApi.share(projectId, r.id);
            message.success(`公开报告令牌：${res.share_token}`);
          }}
        >
          <ShareAltOutlined /> 公开分享
        </a>,
      ],
    },
  ];

  return (
    <PageShell
      title="报告中心"
      subTitle="统一聚合计划、API、Web UI、CI、安全与 AI 评测报告"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={(id) => { setProjectId(id); void actionRef.current?.reload(); }} />]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <ProTable<ReportItem>
          key={projectId}
          rowKey="id"
          actionRef={actionRef}
          columns={columns}
          request={async (params) => {
            const res = await reportsApi.list(projectId, {
              page: params.current || 1,
              page_size: params.pageSize || 20,
              report_type: params.report_type as string | undefined,
            });
            return { data: res.items, total: res.total, success: true };
          }}
        />
      )}
    </PageShell>
  );
}
