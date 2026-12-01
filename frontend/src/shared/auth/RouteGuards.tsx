/**
 * 路由权限守卫：未登录重定向至登录页，非管理员访问管理后台返回项目工作台并提示无权限。
 */
import React from 'react';
import { Button, Result } from 'antd';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '@/shared/auth/AuthContext';
import { LoadingState } from '@/shared/components/StateViews';

export function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, ready } = useAuth();
  const location = useLocation();
  if (!ready) {
    return <LoadingState tip="正在验证登录状态..." fullHeight />;
  }
  if (!user) {
    return <Navigate to="/login" state={{ from: location.pathname }} replace />;
  }
  return <>{children}</>;
}

export function RequireAdmin({ children }: { children: React.ReactNode }) {
  const { user, ready } = useAuth();
  const navigate = useNavigate();
  if (!ready) {
    return <LoadingState tip="正在校验管理员权限..." fullHeight />;
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  if (!user.is_admin) {
    return (
      <Result
        status="403"
        title="无权访问系统管理后台"
        subTitle="当前账号非平台管理员，如需操作组织、权限或 AI 治理配置请联系系统管理员。"
        extra={
          <Button type="primary" onClick={() => navigate('/workspace/overview', { replace: true })}>
            返回项目工作台
          </Button>
        }
      />
    );
  }
  return <>{children}</>;
}
