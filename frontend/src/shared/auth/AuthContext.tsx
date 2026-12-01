/**
 * 全局认证上下文：管理当前登录用户、登录/登出流程及 401 自动失效回调。
 */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { httpClient, registerUnauthorizedHandler, tokenStore } from '@/shared/api/httpClient';
import type { Schemas, TokenResponse, UserOut } from '@/shared/api/types';

interface AuthContextValue {
  user: UserOut | null;
  ready: boolean;
  login: (username: string, password: string) => Promise<void>;
  register: (body: Schemas['RegisterRequest']) => Promise<UserOut>;
  logout: () => Promise<void>;
  refreshMe: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserOut | null>(null);
  const [ready, setReady] = useState(false);

  const refreshMe = useCallback(async () => {
    const token = tokenStore.get();
    if (!token) {
      setUser(null);
      setReady(true);
      return;
    }
    try {
      const { data } = await httpClient.get<UserOut>('/auth/me');
      setUser(data);
    } catch {
      tokenStore.clear();
      setUser(null);
    } finally {
      setReady(true);
    }
  }, []);

  useEffect(() => {
    registerUnauthorizedHandler(() => {
      setUser(null);
    });
    void refreshMe();
  }, [refreshMe]);

  const login = useCallback(async (username: string, password: string) => {
    const { data } = await httpClient.post<TokenResponse>('/auth/login', { username, password });
    tokenStore.set(data.access_token);
    setUser(data.user);
  }, []);

  const register = useCallback(async (body: Schemas['RegisterRequest']) => {
    const { data } = await httpClient.post<UserOut>('/auth/register', body);
    return data;
  }, []);

  const logout = useCallback(async () => {
    try {
      await httpClient.post<void>('/auth/logout');
    } catch {
      // 忽略网络异常，确保本地令牌与状态被清空
    } finally {
      tokenStore.clear();
      setUser(null);
    }
  }, []);

  const value = useMemo(
    () => ({ user, ready, login, register, logout, refreshMe }),
    [user, ready, login, register, logout, refreshMe],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth 必须在 AuthProvider 内使用');
  }
  return ctx;
}
