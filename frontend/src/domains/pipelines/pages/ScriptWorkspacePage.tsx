import { Alert } from 'antd';
import { Link } from 'react-router-dom';
import { PageHeader } from '@/shared/components/PageHeader';

export function ScriptWorkspacePage() {
  return (
    <div className="atp-page-shell">
      <PageHeader title="自动化脚本" extra={<Link to="/workspace/pipelines">打开本地流水线</Link>} />
      <Alert
        type="info"
        showIcon
        message="当前服务未提供脚本文件工作区"
        description="已纳管的代码仓库可通过本地流水线执行。在线编辑需要后端提供文件树读取、文件保存与版本接口。"
      />
    </div>
  );
}
