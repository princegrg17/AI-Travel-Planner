import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      // The planner serves /api on :8000. Proxying rather than hardcoding an origin means
      // the frontend code is identical in dev and in the build FastAPI serves itself.
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
})
