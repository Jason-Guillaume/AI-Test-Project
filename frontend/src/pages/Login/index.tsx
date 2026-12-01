/**
 * 登录与自助注册页面。
 */
import { LockOutlined, MailOutlined, UserOutlined } from '@ant-design/icons';
import { App, Button, Card, Form, Input, Tabs, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { getErrorMessage } from '@/api/client';
import { authApi } from '@/api/endpoints';
import { useAuth } from '@/auth/AuthContext';

export function LoginPage() {
  const { login } = useAuth();
  const { message } = App.useApp();
  const navigate = useNavigate();
  const [tab, setTab] = useState<'login' | 'register'>('login');
  const [loading, setLoading] = useState(false);

  const handleLogin = async (values: { username: string; password: string }) => {
    setLoading(true);
    try {
      await login(values.username, values.password);
      message.success('登录成功');
      navigate('/dashboard', { replace: true });
    } catch (err) {
      message.error(getErrorMessage(err, '登录失败'));
    } finally {
      setLoading(false);
    }
  };

  const handleRegister = async (values: {
    username: string;
    email: string;
    password: string;
    full_name?: string;
  }) => {
    setLoading(true);
    try {
      await authApi.register({
        username: values.username,
        email: values.email,
        password: values.password,
        full_name: values.full_name || values.username,
      });
      message.success('注册成功，请登录');
      setTab('login');
    } catch (err) {
      message.error(getErrorMessage(err, '注册失败'));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div
      style={{
        minHeight: '100vh',
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
        background: '#f5f7fa',
        padding: 24,
      }}
    >
      <Card style={{ width: 420, borderRadius: 12 }}>
        <div style={{ textAlign: 'center', marginBottom: 20 }}>
          <Typography.Title level={3} style={{ marginBottom: 4 }}>
            AI-Test-Project V2
          </Typography.Title>
          <Typography.Text type="secondary">AI 测试开发平台（模块化单体 V2）</Typography.Text>
        </div>

        <Tabs
          centered
          activeKey={tab}
          onChange={(k) => setTab(k as 'login' | 'register')}
          items={[
            {
              key: 'login',
              label: '账号登录',
              children: (
                <Form layout="vertical" onFinish={(v) => void handleLogin(v)}>
                  <Form.Item name="username" label="用户名或邮箱" rules={[{ required: true, message: '请输入用户名或邮箱' }]}>
                    <Input prefix={<UserOutlined />} placeholder="请输入用户名或邮箱" autoComplete="username" />
                  </Form.Item>
                  <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}>
                    <Input.Password prefix={<LockOutlined />} placeholder="请输入密码" autoComplete="current-password" />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" block loading={loading}>
                    登录
                  </Button>
                </Form>
              ),
            },
            {
              key: 'register',
              label: '注册账号',
              children: (
                <Form layout="vertical" onFinish={(v) => void handleRegister(v)}>
                  <Form.Item name="username" label="用户名" rules={[{ required: true, min: 3, message: '至少 3 位字符' }]}>
                    <Input prefix={<UserOutlined />} placeholder="字母、数字、下划线" />
                  </Form.Item>
                  <Form.Item name="email" label="邮箱" rules={[{ required: true, type: 'email', message: '请输入有效邮箱' }]}>
                    <Input prefix={<MailOutlined />} placeholder="name@example.com" />
                  </Form.Item>
                  <Form.Item name="full_name" label="显示名称">
                    <Input placeholder="可选" />
                  </Form.Item>
                  <Form.Item name="password" label="密码" rules={[{ required: true, min: 8, message: '密码至少 8 位' }]}>
                    <Input.Password prefix={<LockOutlined />} placeholder="至少 8 位密码" />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" block loading={loading}>
                    注册
                  </Button>
                </Form>
              ),
            },
          ]}
        />
      </Card>
    </div>
  );
}
