import type { BotRuntimeStage } from '@/domain/botWorkshop';
import { useLocation } from '@umijs/max';

/** The explicit route identity/stage is shared by the editor and extension panels. */
export function useBotEditorAddress() {
  const params = new URLSearchParams(useLocation().search);
  const stage = params.get('runtime_stage');
  const runtimeStage: BotRuntimeStage | undefined =
    stage === 'draft' || stage === 'verify' || stage === 'online' ? stage : undefined;
  return {
    id: params.get('id'),
    ownerId: params.get('owner_id')?.trim() || undefined,
    requestedEditable: params.get('type') === 'edit',
    runtimeStage,
    /** 地址指定的当前模块（如 ?tab=resource）；模块切换由 useHostingTabs replace 回写，合法性亦由其校验。 */
    requestedTab: params.get('tab')?.trim() || undefined,
    /** 地址指定的更多配置项（如 ?more=engine）；缺失为无覆盖视图，同样由 useHostingTabs 校验并回写。 */
    requestedMore: params.get('more')?.trim() || undefined,
  };
}
