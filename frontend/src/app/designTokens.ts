/**
 * 全平台统一企业级设计 Token 与 Ant Design 5 主题配置。
 * 遵循现代专业企业管理平台风格：克制配色、清晰层级、紧凑信息密度、无过度圆角与无意义渐变。
 */
import type { ThemeConfig } from 'antd';

export const DESIGN_TOKENS = {
  color: {
    brandPrimary: '#1D4ED8',
    brandHover: '#1E40AF',
    brandSoft: '#EFF6FF',
    adminAccent: '#0F172A',
    adminBadge: '#334155',
    bgPage: '#F5F7FA',
    bgSurface: '#FFFFFF',
    bgSubtle: '#F8FAFC',
    borderDefault: '#E2E8F0',
    borderStrong: '#CBD5E1',
    textPrimary: '#0F172A',
    textSecondary: '#475569',
    textMuted: '#64748B',
    success: '#16A34A',
    warning: '#D97706',
    danger: '#DC2626',
    info: '#0284C7',
  },
  spacing: {
    xs: 4,
    sm: 8,
    md: 12,
    lg: 16,
    xl: 20,
    xxl: 24,
  },
  radius: {
    sm: 4,
    md: 6,
    lg: 8,
  },
  font: {
    sans: "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', 'Inter', sans-serif",
    mono: "'JetBrains Mono', 'SFMono-Regular', Menlo, Monaco, Consolas, monospace",
  },
} as const;

export const platformThemeConfig: ThemeConfig = {
  token: {
    colorPrimary: DESIGN_TOKENS.color.brandPrimary,
    colorSuccess: DESIGN_TOKENS.color.success,
    colorWarning: DESIGN_TOKENS.color.warning,
    colorError: DESIGN_TOKENS.color.danger,
    colorInfo: DESIGN_TOKENS.color.info,
    colorBgLayout: DESIGN_TOKENS.color.bgPage,
    colorBgContainer: DESIGN_TOKENS.color.bgSurface,
    colorBorder: DESIGN_TOKENS.color.borderDefault,
    colorBorderSecondary: '#EEF2F6',
    colorText: DESIGN_TOKENS.color.textPrimary,
    colorTextSecondary: DESIGN_TOKENS.color.textSecondary,
    borderRadius: DESIGN_TOKENS.radius.md,
    borderRadiusLG: DESIGN_TOKENS.radius.lg,
    borderRadiusSM: DESIGN_TOKENS.radius.sm,
    fontFamily: DESIGN_TOKENS.font.sans,
    fontSize: 13,
    controlHeight: 32,
  },
  components: {
    Table: {
      headerBg: '#F8FAFC',
      headerColor: '#334155',
      rowHoverBg: '#F1F5F9',
      cellPaddingBlock: 10,
      cellPaddingInline: 12,
    },
    Card: {
      paddingLG: 16,
      borderRadiusLG: 8,
    },
    Drawer: {
      paddingLG: 20,
    },
    Modal: {
      paddingContentHorizontalLG: 20,
    },
    Tabs: {
      horizontalMargin: '0 0 12px 0',
    },
    Tag: {
      borderRadiusSM: 4,
    },
  },
};
