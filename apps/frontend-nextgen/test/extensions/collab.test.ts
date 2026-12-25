import { defaultCapabilities } from '@/capabilities';
import { appExtension, registerSidePanelWiring } from '@/extensions/collab';
import { getExtensionSlots } from '@/extensions/slots';
import { describe, expect, it } from '@jest/globals';

describe('collab 装配', () => {
  it('BCN-only 通用配置不依赖组织目录与 engine 目录', () => {
    expect(defaultCapabilities.getOrganizationDirectoryEnabled().value).toBe(false);
    expect(defaultCapabilities.getCollaborationBotEngineLabelEnabled().value).toBe(true);
    expect(appExtension.capabilities.getOrganizationDirectoryEnabled().value).toBe(false);
    expect(appExtension.capabilities.getCollaborationBotEngineLabelEnabled().value).toBe(false);
    expect(appExtension.capabilities.getPartialFriendApprovalEnabled().value).toBe(false);
    expect(appExtension.capabilities.getRestrictedPublicationScopeEnabled().value).toBe(false);
  });

  it('导航覆盖为「协作群 + 发现 + 外部 Bot」三项', () => {
    const items = appExtension.capabilities.getPrimaryNavigationItems().value;
    expect(items?.map((item) => [item.id, item.path])).toEqual([
      ['collaboration', '/workspace/collaboration'],
      ['collaboration-square', '/collaboration-square'],
      ['external-bots', '/external-bots'],
    ]);
  });

  it('公开发现强制 BCS-only，不提供专家入口', () => {
    expect(appExtension.capabilities.getPublicBotBackendEnabled()).toBe(false);
    expect(appExtension.capabilities.getDiscoveryExpertsEnabled().value).toBe(false);
    expect(defaultCapabilities.getDiscoveryExpertsEnabled().value).toBe(true);
    expect(appExtension.capabilities.getCollabFriendRequestsEnabled().value).toBe(true);
    expect(defaultCapabilities.getCollabFriendRequestsEnabled().value).toBe(false);
  });

  it('任务后端依赖整体关闭：bot-grants 补偿不在 collab 发请求', () => {
    // reconcile 由 TeamClaw Backend（task secbaas）提供，非 BCS——collab 无该路由。
    expect(appExtension.capabilities.getBotGrantReconciliationEnabled().value).toBe(false);
    expect(defaultCapabilities.getBotGrantReconciliationEnabled().value).toBe(true);
  });

  it('壳层可见性覆盖：隐藏空间切换/通知中心/全局搜索', () => {
    expect(appExtension.capabilities.getShellVisibility().value).toEqual({
      spaceSwitcher: false,
      notificationBell: false,
      globalSearch: false,
    });
    expect(appExtension.capabilities.getSpaceContextInitializationEnabled().value).toBe(false);
  });

  it('槽位整体为 null（任务栈/TC 选路不进 collab 产物）', () => {
    expect(getExtensionSlots()).toEqual({
      groupTasks: null,
      groupServiceBotRouting: null,
      taskSessionNavigationObserver: null,
      taskPanelBootstrap: null,
      sessionTaskPanelTab: null,
      taskPanelHost: null,
    });
    expect(appExtension.avatarEditor).toBeNull();
  });

  it('registerSidePanelWiring 为可调用函数（UMD 轨保留，任务轨缺席）', () => {
    expect(typeof registerSidePanelWiring).toBe('function');
  });
});
