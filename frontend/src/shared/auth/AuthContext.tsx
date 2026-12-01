/**
 * 全局认证上下文：管理当前登录用户、登录/登出流程及 401 自动失效回调。
 */
import { useQueryClient } from '@tanstack/react-query';
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { httpClient, registerUnauthorizedHandler, tokenStore } from '@/shared/api/httpClient';
import type { TokenResponse, UserOut } from '@/shared/api/types';

interface AuthContextValue {
  user: UserOut | null;
  ready: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshMe: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient();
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
      queryClient.clear();
    });
    void refreshMe();
  }, [queryClient, refreshMe]);

  const login = useCallback(async (username: string, password: string) => {
    const { data } = await httpClient.post<TokenResponse>('/auth/login', { username, password });
    queryClient.clear();
    tokenStore.set(data.access_token);
    setUser(data.user);
  }, [queryClient]);

  const logout = useCallback(async () => {
    try {
      await httpClient.post<void>('/auth/logout');
    } catch {
      // 忽略网络异常，确保本地令牌与状态被清空
    } finally {
      tokenStore.clear();
      setUser(null);
      queryClient.clear();
    }
  }, [queryClient]);

  const value = useMemo(
    () => ({ user, ready, login, logout, refreshMe }),
    [user, ready, login, logout, refreshMe],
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
