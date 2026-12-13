import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// E2E_BACKEND_PORT lets the end-to-end suite point the proxy at its own backend;
// normal dev keeps the default port 8000.
const backendPort = process.env.E2E_BACKEND_PORT ?? '8000';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: `http://localhost:${backendPort}`,
        changeOrigin: true,
      },
    },
  },
});
