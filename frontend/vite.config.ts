import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The config runs in Node; declared here so the browser-only type setup needs no @types/node.
declare const process: { env: Record<string, string | undefined> };

// FRONTEND_PORT and BACKEND_URL let two environments (prod, pre-prod) run side by side.
const port = Number(process.env.FRONTEND_PORT ?? 5173);
const backend = process.env.BACKEND_URL ?? 'http://localhost:8000';

export default defineConfig({
  plugins: [react()],
  build: { chunkSizeWarningLimit: 1200 },
  server: {
    port,
    strictPort: true,
    proxy: {
      '/api': {
        target: backend,
        changeOrigin: true,
      },
    },
  },
  preview: {
    port,
    strictPort: true,
    proxy: {
      '/api': {
        target: backend,
        changeOrigin: true,
      },
    },
  },
});
