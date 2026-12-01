import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath, URL } from 'node:url';

export default defineConfig({
  plugins: [react()],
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
    rollupOptions: {
      output: {
        manualChunks: (id: string) => {
          if (!id.includes('/node_modules/')) return undefined;
          if (/\/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'vendor-react';
          if (/\/node_modules\/(react-router|react-router-dom)\//.test(id)) return 'vendor-router';
          if (/\/node_modules\/@tanstack\//.test(id)) return 'vendor-query';
          if (/\/node_modules\/echarts\//.test(id)) return 'vendor-echarts';
          if (/\/node_modules\/@xyflow\//.test(id)) return 'vendor-xyflow';
          if (/\/node_modules\/(@monaco-editor|monaco-editor)\//.test(id)) return 'vendor-monaco';
          if (/\/node_modules\/(axios|dayjs)\//.test(id)) return 'vendor-utilities';
          return undefined;
        },
      },
    },
  },
});
