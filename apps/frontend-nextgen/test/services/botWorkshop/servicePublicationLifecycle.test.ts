import { mapBotDto } from '@/services/botWorkshop/botMapper';
import { resolveBotLifecycle, resolveServiceEngineLifecycle } from '@/services/botWorkshop/botLifecycleResolver';
import { getBotEntryAvailability, getInventoryActionAvailability } from '@/services/botWorkshop/botPolicy';

describe('服务 Bot 发布记录与草稿实例状态隔离', () => {
  const source = {
    bot_id: 'service-upgrade', bot_type: 'service', kind: 'service', engine: 'openclaw',
    owner_entity_id: 'owner', status: 'PENDING',
  };

  test('同一 Bot 升级时草稿部署中，线上版本继续运行且保留后端授予的对话入口', () => {
    const draft = mapBotDto({
      ...source, card_id: 'service:service-upgrade:2',
      publish: { id: 2, status: 'draft', version: 2 }, actions: ['view', 'edit'],
    }).item;
    const online = mapBotDto({
      ...source, card_id: 'service:service-upgrade:1',
      publish: { id: 1, status: 'success', version: 1 }, actions: ['view', 'chat'],
    }).item;

    expect(draft.lifecycle).toBe('deploying');
    expect(getBotEntryAvailability(draft).enabled).toBe(false);
    expect(getInventoryActionAvailability(draft, 'edit').enabled).toBe(false);
    expect(online.lifecycle).toBe('running');
    expect(getBotEntryAvailability(online).enabled).toBe(true);
    expect(getInventoryActionAvailability(online, 'chat')).toMatchObject({ visible: true, enabled: true });
    expect(getInventoryActionAvailability({ ...online, actions: ['view'] }, 'chat').enabled).toBe(false);
  });

  test.each(['PENDING', 'PROVISIONING', 'REACTIVATING', 'FAILED', 'ERROR', 'OFFLINE', 'RELEASED', 'RELEASING', 'RECYCLED'])(
    '源 Bot 为 %s 时非草稿记录仍按自己的发布阶段解析', (status) => {
      const stages = {
        success: 'running', validating: 'prestable', failed: 'failed', released: 'offline',
        upgraded: 'offline', building: 'deploying', built: 'deploying',
        validate_pub: 'deploying', online_pub: 'deploying',
      };
      for (const [publishStatus, expected] of Object.entries(stages)) {
        const dto = { ...source, status, publish: { status: publishStatus }, display_state: 'service_draft' };
        expect(resolveBotLifecycle(dto, true, [])).toBe(expected);
        expect(resolveServiceEngineLifecycle(dto)).toBe(expected);
      }
    },
  );

  test.each([
    ['PENDING', 'deploying'], ['PROVISIONING', 'deploying'], ['REACTIVATING', 'deploying'],
    ['FAILED', 'failed'], ['ERROR', 'failed'], ['RECYCLED', 'offline'], ['ACTIVE', 'draft'],
  ])('草稿和尚无发布阶段的服务 Bot 保留实体 %s 的处理', (status, expected) => {
    for (const publish of [{ status: 'draft' }, null]) {
      expect(resolveBotLifecycle({ ...source, status, publish }, true, [])).toBe(expected);
    }
  });

  test('个人 Bot 的状态映射不受服务发布记录隔离影响', () => {
    expect(mapBotDto({ bot_id: 'personal', bot_type: 'personal', status: 'PENDING', publish_status: 'success' }).item.lifecycle)
      .toBe('deploying');
  });

  // —— 纯草稿（live_version === null，从未发布过）主状态与发布链路一致 ——
  // 复现 2026-12 实测报文：失败发布【退回草稿】后源实例残留 FAILED（reset 只翻
  // publish record、不清理源实例），列表不得再显示「部署失败」（详见 OpenSpec
  // fix-draft-reset-lifecycle-precedence）。
  const resetDraft = {
    bot_id: 'service-20260528', bot_type: 'service', kind: 'service', engine: 'openclaw',
    owner_entity_id: 'owner', status: 'FAILED', display_state: 'service_draft',
    publish: { id: 3276, status: 'draft', version: 3 }, live_version: null,
  };

  test('纯草稿服务 Bot 的源实例残留状态不抢占草稿主状态', () => {
    expect(resolveBotLifecycle({ ...resetDraft, status: 'FAILED' }, true, [])).toBe('draft');
    expect(resolveBotLifecycle({ ...resetDraft, status: 'ERROR' }, true, [])).toBe('draft');
    expect(resolveBotLifecycle({ ...resetDraft, status: 'PENDING' }, true, [])).toBe('deploying');
  });

  test('纯草稿解析为 draft 后，草稿证据与详情入口口径成立', () => {
    // resolveServiceEngineLifecycle 要求显式草稿证据，reset 后 publish.status=draft 满足。
    expect(resolveServiceEngineLifecycle(resetDraft)).toBe('draft');
    const { item } = mapBotDto({ ...resetDraft, actions: ['view', 'edit', 'publish_staging', 'restart', 'delete'] });
    expect(item.lifecycle).toBe('draft');
    expect(item.rawStatus).toBe('FAILED');
    // failed lifecycle 的入口封锁不命中纯草稿——reset toast「可继续编辑并重新发布」兑现。
    expect(getBotEntryAvailability(item).enabled).toBe(true);
  });

  test('live_version 缺失或非数字时保持既有保守解析', () => {
    const published = { status: 'FAILED', publish: { status: 'draft' } };
    expect(resolveBotLifecycle({ ...source, ...published }, true, [])).toBe('failed');
    expect(resolveBotLifecycle({ ...source, ...published, live_version: '2' }, true, [])).toBe('failed');
  });

  test('升级草稿（live_version 非空）继续消费源实例状态，不回归 #3631', () => {
    expect(
      resolveBotLifecycle({ ...source, status: 'PENDING', publish: { status: 'draft' }, live_version: 2 }, true, []),
    ).toBe('deploying');
    expect(
      resolveBotLifecycle({ ...source, status: 'FAILED', publish: { status: 'draft' }, live_version: 2 }, true, []),
    ).toBe('failed');
  });
});
