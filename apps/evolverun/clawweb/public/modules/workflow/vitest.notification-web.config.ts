import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitest/config'

// Pin local source: installed workspace links may point at an unrelated checkout.
export default defineConfig({
  esbuild: { jsx: 'automatic' },
  resolve: { alias: {
    '@avernet/clawweb-shared': fileURLToPath(new URL('../../shared', import.meta.url)),
    '@avernet/workflow': fileURLToPath(new URL('.', import.meta.url)),
  } },
  test: { environment: 'jsdom', globals: true, setupFiles: ['./web/test/setup.ts'],
    exclude: ['e2e/**', 'node_modules/**', 'dist/**', 'dist-server/**'] },
})
