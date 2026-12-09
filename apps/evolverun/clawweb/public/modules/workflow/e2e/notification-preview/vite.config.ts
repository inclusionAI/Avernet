import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const source = (path: string) => fileURLToPath(new URL(path, import.meta.url))
export default defineConfig({
  root: source('.'), plugins: [react(), tailwindcss(), {
    name: 'deny-service-access', configureServer(server) {
      server.middlewares.use('/api', (_request, response) => {
        response.statusCode = 405
        response.setHeader('Content-Type', 'application/json')
        response.end(JSON.stringify({ error: 'Fixture only: all service access is disabled' }))
      })
    },
  }],
  resolve: { alias: [
    { find: '@avernet/clawweb-shared/theme.css', replacement: source('../../../../shared/web/theme.css') },
    { find: '@avernet/clawweb-shared', replacement: source('../../../../shared') },
    { find: '@avernet/workflow', replacement: source('../..') },
  ] },
  server: { host: '127.0.0.1', port: 4188, strictPort: true, fs: { allow: [source('../../../../..')] } },
  build: { outDir: '/tmp/claw-notification-implementation-20261208/notification-preview-dist', emptyOutDir: true },
})
