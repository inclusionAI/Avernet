// @vitest-environment node
import { afterEach, describe, expect, it } from 'vitest';
import { notificationIdFor, notificationTargetKey } from '../../contracts/notifications.js';
import { NotificationRepository } from '../notification-repository.js';
import { input, notificationFixture } from './notification-fixture.js';

const fixtures: Awaited<ReturnType<typeof notificationFixture>>[] = [];
async function fixture() { const f = await notificationFixture(); fixtures.push(f); return f; }
afterEach(async () => { await Promise.all(fixtures.splice(0).map(f => f.db.close())); });
const targetKey = notificationTargetKey('user', '000123');
const attempt = 'attempt-1';

describe('durable workflow notification repository', () => {
  it('atomically stores immutable snapshot, original target order and millisecond timestamps', async () => {
    const { repository } = await fixture();
    expect(await repository.findById(input.notificationId)).toBeNull();
    const first = await repository.create(input);
    expect(first).toMatchObject({ ...input, createdAt: 1_800_000_000_123, deliveries: [
      { targetKey, status: 'pending', updatedAt: 1_800_000_000_123 }, { targetType: 'group', status: 'pending' },
    ] });
    expect(await repository.create(input)).toEqual(first);
    expect(await repository.findById(first.notificationId)).toEqual(first);
    expect(await repository.listByFlowId(input.flowId)).toEqual([first]);
  });
  it('rejects snapshot drift, including optional absent versus empty, without overwriting', async () => {
    const { repository } = await fixture(); const first = await repository.create(input);
    await expect(repository.create({ ...input, snapshot: { ...input.snapshot, title: 'changed' } })).rejects.toMatchObject({ status: 409 });
    const { summary, ...absent } = input.snapshot;
    await expect(repository.create({ ...input, snapshot: absent })).rejects.toMatchObject({ status: 409 });
    expect(await repository.findById(input.notificationId)).toEqual(first);
  });
  it('requires the actual flow workflow and correct notification hash', async () => {
    const { repository } = await fixture();
    await expect(repository.create({ ...input, notificationId: '0'.repeat(64) })).rejects.toMatchObject({ status: 400 });
    await expect(repository.create({ ...input, workflowId: 'wrong' })).rejects.toMatchObject({ status: 409 });
    await expect(repository.create({ ...input, flowId: 'missing', notificationId: notificationIdFor('missing', input.nodeId) })).rejects.toMatchObject({ status: 404 });
    expect(await repository.listByFlowId(input.flowId)).toEqual([]);
  });
  it('rolls back snapshot and targets if any insert fails', async () => {
    const { raw, repository } = await fixture();
    raw.exec("CREATE TRIGGER fail_group BEFORE INSERT ON notification_deliveries WHEN NEW.target_type = 'group' BEGIN SELECT RAISE(ABORT, 'fixture failure'); END");
    await expect(repository.create(input)).rejects.toThrow('fixture failure');
    expect(raw.prepare('SELECT * FROM workflow_notifications').all()).toEqual([]);
    expect(raw.prepare('SELECT * FROM notification_deliveries').all()).toEqual([]);
  });
  it('serializes concurrent creates and only first CAS claim permits sending, even same-attempt replays', async () => {
    const { repository } = await fixture();
    const created = await Promise.all(Array.from({ length: 8 }, () => repository.create(input)));
    expect(created.every(record => JSON.stringify(record) === JSON.stringify(created[0]))).toBe(true);
    const claims = await Promise.all(Array.from({ length: 8 }, () => repository.claim(input.notificationId, targetKey, attempt)));
    expect(claims.filter(c => c.claimed)).toHaveLength(1);
    expect((await repository.claim(input.notificationId, targetKey, 'other-attempt')).claimed).toBe(false);
    expect(claims[0].notification.deliveries[0]).toMatchObject({ status: 'sending', attemptId: attempt });
  });
  it.each(['accepted', 'partial', 'rejected', 'unknown'] as const)('receipts %s are exact-attempt immutable/idempotent and never reclaimable', async status => {
    const { repository } = await fixture(); await repository.create(input);
    const receipt = { outcome: status, attemptId: attempt, httpStatus: 200 };
    await expect(repository.receipt(input.notificationId, targetKey, attempt, status, receipt)).rejects.toMatchObject({ status: 409 });
    await repository.claim(input.notificationId, targetKey, attempt);
    await expect(repository.receipt(input.notificationId, targetKey, 'other', status, { ...receipt, attemptId: 'other' })).rejects.toMatchObject({ status: 409 });
    const result = await repository.receipt(input.notificationId, targetKey, attempt, status, receipt);
    expect(result.deliveries[0]).toMatchObject({ status, receipt });
    expect(await repository.receipt(input.notificationId, targetKey, attempt, status, receipt)).toEqual(result);
    await expect(repository.receipt(input.notificationId, targetKey, attempt, status, { ...receipt, httpStatus: 201 })).rejects.toMatchObject({ status: 409 });
    expect((await repository.claim(input.notificationId, targetKey, attempt)).claimed).toBe(false);
  });
  it('requires target hash membership and bounded safe attempt IDs', async () => {
    const { repository } = await fixture(); await repository.create(input);
    await expect(repository.claim(input.notificationId, '0'.repeat(64), attempt)).rejects.toMatchObject({ status: 404 });
    await expect(repository.claim(input.notificationId, targetKey, 'unsafe attempt')).rejects.toMatchObject({ status: 400 });
    await expect(repository.claim('bad', targetKey, attempt)).rejects.toMatchObject({ status: 400 });
  });
  it('fails closed on noop or corrupted target association', async () => {
    const { db, raw, repository } = await fixture(); await repository.create(input);
    const noop = new NotificationRepository({ ...db, dbType: 'noop' } as never);
    await expect(noop.findById(input.notificationId)).rejects.toMatchObject({ status: 503 });
    raw.prepare('UPDATE notification_deliveries SET target_name = ? WHERE target_key = ?').run('forged', targetKey);
    await expect(repository.findById(input.notificationId)).rejects.toMatchObject({ status: 503 });
  });
});
