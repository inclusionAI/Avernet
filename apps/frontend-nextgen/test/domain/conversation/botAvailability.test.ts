// resolveBotUnavailable 纯判定契约:好友服务 Bot 无 online 发布 > 详情解析失败 > 生命周期状态词表。
// 纯逻辑单测,无 DOM 依赖;对话页目录/对话菜单/全局搜索三方消费同一词表。
import {
  BOT_UNAVAILABLE_DETAIL_REASON,
  BOT_UNAVAILABLE_REASONS,
  resolveBotUnavailable,
} from '@/domain/conversation/botAvailability';

describe('resolveBotUnavailable 统一判定', () => {
  it('可用 Bot(缺省状态/ACTIVE)返回可用', () => {
    expect(resolveBotUnavailable({}, 'friend')).toEqual({ reason: null, unavailable: false });
    expect(resolveBotUnavailable({ status: 'ACTIVE' }, 'managed')).toEqual({ reason: null, unavailable: false });
  });

  it('好友服务 Bot 无 online 发布优先提示正式运行状态', () => {
    expect(
      resolveBotUnavailable({ botType: 'service', onlineAvailable: false, status: 'FAILED' }, 'friend'),
    ).toEqual({ reason: '该服务 Bot 尚未处于正式运行状态', unavailable: true });
  });

  it.each([
    ['managed', false],
    ['team', false],
    ['friend', true],
    ['friend', null],
    ['friend', undefined],
  ] as const)('%s 分组 botType=service onlineAvailable=%p 不触发好友服务规则', (section, onlineAvailable) => {
    expect(resolveBotUnavailable({ botType: 'service', onlineAvailable }, section).unavailable).toBe(false);
  });

  it('详情解析失败返回通用原因(2026-12-21 补齐,分区分组均生效)', () => {
    expect(resolveBotUnavailable({ detailsResolved: false }, 'friend')).toEqual({
      reason: BOT_UNAVAILABLE_DETAIL_REASON,
      unavailable: true,
    });
    expect(resolveBotUnavailable({ detailsResolved: false }, 'managed')).toEqual({
      reason: BOT_UNAVAILABLE_DETAIL_REASON,
      unavailable: true,
    });
  });

  it('好友服务无 online 发布优先于详情失败分支', () => {
    expect(
      resolveBotUnavailable({ botType: 'service', onlineAvailable: false, detailsResolved: false }, 'friend'),
    ).toEqual({ reason: '该服务 Bot 尚未处于正式运行状态', unavailable: true });
  });

  it('detailsResolved 缺省(undefined)视为已解析,不触发详情失败分支', () => {
    expect(resolveBotUnavailable({ detailsResolved: undefined }, 'friend').unavailable).toBe(false);
  });

  it.each(Object.entries(BOT_UNAVAILABLE_REASONS))('生命周期状态 %s 命中词表文案', (status, reason) => {
    expect(resolveBotUnavailable({ status }, 'managed')).toEqual({ reason, unavailable: true });
    expect(resolveBotUnavailable({ status: status.toLowerCase() }, 'managed')).toEqual({
      reason,
      unavailable: true,
    });
  });

  it('未知状态不误伤(缺省视为可用)', () => {
    expect(resolveBotUnavailable({ status: 'SOMETHING_NEW' }, 'managed')).toEqual({
      reason: null,
      unavailable: false,
    });
  });
});
