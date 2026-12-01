/**
 * 平台统一登录与注册页面。
 */
import { LockOutlined, MailOutlined, SafetyCertificateOutlined, UserOutlined } from '@ant-design/icons';
import { App, Button, Card, Form, Input, Space, Tabs, Typography } from 'antd';
import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { getErrorMessage } from '@/shared/api/httpClient';
import { useAuth } from '@/shared/auth/AuthContext';

export function LoginPage() {
  const { login, register } = useAuth();
  const { message } = App.useApp();
  const navigate = useNavigate();
  const location = useLocation();
  const [submitting, setSubmitting] = useState(false);
  const [activeTab, setActiveTab] = useState<'login' | 'register'>('login');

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

  const handleRegister = async (values: {
    username: string;
    email: string;
    full_name?: string;
    password: string;
  }) => {
    setSubmitting(true);
    try {
      await register({
        username: values.username.trim(),
        email: values.email.trim(),
        full_name: values.full_name?.trim() || values.username.trim(),
        password: values.password,
      });
      message.success('注册成功，请使用新账号登录');
      setActiveTab('login');
    } catch (error) {
      message.error(getErrorMessage(error, '注册失败'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        background: '#f1f5f9',
        padding: 20,
      }}
    >
      <Card
        style={{ width: 420, maxWidth: '100%', borderRadius: 8, border: '1px solid #e2e8f0' }}
        styles={{ body: { padding: 28 } }}
      >
        <Space direction="vertical" size={4} style={{ width: '100%', marginBottom: 18 }}>
          <Space size={8}>
            <SafetyCertificateOutlined style={{ fontSize: 22, color: '#1d4ed8' }} />
            <Typography.Title level={4} style={{ margin: 0 }}>
              AI-Test 企业级测试开发平台
            </Typography.Title>
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            统一项目工作台与系统管理后台 · V2 架构重构版
          </Typography.Text>
        </Space>

        <Tabs
          activeKey={activeTab}
          onChange={(k) => setActiveTab(k as 'login' | 'register')}
          items={[
            {
              key: 'login',
              label: '账号登录',
              children: (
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
              ),
            },
            {
              key: 'register',
              label: '注册账号',
              children: (
                <Form layout="vertical" onFinish={(v) => void handleRegister(v)}>
                  <Form.Item
                    name="username"
                    label="用户名"
                    rules={[
                      { required: true, message: '请输入用户名' },
                      { min: 3, message: '用户名至少 3 个字符' },
                    ]}
                  >
                    <Input prefix={<UserOutlined />} placeholder="输入英文字母或数字用户名" />
                  </Form.Item>
                  <Form.Item
                    name="email"
                    label="邮箱"
                    rules={[
                      { required: true, message: '请输入邮箱' },
                      { type: 'email', message: '请输入有效邮箱地址' },
                    ]}
                  >
                    <Input prefix={<MailOutlined />} placeholder="name@company.com" />
                  </Form.Item>
                  <Form.Item name="full_name" label="姓名">
                    <Input placeholder="可选，用于界面展示" />
                  </Form.Item>
                  <Form.Item
                    name="password"
                    label="密码"
                    rules={[
                      { required: true, message: '请输入密码' },
                      { min: 8, message: '密码至少 8 位' },
                    ]}
                  >
                    <Input.Password prefix={<LockOutlined />} placeholder="至少 8 位密码" />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" block loading={submitting}>
                    注 册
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
