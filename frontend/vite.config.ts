import { cp } from 'node:fs/promises';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath, URL } from 'node:url';

export default defineConfig({
  plugins: [
    react(),
    {
      name: 'monaco-static-assets',
      apply: 'build',
      async closeBundle() {
        await cp(new URL('./node_modules/monaco-editor/min/vs', import.meta.url),
          new URL('./dist/monaco/vs', import.meta.url), { recursive: true });
        await Promise.all(['LICENSE', 'ThirdPartyNotices.txt'].map((file) => cp(
          new URL(`./node_modules/monaco-editor/${file}`, import.meta.url),
          new URL(`./dist/monaco/${file}`, import.meta.url),
        )));
      },
    },
  ],
  server: {
    port: 5173,
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8001',
        changeOrigin: true,
      },
      '/healthz': {
        target: process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8001',
        changeOrigin: true,
      },
      '/readyz': {
        target: process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8001',
        changeOrigin: true,
      },
    },
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    modulePreload: {
      resolveDependencies: (_filename: string, deps: string[]) =>
        deps.filter(
          (dep) =>
            !/(vendor-echarts|vendor-monaco|vendor-xyflow|vendor-antd-pro|vendor-antd-x|vendor-markdown|superagent-panel)/.test(
              dep,
            ),
        ),
    },
    rollupOptions: {
      output: {
        manualChunks: (id: string) => {
          if (id.includes('/src/shared/components/SuperAgentPanel')) return 'superagent-panel';
          if (!id.includes('/node_modules/')) return undefined;
          if (/\/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'vendor-react';
          if (/\/node_modules\/(react-router|react-router-dom)\//.test(id)) return 'vendor-router';
          if (/\/node_modules\/@tanstack\//.test(id)) return 'vendor-query';
          if (/\/node_modules\/@ant-design\/pro-/.test(id)) return 'vendor-antd-pro';
          if (/\/node_modules\/@ant-design\/x\//.test(id)) return 'vendor-antd-x';
          if (/\/node_modules\/(antd|@ant-design\/icons)\//.test(id)) return 'vendor-antd';
          if (/\/node_modules\/(echarts|zrender)\//.test(id)) return 'vendor-echarts';
          if (/\/node_modules\/@xyflow\//.test(id)) return 'vendor-xyflow';
          if (/\/node_modules\/(@monaco-editor|monaco-editor)\//.test(id)) return 'vendor-monaco';
          if (/\/node_modules\/(react-markdown|remark-gfm|unified|micromark|mdast)\//.test(id)) return 'vendor-markdown';
          if (/\/node_modules\/(axios|dayjs)\//.test(id)) return 'vendor-utilities';
          return undefined;
        },
      },
    },
  },
});
