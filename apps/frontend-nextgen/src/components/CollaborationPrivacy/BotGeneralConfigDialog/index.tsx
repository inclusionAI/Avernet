/**
 * BotWorkshop「公开设置」弹窗入口：以 `[入口种类, 完整目标, 认证 Human id]` 组合 key 挂载有状态主体。
 * 平台目标为 `{bot_id}:{entity_id}`，外部为原始 bot_ 前缀 ID；不以 Owner 拼接。
 * 切换 Bot/身份/入口时旧主体整体卸载，修复报告与隐私读取在途结果不会残留到新目标（AC-29/34）。
 * 标题、组件名与对外 API 保持不变；具体分区装配见同目录 BotGeneralConfigDialogBody。
 */
import { compositeBotId } from '@/components/Common/CopyableBotId';
import { useHumanIdentity } from '@/hooks/useHumanIdentity';
import {
  BotGeneralConfigDialogBody,
  type BotGeneralConfigDialogProps,
} from './BotGeneralConfigDialogBody';

export type { BotGeneralConfigDialogProps };

export function BotGeneralConfigDialog(props: BotGeneralConfigDialogProps) {
  const human = useHumanIdentity();
  const userId = human.identity?.userId ?? '';
  const entryKind = props.isExternalBot ? 'external' : 'platform';
  const target = props.isExternalBot ? props.bot.id : compositeBotId(props.bot.id, props.bot.entityId);
  return (
    <BotGeneralConfigDialogBody
      key={`${entryKind}:${target}:${userId}`}
      {...props}
      human={human}
    />
  );
}
