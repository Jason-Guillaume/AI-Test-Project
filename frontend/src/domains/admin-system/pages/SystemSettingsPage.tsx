/**
 * 系统管理后台 - 系统配置与运行态基线页面：展示后端实时健康探针与 V2 架构合规策略。
 */
import { ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Descriptions, Space, Tag } from 'antd';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { PageHeader } from '@/shared/components/PageHeader';

export function SystemSettingsPage() {
  const healthQuery = useQuery({
    queryKey: ['system', 'healthz'],
    queryFn: adminSystemApi.checkHealth,
  });

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="系统配置"
        subtitle="平台运行状态探针、全局安全红线与架构冻结策略总览"
        extra={
          <Button icon={<ReloadOutlined />} loading={healthQuery.isFetching} onClick={() => void healthQuery.refetch()}>
            刷新探针
          </Button>
        }
      />

      <Space direction="vertical" style={{ width: '100%' }} size={14}>
        <Card size="small" title="服务健康状态">
          <Descriptions bordered size="small" column={2}>
            <Descriptions.Item label="后端 API 健康检查 (/healthz)">
              {healthQuery.isError ? (
                <Tag color="error">连接异常</Tag>
              ) : (
                <Tag color="success">{healthQuery.data?.status ?? 'ok'}</Tag>
              )}
            </Descriptions.Item>
            <Descriptions.Item label="前端工程架构">
              React 18 + TypeScript Strict + Vite + Ant Design 5
            </Descriptions.Item>
          </Descriptions>
        </Card>

        <Card size="small" title="V2 平台安全与架构治理基线">
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="Agent Runtime 引擎">
              <Tag color="blue">Pydantic AI（无 LangGraph 依赖）</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="流水线执行模式">
              <Tag color="green">原生本地流水线（已移除 Jenkins / Dagu / 云效等外部 CI 入口）</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="AI 评测与 ASR 评测模块">
              <Tag color="default">本轮已冻结，工作台入口已隐藏</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="出站与安全策略">
              SSRF IP Pinning 防护、项目级授权目标白名单校验、高风险工具人工审批强制拦截、日志只读隔离
            </Descriptions.Item>
          </Descriptions>
        </Card>
      </Space>
    </div>
  );
}
