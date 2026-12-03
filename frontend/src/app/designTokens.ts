import { theme, type ThemeConfig } from 'antd';

const palettes = {
  light: {
    brand: '#0F766E', brandHover: '#115E59', brandSoft: '#E6F4F1',
    page: '#F5F8F7', surface: '#FFFFFF', subtle: '#F0F5F3',
    border: '#DFE7E5', borderStrong: '#B8CBC6',
    text: '#172B29', secondary: '#475569', muted: '#56677B',
    success: '#15803D', warning: '#A65308', danger: '#B91C1C', info: '#0369A1',
  },
  dark: {
    brand: '#50C6B6', brandHover: '#81DFD3', brandSoft: '#1C3A36',
    page: '#121B1A', surface: '#192523', subtle: '#21312E',
    border: '#304440', borderStrong: '#58716A',
    text: '#EBF3F1', secondary: '#BDCECA', muted: '#9BB2AC',
    success: '#6DDA95', warning: '#FEBE67', danger: '#FF9292', info: '#7DCBF7',
  },
} as const;

export const design = {
  space: { xs: 4, sm: 8, md: 12, lg: 16, xl: 20, xxl: 24, section: 32 },
  radius: { sm: 4, md: 6, lg: 8 },
  size: { small: 12, code: 13, body: 13.5, section: 16, heading: 22 },
  layout: { header: 50, sidebar: 212, sidebarRail: 56, assistant: 400 },
  font: {
    sans: "Inter, -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif",
    mono: "'JetBrains Mono', 'SFMono-Regular', Menlo, Monaco, Consolas, monospace",
  },
} as const;

export type ColorMode = keyof typeof palettes;
export const colorsFor = (mode: ColorMode) => palettes[mode];

export function applyDesignTokens(mode: ColorMode) {
  const root = document.documentElement;
  root.dataset.theme = mode;
  root.style.colorScheme = mode;
  for (const [key, value] of Object.entries(colorsFor(mode))) root.style.setProperty(`--atp-${key}`, value);
  for (const [key, value] of Object.entries(design.space)) root.style.setProperty(`--atp-space-${key}`, `${value}px`);
  for (const [key, value] of Object.entries(design.size)) root.style.setProperty(`--atp-size-${key}`, `${value}px`);
  for (const [key, value] of Object.entries(design.radius)) root.style.setProperty(`--atp-radius-${key}`, `${value}px`);
  for (const [key, value] of Object.entries(design.font)) root.style.setProperty(`--atp-font-${key}`, value);
}

export function createPlatformTheme(mode: ColorMode): ThemeConfig {
  const c = colorsFor(mode);
  return {
    algorithm: mode === 'dark' ? theme.darkAlgorithm : theme.defaultAlgorithm,
    token: {
      colorPrimary: c.brand, colorPrimaryHover: c.brandHover, colorPrimaryBg: c.brandSoft,
      colorSuccess: c.success, colorWarning: c.warning, colorError: c.danger, colorInfo: c.info,
      colorBgBase: c.page, colorTextBase: c.text,
      colorBgLayout: c.page, colorBgContainer: c.surface, colorBgElevated: c.surface,
      colorFillAlter: c.subtle, colorBorder: c.borderStrong, colorBorderSecondary: c.border,
      colorText: c.text, colorTextSecondary: c.secondary, colorTextTertiary: c.muted,
      colorTextPlaceholder: c.muted, colorIcon: c.secondary, colorIconHover: c.text,
      colorTextLightSolid: mode === 'dark' ? palettes.light.text : palettes.light.surface,
      fontFamily: design.font.sans, fontFamilyCode: design.font.mono,
      fontSize: design.size.body, borderRadius: design.radius.md, borderRadiusLG: design.radius.lg,
    },
    components: {
      Menu: {
        itemBg: c.surface, subMenuItemBg: c.surface, popupBg: c.surface,
        itemColor: c.text, itemHoverColor: c.text, itemHoverBg: c.subtle, itemActiveBg: c.brandSoft,
        itemSelectedBg: c.brandSoft, itemSelectedColor: c.brand, subMenuItemSelectedColor: c.brand,
        darkItemBg: c.surface, darkSubMenuItemBg: c.surface, darkPopupBg: c.surface,
        darkItemColor: c.text, darkItemHoverColor: c.text, darkItemHoverBg: c.subtle,
        darkItemSelectedBg: c.brandSoft, darkItemSelectedColor: c.brand,
        itemHeight: 30, itemMarginBlock: 2,
      },
      Select: { selectorBg: c.surface, optionSelectedBg: c.brandSoft },
      Input: { activeBg: c.surface, hoverBg: c.surface },
      Table: { headerBg: c.subtle, headerColor: c.secondary, rowHoverBg: c.subtle, cellPaddingBlockSM: design.space.sm },
      Card: { paddingLG: design.space.lg },
      Drawer: { paddingLG: design.space.xl },
      Tabs: { horizontalMargin: `0 0 ${design.space.md}px 0` },
    },
  };
}
