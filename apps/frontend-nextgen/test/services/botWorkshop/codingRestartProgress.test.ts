/** @jest-environment jsdom */
import { getBot, getBotRestartStatus } from '@/services/backendApi/bots/botController';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import { getBotEntryAvailability } from '@/services/botWorkshop/botPolicy';
import { reconcileRestartPins, withRestartResponse } from '@/services/botWorkshop/botRestartTracking';
import { refreshCodingRestartProgress } from '@/services/botWorkshop/codingRestartProgress';
import {
  consumeCodingRestartHint,
  rememberAcceptedCodingRestart,
  restoreCodingRestart,
  saveRestartObservation,
} from '@/services/botWorkshop/restartProgressStorage';

jest.mock('@/services/backendApi/bots/botController', () => ({ getBot: jest.fn(), getBotRestartStatus: jest.fn() }));
const statusApi = jest.mocked(getBotRestartStatus);
const detailApi = jest.mocked(getBot);
const dto = (extra = {}) => ({
  bot_id: 'bot-1',
  owner_entity_id: 'owner-1',
  bot_name: 'Coding',
  active_engine: 'aicoding',
  bot_type: 'personal',
  status: 'ACTIVE',
  ...extra,
});
const journal = (status = 'RUNNING', phase = 'BACKING_UP', operation_id = 'op-1') => ({
  aicoding: { restart: { operation_id, status, phase } },
});
const bot = () => mapBotDto(dto()).item;
const pending = () => withRestartResponse(bot(), { status: 'ACTIVE', ext: journal() }, 1000);
const response = (status = 'RUNNING', phase = 'BACKING_UP', operation = 'op-1', ready = false) => ({
  code: 200000,
  data: { status: 'ACTIVE', is_ready: ready, ext: journal(status, phase, operation) },
});

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
});

it('does not unlock on stale ACTIVE, even after observing a transitional inventory state', () => {
  const progressing = reconcileRestartPins([pending()], [{ ...bot(), rawStatus: 'PENDING' }]);
  const active = reconcileRestartPins(progressing, [bot()])[0];
  expect(active.pendingRestart?.operationId).toBe('op-1');
  expect(getBotEntryAvailability(active).enabled).toBe(false);
});

it('restores only the operation identity across refresh, never a cached phase as server truth', () => {
  rememberAcceptedCodingRestart(bot(), 'op-1', 1000);
  const restored = restoreCodingRestart(bot());
  expect(restored?.operationId).toBe('op-1');
  expect(restored?.phase).toBeUndefined();
  expect(restoreCodingRestart({ ...bot(), ownerId: 'different-owner' })).toBeUndefined();
  expect(restoreCodingRestart({ ...bot(), id: 'different-bot' })).toBeUndefined();
  expect(reconcileRestartPins([], [bot()])[0].pendingRestart?.operationId).toBe('op-1');
});

it('accepts a matching live phase and uses explicit caller, owner and abort signal', async () => {
  statusApi.mockResolvedValue(response());
  const signal = new AbortController().signal;
  const result = await refreshCodingRestartProgress(pending(), 'caller-1', signal, 2000);
  expect(statusApi).toHaveBeenCalledWith('bot-1', { userId: 'caller-1', ownerId: 'owner-1', signal });
  expect(result.pendingRestart).toMatchObject({ operationId: 'op-1', status: 'RUNNING', phase: 'BACKING_UP' });
  expect(detailApi).not.toHaveBeenCalled();
});

it.each([
  response('SUCCEEDED', 'SUCCEEDED', 'old-op', true),
  response('SUCCEEDED', 'SUCCEEDED', 'op-1', false),
  { code: 200000, data: { status: 'ACTIVE', is_ready: true } },
])('does not unlock for another operation, missing extension or readiness alone', async (value) => {
  statusApi.mockResolvedValue(value);
  const result = await refreshCodingRestartProgress(pending(), 'caller-1', new AbortController().signal);
  expect(result.pendingRestart?.operationId).toBe('op-1');
  expect(detailApi).not.toHaveBeenCalled();
});

it('refreshes and validates detail before completing a matching, ready operation', async () => {
  statusApi.mockResolvedValue(response('SUCCEEDED', 'SUCCEEDED', 'op-1', true));
  detailApi.mockResolvedValue({
    code: 200000,
    data: dto({ ext: journal('SUCCEEDED', 'SUCCEEDED'), device_binding: { device_id: 'new-device' } }),
  });
  const result = await refreshCodingRestartProgress(pending(), 'caller-1', new AbortController().signal);
  expect(detailApi).toHaveBeenCalledWith('bot-1', 'owner-1', { signal: expect.any(AbortSignal), userId: 'caller-1' });
  expect(result.pendingRestart).toBeUndefined();
  expect(result.lifecycle).toBe('running');
});

it('keeps the gate if refreshed detail is stale or fails', async () => {
  statusApi.mockResolvedValue(response('SUCCEEDED', 'SUCCEEDED', 'op-1', true));
  detailApi.mockResolvedValue({ code: 200000, data: dto({ ext: journal('RUNNING', 'BACKING_UP', 'old-op') }) });
  expect(
    (await refreshCodingRestartProgress(pending(), 'caller-1', new AbortController().signal)).pendingRestart,
  ).toBeDefined();
  detailApi.mockRejectedValue(new Error('offline'));
  expect(
    (await refreshCodingRestartProgress(pending(), 'caller-1', new AbortController().signal)).pendingRestart?.status,
  ).toBe('UNKNOWN');
});

it('shows a failed operation without treating an ACTIVE old container as success', async () => {
  statusApi.mockResolvedValue(response('FAILED', 'BACKING_UP'));
  const result = await refreshCodingRestartProgress(pending(), 'caller-1', new AbortController().signal);
  expect(result.pendingRestart?.status).toBe('FAILED');
  expect(getBotEntryAvailability(result).enabled).toBe(false);
});

it('does not expose or track restart journals for ordinary Bots or published service instances', () => {
  const ordinary = mapBotDto(dto({ active_engine: 'openclaw' })).item;
  const published = { ...bot(), serviceMode: 'service' as const, lifecycle: 'running' as const };
  for (const item of [ordinary, published]) {
    expect(withRestartResponse(item, { ext: journal() }).pendingRestart).toBeUndefined();
    rememberAcceptedCodingRestart(item, 'op-1');
    expect(restoreCodingRestart(item)).toBeUndefined();
  }
});

it('continues safely when browser storage is unavailable', () => {
  const storage = jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new Error('quota');
  });
  expect(() => rememberAcceptedCodingRestart(bot(), 'op-1')).not.toThrow();
  storage.mockRestore();
});

it('preserves the one-minute phase clock across reload but resets it for a new phase or operation', async () => {
  const first = pending();
  saveRestartObservation(first, first.pendingRestart);
  const reloaded = { ...bot(), pendingRestart: restoreCodingRestart(bot()) };
  statusApi.mockResolvedValue(response());
  const same = await refreshCodingRestartProgress(reloaded, 'caller-1', new AbortController().signal, 65_000);
  expect(same.pendingRestart?.phaseStartedAt).toBe(1000);
  statusApi.mockResolvedValue(response('RUNNING', 'WAITING_READY'));
  const changed = await refreshCodingRestartProgress(same, 'caller-1', new AbortController().signal, 70_000);
  expect(changed.pendingRestart?.phaseStartedAt).toBe(70_000);
  rememberAcceptedCodingRestart(bot(), 'op-new', 80_000);
  const next = { ...bot(), pendingRestart: restoreCodingRestart(bot()) };
  statusApi.mockResolvedValue(response('RUNNING', 'BACKING_UP', 'op-new'));
  expect(
    (await refreshCodingRestartProgress(next, 'caller-1', new AbortController().signal, 85_000)).pendingRestart
      ?.phaseStartedAt,
  ).toBe(85_000);
});
it('leaves malformed stored metadata unused and never trusts another Bot detail', async () => {
  rememberAcceptedCodingRestart(bot(), 'op-1');
  const key = sessionStorage.key(0)!;
  sessionStorage.setItem(key, 'not-json');
  expect(restoreCodingRestart(bot())).toBeUndefined();
  statusApi.mockResolvedValue(response('SUCCEEDED', 'SUCCEEDED', 'op-1', true));
  detailApi.mockResolvedValue({ data: dto({ bot_id: 'other-bot', ext: journal('SUCCEEDED', 'SUCCEEDED') }) });
  expect(
    (await refreshCodingRestartProgress(pending(), 'caller-1', new AbortController().signal)).pendingRestart,
  ).toBeDefined();
});

it('also verifies an immediately successful restart acknowledgement before enabling entry', () => {
  const acknowledged = withRestartResponse(bot(), { status: 'ACTIVE', ext: journal('SUCCEEDED', 'SUCCEEDED') });
  expect(acknowledged.pendingRestart?.operationId).toBe('op-1');
  expect(getBotEntryAvailability(acknowledged).enabled).toBe(false);
});

it('consumes a navigation hint only for a matching authorized Coding Bot, not another owner or published instance', () => {
  const hint = '?restart_bot_id=bot-1&restart_owner_id=owner-1&restart_operation_id=op-route';
  expect(consumeCodingRestartHint([], hint)).toBe(false);
  expect(consumeCodingRestartHint([{ ...bot(), ownerId: 'another-owner' }], hint)).toBe(false);
  expect(consumeCodingRestartHint([{ ...bot(), serviceMode: 'service', lifecycle: 'running' }], hint)).toBe(false);
  expect(consumeCodingRestartHint([bot()], hint)).toBe(true);
  expect(restoreCodingRestart(bot())).toMatchObject({ operationId: 'op-route', status: 'UNKNOWN' });
  expect(restoreCodingRestart(bot())?.phase).toBeUndefined();
});
