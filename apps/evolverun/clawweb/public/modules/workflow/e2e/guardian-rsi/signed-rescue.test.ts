import { generateKeyPairSync } from 'node:crypto'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import type { AddressInfo } from 'node:net'
import Database from 'better-sqlite3'
import express from 'express'
import { expect, it } from 'vitest'
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db'
import { createRequiredInternalEngineSignature } from '@avernet/clawweb-shared/server/middleware/internal-engine-signature'
import { GuardianRsiRepository } from '../../server/repositories/guardian-rsi-repository.js'
import { createGuardianRsiInternalRouter, createGuardianRsiRouter } from '../../server/routes/guardian-rsi.js'
import { createGuardianRsiExperimentRouter } from '../../server/routes/guardian-rsi-experiment.js'

const modes = ['healthy', 'repository unavailable', 'acknowledgement lost after commit'] as const

it.each(modes)('preserves signed rescue and its evidence: %s', async mode => {
  if (!process.env.CLAWMIND_CHECKOUT) throw new Error('Set CLAWMIND_CHECKOUT to a trusted, dependency-installed engine checkout')
  const checkout = resolve(process.env.CLAWMIND_CHECKOUT)
  const { privateKey, publicKey } = generateKeyPairSync('ed25519')
  const db = new SqliteDatabase(new Database(':memory:'))
  const home = await mkdtemp(join(tmpdir(), 'guardian-rsi-smoke-'))
  const app = express()
  const server = app.listen(0, '127.0.0.1')
  try {
    await once(server, 'listening')
    await runMigrations(db, 'sqlite')
    const repo = new GuardianRsiRepository(db)
    const permissions = { getViewByIdsForOwner: async () => ({ restrictedIds: new Set(['rsi-smoke']), viewableIds: new Set(['rsi-smoke']) }) }
    app.use(express.json())
    const auth = createRequiredInternalEngineSignature(publicKey.export({ type: 'spki', format: 'der' }).toString('base64'))
    const unavailable = createGuardianRsiInternalRouter(null, { auth })
    const healthy = createGuardianRsiInternalRouter(repo, { auth })
    let restarted = false
    const unavailableResponses = new Map<string, Set<number>>()
    const replay: Array<{ id: string; status: number }> = []
    app.use('/api/internal/workflows/guardian-rsi', (req, res, next) => {
      if (!restarted && mode === 'repository unavailable') {
        const id = req.body?.episodeId
        if (typeof id === 'string') res.once('finish', () => {
          const codes = unavailableResponses.get(id) ?? new Set<number>()
          codes.add(res.statusCode)
          unavailableResponses.set(id, codes)
        })
        return unavailable(req, res, next)
      }
      if (!restarted && mode === 'acknowledgement lost after commit') {
        const json = res.json.bind(res)
        res.json = body => {
          // Only disrupt successful POSTs, after the real route has committed.
          if (res.statusCode === 200 || res.statusCode === 201) { res.destroy(); return res }
          return json(body)
        }
      } else if (restarted) {
        res.once('finish', () => replay.push({ id: req.body.episodeId, status: res.statusCode }))
      }
      return healthy(req, res, next)
    })
    app.use('/api/workflows', createGuardianRsiRouter(repo, permissions as never), createGuardianRsiExperimentRouter(repo, permissions as never))
    const baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`
    const unsigned = await fetch(`${baseUrl}/api/internal/workflows/guardian-rsi/repair-episodes`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' })
    expect(unsigned.status).toBe(401)
    await unsigned.text()
    const driver = fileURLToPath(new URL('./clawmind-driver.mjs', import.meta.url))
    const runEngine = async (command: 'execute' | 'restart') => {
      const child = spawn(process.execPath, ['--import', 'tsx', driver], { cwd: checkout, timeout: 20_000,
        env: { HOME: home, PATH: process.env.PATH, CLAWMIND_GUARDIAN_RUNTIME_OVERLAY_PERSISTENCE: 'ndjson', CLAWMIND_GUARDIAN_RUNTIME_OVERLAY_DIR: home,
          CLAWMIND_REPAIR_EPISODE_OUTBOX: join(home, 'outbox.ndjson') }, stdio: ['pipe', 'ignore', 'pipe'] })
      const done = once(child, 'close')
      let diagnostic = ''
      child.stderr.on('data', chunk => { diagnostic = (diagnostic + chunk).slice(-2048) })
      child.stdin.on('error', () => { /* Process exit below reports setup failure. */ })
      child.stdin.end(JSON.stringify({ command, baseUrl, signatureKey: privateKey.export({ type: 'pkcs8', format: 'der' }).toString('base64') }))
      expect((await done)[0], diagnostic).toBe(0)
    }
    await runEngine('execute')
    const read = async (path: string) => {
      const res = await fetch(baseUrl + path, { headers: { 'X-User-Id': 'fixture-viewer' } })
      expect(res.status).toBe(200)
      return res.json()
    }
    const prefix = '/api/workflows/rsi-smoke/guardian-rsi'
    if (mode !== 'healthy') {
      // The first engine has exited. No executor or proposal runs in the replacement process.
      const before = await read(`${prefix}/stats`)
      expect(before.stats.total).toBe(mode === 'repository unavailable' ? 0 : 2)
      restarted = true
      await runEngine('restart')
      expect(replay).toHaveLength(2)
      expect(replay.map(receipt => receipt.status)).toEqual(Array(2).fill(mode === 'repository unavailable' ? 201 : 200))
    }
    const { stats } = await read(`${prefix}/stats`)
    expect(stats).toMatchObject({ total: 2, proposed: 1, settled: 1, rescued: 1 })
    const evidence = await read(`${prefix}/experiments/export?format=json`)
    expect(evidence.episodes).toHaveLength(2)
    expect(evidence.episodes.map(e => [e.phase, e.resolution])).toEqual(expect.arrayContaining([['proposed', 'not-applied'], ['settled', 'rescued']]))
    const bundle = [evidence]
    for (const episode of evidence.episodes) {
      if (restarted) expect(replay.map(receipt => receipt.id)).toContain(episode.episodeId)
      if (mode === 'repository unavailable') expect(unavailableResponses.get(episode.episodeId)).toEqual(new Set([503]))
      const detail = await read(episode.detailPath)
      expect(detail.episode).toMatchObject({ episodeId: episode.episodeId, workflowId: 'rsi-smoke', resolution: episode.resolution })
      expect(episode.flowId).toBe('rsi-smoke-flow')
      expect(await repo.findRepairEpisode(episode.episodeId)).toMatchObject({ scope: 'run' })
      bundle.push(detail)
    }
    expect(JSON.stringify(bundle)).not.toMatch(/synthetic-(?:original-prompt|fixed-prompt|private-reasoning)/)
  } finally {
    await new Promise<void>(resolve => server.close(() => resolve()))
    await db.close()
    await rm(home, { recursive: true, force: true })
  }
})
