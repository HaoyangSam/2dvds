import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// 1A-4 联调代理：浏览器请求 /api/* 由 Vite 代理到本地 Uvicorn，避免跨域配置与额外网络暴露
const backendOrigin = process.env.DVDS_BACKEND_ORIGIN ?? 'http://127.0.0.1:8765';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: backendOrigin,
        changeOrigin: true,
      },
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          react: ['react', 'react-dom'],
          // antd 交由 Rollup 按 React.lazy 动态加载面板自然拆分，避免整库打入首屏单一大包（TD-010）
        },
      },
    },
  },
});
