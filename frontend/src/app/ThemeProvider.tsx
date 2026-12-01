import { ConfigProvider, Empty } from 'antd';
import zhCN from 'antd/es/locale/zh_CN';
import { createContext, useContext, useLayoutEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';
import { applyDesignTokens, createPlatformTheme, type ColorMode } from './designTokens';

const key = 'atp_theme_preference';
const media = window.matchMedia('(prefers-color-scheme: dark)');
type ThemePreference = ColorMode | 'system';

function readPreference(): ThemePreference {
  const value = localStorage.getItem(key);
  return value === 'dark' || value === 'system' ? value : 'light';
}

function subscribe(listener: () => void) {
  media.addEventListener('change', listener);
  return () => media.removeEventListener('change', listener);
}

const systemDark = () => media.matches;
const resolveMode = (preference: ThemePreference, dark: boolean) => preference === 'system'
  ? (dark ? 'dark' : 'light')
  : preference;

const ThemeContext = createContext<{
  mode: ColorMode;
  preference: ThemePreference;
  setPreference: (next: ThemePreference) => void;
}>({ mode: 'light', preference: 'light', setPreference: () => {} });

applyDesignTokens(resolveMode(readPreference(), systemDark()));

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [preference, setPreference] = useState(readPreference);
  const mode = resolveMode(preference, useSyncExternalStore(subscribe, systemDark));
  const config = useMemo(() => createPlatformTheme(mode), [mode]);

  useLayoutEffect(() => applyDesignTokens(mode), [mode]);

  return (
    <ThemeContext.Provider value={{
      mode,
      preference,
      setPreference: (next) => {
        localStorage.setItem(key, next);
        setPreference(next);
      },
    }}>
      <ConfigProvider
        locale={zhCN}
        theme={config}
        renderEmpty={() => <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无数据" />}
      >
        {children}
      </ConfigProvider>
    </ThemeContext.Provider>
  );
}

export const usePlatformTheme = () => useContext(ThemeContext);
