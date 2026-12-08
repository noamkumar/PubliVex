import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'

const keyPath = process.env.HTTPS_KEY_FILE
  ? resolve(process.cwd(), process.env.HTTPS_KEY_FILE)
  : resolve(import.meta.dirname, 'certs/key.pem')
const certPath = process.env.HTTPS_CERT_FILE
  ? resolve(process.cwd(), process.env.HTTPS_CERT_FILE)
  : resolve(import.meta.dirname, 'certs/cert.pem')

let httpsConfig
if (existsSync(keyPath) && existsSync(certPath)) {
  httpsConfig = {
    key: readFileSync(keyPath),
    cert: readFileSync(certPath),
  }
} else {
  console.warn(
    `[PubliVex] HTTPS certs not found (${certPath}); falling back to HTTP. Mobile getUserMedia over LAN requires HTTPS.`,
  )
}

export default defineConfig({
  plugins: [react(), tailwindcss()],

  server: {
    host: true,
    port: 5173,
    strictPort: true,
    ...(httpsConfig ? { https: httpsConfig } : {}),
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
        xfwd: true,
      },
      '/ws': {
        target: 'ws://127.0.0.1:8000',
        ws: true,
        changeOrigin: true,
        xfwd: true,
      },
    },
  },

  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.js',
    css: false,
  },

  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          const norm = id.replaceAll('\\', '/')
          if (!norm.includes('/node_modules/')) return undefined
          if (norm.includes('/recharts/') || norm.includes('/d3-') || norm.includes('/victory-vendor/')) {
            return 'charts-vendor'
          }
          if (norm.includes('/@tanstack/')) return 'query-vendor'
          if (norm.includes('/lucide-react/')) return 'icons-vendor'
          if (
            norm.includes('/react-router') ||
            norm.includes('/react-dom/') ||
            norm.includes('/react/') ||
            norm.includes('/scheduler/')
          ) {
            return 'react-vendor'
          }
          return undefined
        },
      },
    },
  },
})
