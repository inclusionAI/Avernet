/** @jest-environment jsdom */
import type { BotDomain } from '@/domain/botWorkshop';
import { getBot } from '@/services/backendApi/bots/botController';
import { mapBotDto } from '@/services/bots/botMapper';
import {
  applyRestartOutcome,
  needsFastInventorySync,
  readCodingRestartRecord,
  reconcileRestartPins,
  withRestartResponse,
} from '@/services/botWorkshop/botRestartTracking';
import { useBotWorkshopStore } from '@/stores/botWorkshopStore';

function codingBot(): BotDomain {
  return mapBotDto({
    bot_id: 'coding-b1',
    owner_entity_id: '382641',
    bot_name: 'Coding Bot',
    active_engine: 'claude_code',
    template_type: 'custom-coding',
    bot_type: 'personal',
    status: 'ACTIVE',
    display_state: 'running',
    actions: ['view', 'restart'],
  }).item;
}

function syncBot(): BotDomain {
  return mapBotDto({
    bot_id: 'openclaw-b1',
    owner_entity_id: '382641',
    bot_name: 'OpenClaw Bot',
    engine: 'openclaw',
    bot_type: 'personal',
    status: 'ACTIVE',
    display_state: 'running',
    actions: ['view', 'restart'],
  }).item;
}

const codingRestartResponse = {
  status: 'ACTIVE',
  ext: {
    aicoding: {
      restart: { operation_id: 'op-1', status: 'RUNNING', phase: 'QUEUED', message: null },
    },
  },
};

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  useBotWorkshopStore.getState().reset();
});

describe('withRestartResponse', () => {
  it('coding journal turns the card into a pinned restarting state', () => {
    const item = withRestartResponse(codingBot(), codingRestartResponse, 1_000);
    expect(item).toMatchObject({
      lifecycle: 'deploying',
      rawStatus: 'PENDING',
      rawDisplayState: undefined,
      pendingRestart: {
        operationId: 'op-1',
        startedAt: 1_000,
        status: 'RUNNING',
        phase: 'QUEUED',
        phaseStartedAt: 1_000,
      },
    });
  });

  it('shows failed acknowledgements and still verifies successful acknowledgements', () => {
    const failed = withRestartResponse(codingBot(), {
      status: 'ACTIVE',
      ext: {
        aicoding: {
          restart: { operation_id: 'op-1', status: 'FAILED', phase: 'QUEUED', message: '目标已变化' },
        },
      },
    });
    expect(failed).toMatchObject({ lifecycle: 'failed', rawStatus: 'FAILED' });
    expect(failed.pendingRestart?.status).toBe('FAILED');

    const succeeded = withRestartResponse(codingBot(), {
      status: 'ACTIVE',
      ext: {
        aicoding: {
          restart: { operation_id: 'op-1', status: 'SUCCEEDED', phase: 'SUCCEEDED', message: null },
        },
      },
    });
    expect(succeeded).toMatchObject({ lifecycle: 'deploying', rawStatus: 'PENDING' });
    expect(succeeded.pendingRestart?.status).toBe('UNKNOWN');
  });

  it('synchronous engines adopt the status written by the mutation', () => {
    expect(withRestartResponse(syncBot(), { status: 'PENDING' })).toMatchObject({
      lifecycle: 'deploying',
      rawStatus: 'PENDING',
    });
    expect(withRestartResponse(syncBot(), { status: 'ACTIVE' }).lifecycle).toBe('running');
    expect(withRestartResponse(syncBot(), undefined).lifecycle).toBe('running');
  });
});

describe('reconcileRestartPins', () => {
  it('keeps the pin when the inventory still reports the stale ACTIVE value', () => {
    const pinned = withRestartResponse(codingBot(), codingRestartResponse, 1_000);
    const merged = reconcileRestartPins([pinned], [codingBot()]);
    expect(merged[0]).toMatchObject({ lifecycle: 'deploying', rawStatus: 'PENDING' });
    expect(merged[0].pendingRestart?.operationId).toBe('op-1');
    expect(needsFastInventorySync(merged[0])).toBe(true);
  });

  it('preserves operation tracking after PENDING and a stale ACTIVE', () => {
    const pinned = withRestartResponse(codingBot(), codingRestartResponse, 1_000);
    const pendingServer = mapBotDto({
      bot_id: 'coding-b1',
      owner_entity_id: '382641',
      active_engine: 'claude_code',
      template_type: 'custom-coding',
      bot_type: 'personal',
      status: 'PENDING',
      actions: ['view'],
    }).item;
    const progressing = reconcileRestartPins([pinned], [pendingServer]);
    expect(progressing[0].pendingRestart).toMatchObject({ operationId: 'op-1', status: 'RUNNING' });

    const activeServer = codingBot();
    const completed = reconcileRestartPins(progressing, [activeServer]);
    expect(completed[0].lifecycle).toBe('deploying');
    expect(completed[0].pendingRestart?.operationId).toBe('op-1');
    expect(needsFastInventorySync(completed[0])).toBe(true);
  });

  it('preserves operation verification even when the inventory reports failure', () => {
    const pinned = withRestartResponse(codingBot(), codingRestartResponse, 1_000);
    const failedServer = mapBotDto({
      bot_id: 'coding-b1',
      owner_entity_id: '382641',
      active_engine: 'claude_code',
      template_type: 'custom-coding',
      bot_type: 'personal',
      status: 'FAILED',
      actions: ['view'],
    }).item;
    const merged = reconcileRestartPins([pinned], [failedServer]);
    expect(merged[0].pendingRestart?.operationId).toBe('op-1');
    expect(merged[0].lifecycle).toBe('failed');
  });
});

describe('applyRestartOutcome', () => {
  it('patches only the matching card in the store', () => {
    useBotWorkshopStore.setState({ items: [codingBot(), syncBot()] });
    applyRestartOutcome(codingBot(), codingRestartResponse, 1_000);
    const [coding, openclaw] = useBotWorkshopStore.getState().items;
    expect(coding.pendingRestart?.operationId).toBe('op-1');
    expect(openclaw.pendingRestart).toBeUndefined();
  });
});

// The former expiry fallback could enable entry on timeout/network failure.
// Exact-operation status+readiness+detail completion is covered by codingRestartProgress.test.ts.

describe('readCodingRestartRecord', () => {
  it('ignores records without a usable operation id or status', () => {
    expect(
      readCodingRestartRecord({ ext: { aicoding: { restart: { operation_id: 'op', status: '' } } } }),
    ).toBeUndefined();
    expect(readCodingRestartRecord({ status: 'PENDING' })).toBeUndefined();
  });
});
