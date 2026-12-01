/**
 * AI 评测中心页面：统一管理 LLM / Agent / RAG / ASR(JiWER) / 说话人 DER / FunASR 调优 / AI 安全评测。
 */
import { PlusOutlined } from '@ant-design/icons';
import { ModalForm, ProFormSelect, ProFormSwitch, ProFormText } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { p4p5Api } from '@/api/p4p5';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function AiEvaluationPage() {
  const { message } = App.useApp();
  const [projectId, setProjectId] = useState<number | null>(null);

  const datasetsQuery = useQuery({ queryKey: ['eval-datasets', projectId], queryFn: () => p4p5Api.listEvalDatasets(projectId!), enabled: projectId !== null });
  const funasrQuery = useQuery({ queryKey: ['funasr-exps', projectId], queryFn: () => p4p5Api.listFunasrExperiments(projectId!), enabled: projectId !== null });

  return (
    <PageShell
      title="AI 评测中心"
      subTitle="LLM / Agent / RAG / ASR(JiWER CER-WER) / 说话人(DER) / FunASR 参数调优 / AI 安全统一评测"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={setProjectId} />]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <Tabs
          items={[
            {
              key: 'datasets',
              label: '评测数据集',
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <ModalForm
                    title="新建 AI 评测数据集"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新建数据集</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      await p4p5Api.createEvalDataset(projectId, {
                        name: v.name as string,
                        dataset_type: v.dataset_type as string,
                        has_ground_truth: Boolean(v.has_ground_truth),
                      });
                      message.success('评测数据集已创建');
                      void datasetsQuery.refetch();
                      return true;
                    }}
                  >
                    <ProFormText name="name" label="数据集名称" rules={[{ required: true }]} />
                    <ProFormSelect
                      name="dataset_type"
                      label="评测类型"
                      initialValue="asr"
                      options={[
                        { label: 'LLM 模型评测', value: 'llm' },
                        { label: 'Agent 评测', value: 'agent' },
                        { label: 'RAG 检索评测', value: 'rag' },
                        { label: 'ASR 语音转写评测 (JiWER)', value: 'asr' },
                        { label: '说话人分离评测 (RTTM/DER)', value: 'speaker' },
                        { label: 'AI 安全红队评测', value: 'security' },
                      ]}
                    />
                    <ProFormSwitch name="has_ground_truth" label="包含标准参考答案（无标准答案时禁算虚假 CER/WER）" initialValue={true} />
                  </ModalForm>
                  <Table
                    rowKey="id"
                    dataSource={datasetsQuery.data || []}
                    pagination={false}
                    columns={[
                      { title: '名称', dataIndex: 'name' },
                      { title: '类型', dataIndex: 'dataset_type', render: (v: string) => <Tag color="blue">{v}</Tag> },
                      { title: '标准答案', dataIndex: 'has_ground_truth', render: (v: boolean) => (v ? <Tag color="green">已标注</Tag> : <Tag color="orange">无标准答案(代理评测)</Tag>) },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'funasr',
              label: 'FunASR 参数调优实验',
              children: (
                <Table
                  rowKey="id"
                  dataSource={funasrQuery.data || []}
                  pagination={false}
                  columns={[
                    { title: '实验名称', dataIndex: 'name' },
                    { title: '参数版本', dataIndex: 'param_version', render: (v: string) => <Tag>{v}</Tag> },
                    { title: '平均 CER', dataIndex: 'avg_cer', render: (v: number | null) => (v ?? '-') },
                    { title: '平均 WER', dataIndex: 'avg_wer', render: (v: number | null) => (v ?? '-') },
                    { title: '平均 RTF', dataIndex: 'avg_rtf', render: (v: number | null) => (v ?? '-') },
                    { title: '平均 DER', dataIndex: 'avg_der', render: (v: number | null) => (v ?? '-') },
                  ]}
                />
              ),
            },
          ]}
        />
      )}
    </PageShell>
  );
}
