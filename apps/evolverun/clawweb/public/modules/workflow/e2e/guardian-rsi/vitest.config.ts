import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  root: fileURLToPath(new URL('.', import.meta.url)),
  resolve: { alias: { '@avernet/clawweb-shared': fileURLToPath(new URL('../../../../shared', import.meta.url)) } },
  test: { environment: 'node', include: ['signed-rescue.test.ts'], testTimeout: 30_000 },
})
