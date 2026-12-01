/**
 * 平台统一登录页面（已关闭自助注册，账号由系统管理后台组织/用户管理统一开通）。
 */
import { LockOutlined, SafetyCertificateOutlined, UserOutlined } from '@ant-design/icons';
import { App, Button, Card, Form, Input, Typography } from 'antd';
import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { getErrorMessage } from '@/shared/api/httpClient';
import { useAuth } from '@/shared/auth/AuthContext';

export function LoginPage() {
  const { login } = useAuth();
  const { message } = App.useApp();
  const navigate = useNavigate();
  const location = useLocation();
  const [submitting, setSubmitting] = useState(false);

  const redirectTo = (location.state as { from?: string } | null)?.from || '/workspace/overview';

  const handleLogin = async (values: { username: string; password: string }) => {
    setSubmitting(true);
    try {
      await login(values.username.trim(), values.password);
      message.success('登录成功');
      navigate(redirectTo, { replace: true });
    } catch (error) {
      message.error(getErrorMessage(error, '用户名或密码错误'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="atp-login">
      <Card className="atp-login-panel">
        <div className="atp-login-title">
          <span className="atp-brand-icon"><SafetyCertificateOutlined /></span>
          <h1>登录 AI-Test</h1>
        </div>
        <Form layout="vertical" onFinish={(v) => void handleLogin(v)}>
          <Form.Item
            name="username"
            label="用户名或邮箱"
            rules={[{ required: true, message: '请输入用户名或邮箱' }]}
          >
            <Input prefix={<UserOutlined />} placeholder="请输入用户名或邮箱" autoComplete="username" />
          </Form.Item>
          <Form.Item
            name="password"
            label="密码"
            rules={[{ required: true, message: '请输入密码' }]}
          >
            <Input.Password
              prefix={<LockOutlined />}
              placeholder="请输入密码"
              autoComplete="current-password"
            />
          </Form.Item>
          <Button type="primary" htmlType="submit" block loading={submitting}>
            登 录
          </Button>
        </Form>

        <Typography.Text type="secondary" className="atp-login-note">
          如需开通账号，请联系平台管理员。
        </Typography.Text>
      </Card>
    </div>
  );
}
