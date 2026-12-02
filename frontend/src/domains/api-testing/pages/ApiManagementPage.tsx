/**
 * 接口管理页（/workspace/api-management）：
 * 与接口测试页共享同一接口资产服务与目录，侧重集合树、定义 Schema、导入与版本追踪。
 */
import { RobotOutlined } from '@ant-design/icons';
import { Button } from 'antd';
import { useNavigate } from 'react-router-dom';
import { ApiTestingPage } from './ApiTestingPage';
import { usePageContext, useRegisterPageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ApiManagementPage() {
  const { projectId, currentProject } = useWorkspace();
  const { setPanelOpen } = usePageContext();
  const navigate = useNavigate();

  useRegisterPageContext(
    {
      resource_type: 'api_definition',
      allowed_actions: ['read', 'propose_draft'],
      summary: `${currentProject?.name ?? ''} · 接口定义、集合与 Schema 管理`,
    },
    [projectId, currentProject?.name],
  );

  return (
    <div className="atp-page-shell">
      <div className="atp-toolbar" style={{ marginBottom: 0 }}>
        <Button size="small" onClick={() => navigate('/workspace/api-testing')}>
          切换到接口调试与批量测试
        </Button>
        <Button size="small" icon={<RobotOutlined />} onClick={() => setPanelOpen(true)}>
          AI 契约与边界分析
        </Button>
      </div>
      <ApiTestingPage />
    </div>
  );
}
