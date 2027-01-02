// Run inside the selected engine checkout, in a fresh process with a temporary HOME.
import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

const load = p => import(pathToFileURL(resolve('src', p)).href)
const { executeWorkflowForTest } = await load('controller.ts')
const { createActionRegistry } = await load('actions/registry.ts')
const { createHostGuardianOverlayCoordinator } = await load('platform/guardian-host-overlay.ts')
const { startRepairEpisodeOutboxDrain, stopRepairEpisodeOutboxDrain, flushRepairEpisodeOutbox } = await load('guardian/repair-episode.ts')
const input = []
for await (const chunk of process.stdin) input.push(chunk)
const { command, baseUrl, signatureKey } = JSON.parse(Buffer.concat(input).toString('utf8'))
if (command === 'restart') {
  startRepairEpisodeOutboxDrain({ baseUrl, signatureKey })
  await stopRepairEpisodeOutboxDrain() // waits for the startup flush, without waiting for a timer tick
  assert.deepEqual(await flushRepairEpisodeOutbox(baseUrl, signatureKey), { sent: 0, deadLettered: 0, remaining: 0 })
} else {
  assert.equal(command, 'execute')
  await execute()
}

async function execute() {
  const node = { id: 'n1', title: 'Synthetic node', phase: 'P1', dependsOn: [], retry: { maxAttempts: 1, backoffMs: 0 },
    executor: { type: 'embedded-agent', prompt: 'synthetic-original-prompt' } }
  const workflow = { id: 'rsi-smoke', version: 1, title: 'Contract smoke', nodes: [node] }
  const state = { workflowId: workflow.id, workflowVersion: 1, params: {}, executionMode: 'private', businessStatus: 'INIT',
    currentPhase: 'P1', activeNodes: [], nodeStates: { n1: { status: 'pending', phase: 'P1', executor: 'embedded-agent' } },
    workflowData: {}, actionOutputs: {}, flowHooks: {}, auditLog: [] }
  const saves = async p => ({ applied: true, flow: { revision: 2, ...p } })
  const prompts = []
  const coordinator = createHostGuardianOverlayCoordinator()
  assert.ok(coordinator, 'this scenario requires host-selected durable admission')
  try {
    await executeWorkflowForTest({ workflow, state, flowId: 'rsi-smoke-flow', revision: 1, deps: {
      boundTaskFlow: { createManaged: saves, setWaiting: saves, resume: saves, fail: saves, finish: saves,
        get: async () => null, list: async () => [], findLatest: async () => null, runTask: saves },
      sessionKey: 'contract-smoke', skillRoot: process.env.HOME, chatInject: async () => {}, actionRegistry: createActionRegistry(),
      clawWebBaseUrl: baseUrl, signatureKey, guardianRuntimeOverlayScope: 'run', guardianRuntimeOverlayCoordinator: coordinator,
      guardian: { analyze: async () => ({ action: 'patch-prompt', failureReason: 'prompt-ambiguity',
        reasoning: 'synthetic-private-reasoning', patchedPrompt: 'synthetic-fixed-prompt' }) },
      executeNode: async effective => {
        prompts.push(effective.executor.prompt)
        return prompts.length === 1 ? { status: 'failed', error: 'synthetic failure' } : { status: 'succeeded', result: {} }
      },
    } })
    assert.deepEqual(prompts, ['synthetic-original-prompt', 'synthetic-fixed-prompt'])
    assert.equal(state.nodeStates.n1.status, 'succeeded')
  } finally { await stopRepairEpisodeOutboxDrain() }
}
