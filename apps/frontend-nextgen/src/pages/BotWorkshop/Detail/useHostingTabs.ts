import type { MoreConfigTab } from '@/components/BotWorkshop/Editor/MoreConfigPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { canManageHosting } from '@/domain/dwsHosting';
import { useDwsEligibility } from '@/hooks/useDwsEligibility';
import { useLocation, useNavigate } from '@umijs/max';
import { type ReactNode, useEffect, useState } from 'react';
import { mainTabs, type MainTab } from './detailTabs';

export function useHostingTabs(
  id: string | null,
  actorId: string | null | undefined,
  bot: BotDomain | null | undefined,
  isOwner: boolean,
  routines: boolean,
  additionalTabs: Array<{ key: MainTab; label: string; icon: ReactNode }> = [],
  contextKey = '',
  initialTab?: string,
  moreTabs: Array<{ key: MoreConfigTab; label: string; icon: ReactNode }> = [],
  initialMore?: string,
) {
  // 地址可指定当前模块（如 ?tab=resource）；接受主 tab 与扩展模块(extension:*)白名单，未知值回落「能力集」。
  const addressableTabs = [...mainTabs, ...additionalTabs];
  const resolvedInitialTab = (
    addressableTabs.some((item) => item.key === initialTab) ? initialTab : 'capability'
  ) as MainTab;
  // 更多配置同理由地址定位（如 ?more=engine）；仅接受可见 more 白名单，越权/未知值回落为无覆盖视图。
  const resolvedInitialMore = (
    moreTabs.some((item) => item.key === initialMore) ? initialMore : undefined
  ) as MoreConfigTab | undefined;
  const [tab, setTab] = useState<MainTab>(resolvedInitialTab);
  const [more, setMore] = useState<MoreConfigTab | undefined>(resolvedInitialMore);
  useEffect(() => {
    setTab(resolvedInitialTab);
    setMore(resolvedInitialMore);
  }, [id, bot?.ownerId, contextKey, resolvedInitialTab, resolvedInitialMore]);
  // 模块/更多配置切换 replace 回写进地址深链参数：不新增历史条目，保留 id/owner_id/type 等既有参数；
  // ?tab= 缺失补齐为「能力集」，?more= 退出覆盖视图时移除。
  const location = useLocation();
  const navigate = useNavigate();
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    let rewritten = false;
    if ((params.get('tab') ?? '') !== tab) {
      params.set('tab', tab);
      rewritten = true;
    }
    if ((params.get('more') ?? '') !== (more ?? '')) {
      if (more) params.set('more', more);
      else params.delete('more');
      rewritten = true;
    }
    if (rewritten) navigate(`${location.pathname}?${params.toString()}`, { replace: true });
  }, [tab, more, location.pathname, location.search, navigate]);
  useEffect(() => {
    if (!isOwner && more === 'engine') setMore(undefined);
  }, [isOwner, more]);
  const hostingAllowed = useDwsEligibility(
    id,
    actorId,
    !!bot && canManageHosting(isOwner, bot.serviceMode, bot.runtime.engine, bot.deployment),
  );
  useEffect(() => {
    if (!hostingAllowed && tab === 'hosting') setTab('capability');
  }, [hostingAllowed, tab]);
  const visibleMainTabs = [...mainTabs, ...additionalTabs].filter(
    (item) => (item.key !== 'routine' || routines) && (item.key !== 'hosting' || hostingAllowed),
  );
  const selectionExists = visibleMainTabs.some((item) => item.key === tab);
  useEffect(() => { if (!selectionExists) setTab('capability'); }, [selectionExists]);
  return { tab: selectionExists ? tab : 'capability' as MainTab, setTab, more, setMore, hostingAllowed, visibleMainTabs };
}
