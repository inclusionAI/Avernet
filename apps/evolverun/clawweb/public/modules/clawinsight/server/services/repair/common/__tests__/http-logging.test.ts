import { afterEach, expect, it, vi } from 'vitest';
import { observeBotRuntimeHttp } from '@avernet/clawweb-shared/server/services/bot-runtime';
import { withRecoveryHttpLogging } from '../http-logging.js';
import { logRepairEvent } from '../logging.js';
import type { RecoveryStoredTask } from '../../session-recovery/task-contracts.js';

vi.mock('../logging.js', () => ({ logRepairEvent: vi.fn() }));
afterEach(() => vi.clearAllMocks());
function task(id: string, pool: 'high' | 'normal'): RecoveryStoredTask {
  return { taskId: id, quotaPool: pool, teamKey: pool === 'high' ? '97' : 'default', execution: { executionId: id + '-exec' },
    request: { target: { bot_id: id, entity_id: 'owner', env: 'prod' } } } as RecoveryStoredTask;
}
const send = () => observeBotRuntimeHttp({ source: 'baas', operation: 'GET /status' }, async received => {
  await Promise.resolve(); received(new Response('ok')); return 'original-result';
});
it('retains frozen task and pool metadata without mixing concurrent pre/prod calls', async () => {
  const values = await Promise.all([
    withRecoveryHttpLogging(task('high-task', 'high'), 'pre', 'tool-one', send),
    withRecoveryHttpLogging(task('normal-task', 'normal'), 'prod', 'tool-two', send),
  ]);
  expect(values).toEqual(['original-result', 'original-result']);
  const records = vi.mocked(logRepairEvent).mock.calls;
  expect(records).toHaveLength(4);
  for (const [scope, job, event, fields] of records) {
    expect(scope).toBe('session-recovery'); expect(job).toBe('session_recovery_http');
    expect(event).toMatch(/^request_(started|finished)$/);
    expect(fields).toMatchObject(fields!.taskId === 'high-task'
      ? { pool: 'high', teamKey: '97', environment: 'pre', toolCallId: 'tool-one' }
      : { pool: 'normal', teamKey: 'default', environment: 'prod', toolCallId: 'tool-two' });
    expect(fields!.targetEnvironment).toBe('prod');
  }
  await send(); expect(logRepairEvent).toHaveBeenCalledTimes(4);
});
it('does not turn a logging failure into a transport failure', async () => {
  vi.mocked(logRepairEvent).mockImplementationOnce(() => { throw new Error('log unavailable'); });
  expect(await withRecoveryHttpLogging(task('task', 'normal'), 'pre', 'tool', send)).toBe('original-result');
});
